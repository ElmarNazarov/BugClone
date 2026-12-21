# SPDX-License-Identifier: Apache-2.0
"""Deterministic sharding of the locked suites and merging of shard reports (FP-29, BD-22).

The full-run workflow (`.github/workflows/benchmark-full.yml`) splits both suites over a job matrix;
these tests pin the shard assignment and check that merging the shard reports gives the same
metrics and gates as one run over the same items.
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from bugclone_bench import shards
from bugclone_bench.report import write_report
from bugclone_bench.results import BenchReport
from bugclone_bench.runner import RunConfig, run_benchmark

from .conftest import FIXED_START, FakeBackend, fixed_env

SMALL_REPRO = [
    "order-overshipment--base",
    "order-trigger-removed--raised-quantity",
    "order-flaky-coinflip",
    "order-missing-service",
    "invoice-null-discount--base",
    "invoice-fixed--synthetic",
]
SMALL_DISC = ["wh-allocation--model-based-s1", "wh-clean--s1", "wh-ai-proposed-rule--s1"]


# ------------------------------------------------------------------------------ shard assignment
@pytest.mark.req("FP-29", "BD-22")
def test_shards_partition_the_ids_deterministically() -> None:
    ids = [f"case-{n:03d}" for n in range(86)]
    for count in (1, 3, 7, 12, 86, 100):
        parts = [shards.shard_ids(ids, count, index) for index in range(count)]
        flat = [item for part in parts for item in part]
        assert sorted(flat) == sorted(ids), "every id lands in exactly one shard"
        assert len(flat) == len(set(flat))
        sizes = [len(p) for p in parts]
        assert max(sizes) - min(sizes) <= 1, "shards are balanced by count"
    shuffled = list(reversed(ids))
    assert shards.shard_ids(shuffled, 5, 2) == shards.shard_ids(ids, 5, 2), "input order does not matter"
    assert shards.shard_ids(ids, 5, 2) == shards.shard_ids(ids, 5, 2)


@pytest.mark.req("FP-29")
@pytest.mark.parametrize(("count", "index"), [(0, 0), (-1, 0), (3, 3), (3, -1)])
def test_invalid_shard_coordinates_are_rejected(count: int, index: int) -> None:
    with pytest.raises(ValueError):
        shards.shard_ids(["a", "b"], count, index)


@pytest.mark.req("FP-29", "BD-22")
def test_suite_ids_cover_the_locked_suites_and_are_glob_safe() -> None:
    repro = shards.suite_item_ids("bugclone-bench")
    disc = shards.suite_item_ids("discovery-bench")
    assert len(repro) == 86 and len(disc) == 47, "the full run includes every case, deferred ones too"
    for item in [*repro, *disc]:
        assert not set(item) & set("*?[]"), f"{item}: ids are passed to the runner as exact --case patterns"


@pytest.mark.req("FP-29", "BD-22")
def test_matrix_lists_one_entry_per_shard() -> None:
    matrix = shards.build_matrix({"bugclone-bench": 3, "discovery-bench": 2})
    entries = matrix["include"]
    assert [(e["suite"], e["index"], e["count"]) for e in entries] == [
        ("bugclone-bench", 0, 3),
        ("bugclone-bench", 1, 3),
        ("bugclone-bench", 2, 3),
        ("discovery-bench", 0, 2),
        ("discovery-bench", 1, 2),
    ]
    assert len({e["name"] for e in entries}) == len(entries), "artifact names are unique"
    assert all(e["items"] >= 1 for e in entries)
    with pytest.raises(ValueError):
        shards.build_matrix({"no-such-suite": 2})
    with pytest.raises(ValueError):
        shards.build_matrix({"bugclone-bench": 0})


@pytest.mark.req("FP-29")
def test_matrix_cli_prints_compact_json(capsys: pytest.CaptureFixture[str]) -> None:
    code = shards.main(["matrix", "--shards", "bugclone-bench=2", "--shards", "discovery-bench=1"])
    assert code == 0
    out = capsys.readouterr().out.strip()
    assert "\n" not in out
    assert len(json.loads(out)["include"]) == 3
    assert shards.main(["matrix", "--shards", "bugclone-bench"]) == 2


# ------------------------------------------------------------------------------ running a shard
@pytest.mark.req("FP-29", "BD-22")
def test_run_shard_passes_exact_ids_and_records_metadata(tmp_path: Path) -> None:
    seen: list[list[str]] = []

    def fake_cli(argv: list[str]) -> int:
        seen.append(argv)
        return 1  # a gate failed: expected on a subset and decided by the merge

    expected = shards.shard_ids(shards.suite_item_ids("discovery-bench"), 4, 1)
    code = shards.run_shard(
        "discovery-bench", 4, 1, tmp_path, ["--in-process", "--approve"], label_prefix="full-1", cli=fake_cli
    )
    assert code == 0
    argv = seen[0]
    assert argv[:3] == ["run", "--suite", "discovery-bench"]
    cases = [argv[i + 1] for i, a in enumerate(argv) if a == "--case"]
    assert cases == expected
    assert argv[argv.index("--label") + 1] == "full-1-discovery-bench-shard-02-of-04"
    assert argv[argv.index("--out") + 1] == str(tmp_path)
    assert "--in-process" in argv and "--approve" in argv
    meta = json.loads((tmp_path / shards.SHARD_META).read_text(encoding="utf-8"))
    assert meta["schema_version"] == shards.SHARD_SCHEMA
    assert (meta["suite"], meta["index"], meta["count"], meta["exit_code"]) == ("discovery-bench", 1, 4, 1)
    assert meta["item_ids"] == expected
    assert meta["report"] == "full-1-discovery-bench-shard-02-of-04.json"


@pytest.mark.req("FP-29")
def test_run_shard_propagates_usage_and_blocked_exits(tmp_path: Path) -> None:
    assert shards.run_shard("bugclone-bench", 2, 0, tmp_path / "a", [], cli=lambda _argv: 3) == 3
    assert shards.run_shard("bugclone-bench", 2, 0, tmp_path / "b", [], cli=lambda _argv: 2) == 2
    meta = json.loads((tmp_path / "a" / shards.SHARD_META).read_text(encoding="utf-8"))
    assert meta["exit_code"] == 3


@pytest.mark.req("FP-29")
@pytest.mark.parametrize("flag", ["--suite", "--case", "--app", "--split", "--limit", "--out", "--label"])
def test_run_shard_refuses_selection_overrides(tmp_path: Path, flag: str) -> None:
    with pytest.raises(ValueError):
        shards.run_shard("bugclone-bench", 2, 0, tmp_path, [flag, "x"], cli=lambda _argv: 0)


@pytest.mark.req("FP-29")
def test_empty_shard_writes_metadata_without_running(tmp_path: Path) -> None:
    calls: list[list[str]] = []
    code = shards.run_shard("discovery-bench", 60, 59, tmp_path, [], cli=lambda argv: calls.append(argv) or 0)
    assert code == 0 and calls == []
    meta = json.loads((tmp_path / shards.SHARD_META).read_text(encoding="utf-8"))
    assert meta["item_ids"] == [] and meta["report"] is None


# ------------------------------------------------------------------------------ merging
async def _single_run(patterns: list[str], label: str) -> BenchReport:
    config = RunConfig(patterns=patterns, seed=42, run_label=label, probe_docker=False)
    return await run_benchmark(config, FakeBackend(), clock=lambda: FIXED_START, env=fixed_env())


async def _write_shards(root: Path, suite: str, ids: list[str], count: int) -> None:
    for index in range(count):
        part = shards.shard_ids(ids, count, index)
        out = root / f"bench-shard-{suite}-{index}"
        label = f"t-{suite}-shard-{index + 1:02d}-of-{count:02d}"
        report = await _single_run(part, label) if part else None
        if report is not None:
            write_report(report, out, stem=label)
        shards.write_shard_meta(
            out,
            suite=suite,
            count=count,
            index=index,
            item_ids=part,
            report=f"{label}.json" if part else None,
            exit_code=0,
        )


@pytest.mark.req("FP-29", "BD-22", "FT-25")
async def test_merged_shards_equal_one_run_over_the_same_items(tmp_path: Path) -> None:
    await _write_shards(tmp_path, "bugclone-bench", SMALL_REPRO, 4)
    await _write_shards(tmp_path, "discovery-bench", SMALL_DISC, 2)
    expected = {"bugclone-bench": SMALL_REPRO, "discovery-bench": SMALL_DISC}
    merged = shards.merge_shards([tmp_path], run_label="merged", expected=expected)
    single = await _single_run([*SMALL_REPRO, *SMALL_DISC], "single")
    assert merged.schema_version == single.schema_version
    assert merged.reproduction is not None and single.reproduction is not None
    assert merged.discovery is not None and single.discovery is not None
    assert [c.case_id for c in merged.reproduction.cases] == [c.case_id for c in single.reproduction.cases]
    assert merged.reproduction.metrics == single.reproduction.metrics
    assert merged.discovery.metrics == single.discovery.metrics
    assert [(g.id, g.status, g.value) for g in merged.gates] == [(g.id, g.status, g.value) for g in single.gates]
    assert merged.simulated, "a merge of simulated shards stays simulated"
    assert merged.selection.complete is single.selection.complete is False, "a subset is never a complete round"
    assert not any("no shard result" in note for note in merged.limitations), "nothing is missing"
    assert merged.overall == single.overall
    assert merged.run_label == "merged"
    assert any("Merged from 6 shard report(s)" in note for note in merged.limitations)
    # the merged report validates against the committed schema model
    assert BenchReport.model_validate_json(merged.model_dump_json()) == merged


@pytest.mark.req("FP-29", "BD-22")
async def test_missing_shard_makes_the_merge_incomplete_and_names_the_items(tmp_path: Path) -> None:
    await _write_shards(tmp_path, "bugclone-bench", SMALL_REPRO, 3)
    lost = tmp_path / "bench-shard-bugclone-bench-1"
    lost_ids = json.loads((lost / shards.SHARD_META).read_text(encoding="utf-8"))["item_ids"]
    for path in lost.iterdir():
        path.unlink()
    lost.rmdir()
    merged = shards.merge_shards([tmp_path], run_label="m", expected={"bugclone-bench": SMALL_REPRO})
    assert merged.overall == "INCOMPLETE"
    assert merged.selection.complete is False
    assert merged.reproduction is not None
    present = {c.case_id for c in merged.reproduction.cases}
    assert present == set(SMALL_REPRO) - set(lost_ids)
    text = " ".join(merged.limitations)
    assert "shard 2 of 3" in text
    for item in lost_ids:
        assert item in text


@pytest.mark.req("FP-29")
async def test_merge_rejects_mixed_seeds_commits_and_duplicates(tmp_path: Path) -> None:
    await _write_shards(tmp_path / "a", "bugclone-bench", SMALL_REPRO[:2], 1)
    await _write_shards(tmp_path / "b", "bugclone-bench", SMALL_REPRO[:2], 1)
    with pytest.raises(shards.MergeError, match="more than once"):
        shards.merge_shards([tmp_path], run_label="m", expected={"bugclone-bench": SMALL_REPRO[:2]})
    other = tmp_path / "b" / "bench-shard-bugclone-bench-0" / "t-bugclone-bench-shard-01-of-01.json"
    data = json.loads(other.read_text(encoding="utf-8"))
    data["seed"] = 7
    other.write_text(json.dumps(data), encoding="utf-8")
    with pytest.raises(shards.MergeError, match="seed"):
        shards.merge_shards([tmp_path], run_label="m", expected={"bugclone-bench": SMALL_REPRO[:2]})
    data["seed"] = 42
    data["environment"]["git_commit"] = "1" * 40
    other.write_text(json.dumps(data), encoding="utf-8")
    with pytest.raises(shards.MergeError, match="commit"):
        shards.merge_shards([tmp_path], run_label="m", expected={"bugclone-bench": SMALL_REPRO[:2]})


@pytest.mark.req("FP-29")
def test_merge_without_any_report_is_an_error(tmp_path: Path) -> None:
    shards.write_shard_meta(
        tmp_path / "s0", suite="bugclone-bench", count=1, index=0, item_ids=["x"], report=None, exit_code=3
    )
    with pytest.raises(shards.MergeError, match="no shard report"):
        shards.merge_shards([tmp_path], run_label="m")


@pytest.mark.req("FP-29", "BD-22")
async def test_merge_cli_writes_the_report_and_markdown(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    await _write_shards(tmp_path / "in", "bugclone-bench", SMALL_REPRO[:3], 2)
    code = shards.main(["merge", str(tmp_path / "in"), "--out", str(tmp_path / "out"), "--label", "full-x"])
    assert code == 0  # the partial merge is INCOMPLETE, which is not a failure without --require-pass
    report = BenchReport.model_validate_json((tmp_path / "out" / "full-x.json").read_text(encoding="utf-8"))
    assert report.overall == "INCOMPLETE"  # three of 86 cases: the expected set is the whole suite
    assert (tmp_path / "out" / "full-x.md").is_file()
    assert "overall: INCOMPLETE" in capsys.readouterr().out
    assert (
        shards.main(["merge", str(tmp_path / "in"), "--out", str(tmp_path / "o2"), "--label", "y", "--require-pass"])
        == 1
    )
    assert shards.main(["merge", str(tmp_path / "empty"), "--out", str(tmp_path / "o3"), "--label", "z"]) == 3
