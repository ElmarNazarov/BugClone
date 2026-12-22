# SPDX-License-Identifier: Apache-2.0
"""Shard the locked suites over a CI job matrix and merge the shard reports into one report.

A full round of BugCloneBench (86 cases) and DiscoveryBench (47 scenarios) takes 6-10 runner hours,
more than one GitHub-hosted job may run (6 h). ``.github/workflows/benchmark-full.yml`` therefore
splits every suite into shards and runs each shard in its own job:

* ``matrix`` prints the job matrix (one entry per suite shard) as compact JSON;
* ``ids`` prints the item ids of one shard;
* ``run`` runs one shard through ``bugclone_bench run`` with the exact ids of the shard as
  ``--case`` patterns and writes ``shard.json`` next to the report;
* ``merge`` reads every ``shard.json`` under the given directories and assembles one report with
  the schema of ``bugclone_bench run`` (``bench-report.v1``): results are concatenated in suite
  order and metrics, gates and the overall status are recomputed from them exactly as for a single
  run. Items whose shard produced no report are named in the limitations and left out of the
  selection, so the merged report is never ``PASS`` (``INCOMPLETE``, or ``FAIL`` when a measured
  gate fails).

Shard assignment is deterministic: the ids of a suite are sorted and dealt round-robin, so shard
``i`` of ``n`` holds the sorted ids at positions ``i, i+n, i+2n, ...``. It depends only on the
suite content and the shard count, never on the host or the order of the suite file.
"""

from __future__ import annotations

import argparse
import json
import sys
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from bugclone_bench.baseline import compare, extract_metrics, load_baseline
from bugclone_bench.loader import find_suite
from bugclone_bench.report import write_report
from bugclone_bench.results import BenchReport, CaseResult, DiscoveryResult
from bugclone_bench.runner import RunConfig, assemble, select
from bugclone_bench.suite import DiscoverySuite, ReproductionSuite

SHARD_META = "shard.json"
SHARD_SCHEMA = "bugclone.bench-shard.v1"
#: Runner options that define the selection or the output: ``run`` sets them itself.
RESERVED_FLAGS = ("--suite", "--case", "--app", "--split", "--limit", "--out", "--label")
_GLOB = set("*?[]")
#: Notes ``runner.limitations_for`` writes for every report; the merge recomputes them.
_RECOMPUTED_NOTES = ("Partial selection", "Flaky cases use", "SIMULATED:")

EXIT_OK = 0
EXIT_FAILED = 1
EXIT_USAGE = 2
EXIT_BLOCKED = 3


class MergeError(ValueError):
    """The shard outputs cannot be merged into one honest report."""


# ------------------------------------------------------------------------------ assignment
def shard_ids(ids: Sequence[str], count: int, index: int) -> list[str]:
    """The ids of shard ``index`` (0-based) of ``count``: sorted ids dealt round-robin."""
    if count < 1:
        raise ValueError(f"shard count must be >= 1, got {count}")
    if not 0 <= index < count:
        raise ValueError(f"shard index must be in 0..{count - 1}, got {index}")
    return sorted(ids)[index::count]


def suite_item_ids(suite: str) -> list[str]:
    """Every case or scenario id of a suite (expanded variants included), sorted."""
    loaded = find_suite(suite).suite
    if isinstance(loaded, ReproductionSuite):
        ids = [c.id for c in loaded.expand()]
    elif isinstance(loaded, DiscoverySuite):
        ids = [s.id for s in loaded.expand()]
    else:  # pragma: no cover - the loader only knows the two suite kinds
        raise ValueError(f"{suite}: unknown suite kind")
    unsafe = [i for i in ids if _GLOB & set(i)]
    if unsafe:
        raise ValueError(f"{suite}: ids with glob characters cannot be selected exactly: {', '.join(unsafe)}")
    return sorted(ids)


def suite_id(suite: str) -> str:
    return find_suite(suite).suite_id


def shard_label(prefix: str, suite: str, count: int, index: int) -> str:
    return f"{prefix}-{suite}-shard-{index + 1:02d}-of-{count:02d}"


def build_matrix(counts: Mapping[str, int]) -> dict[str, list[dict[str, Any]]]:
    """GitHub Actions ``strategy.matrix`` with one entry per non-empty suite shard."""
    include: list[dict[str, Any]] = []
    for suite, count in counts.items():
        if count < 1:
            raise ValueError(f"{suite}: shard count must be >= 1")
        try:
            ids = suite_item_ids(suite)
            sid = suite_id(suite)
        except (FileNotFoundError, LookupError) as exc:
            raise ValueError(f"unknown suite {suite!r}") from exc
        for index in range(count):
            items = len(shard_ids(ids, count, index))
            if items:
                include.append(
                    {"suite": sid, "index": index, "count": count, "items": items, "name": f"{sid}-{index:02d}"}
                )
    return {"include": include}


# ------------------------------------------------------------------------------ running a shard
def write_shard_meta(
    out: Path,
    *,
    suite: str,
    count: int,
    index: int,
    item_ids: Sequence[str],
    report: str | None,
    exit_code: int | None,
) -> Path:
    out.mkdir(parents=True, exist_ok=True)
    meta = {
        "schema_version": SHARD_SCHEMA,
        "suite": suite,
        "count": count,
        "index": index,
        "item_ids": list(item_ids),
        "report": report,
        "exit_code": exit_code,
    }
    path = out / SHARD_META
    path.write_text(json.dumps(meta, indent=2) + "\n", encoding="utf-8", newline="\n")
    return path


def _default_cli(argv: list[str]) -> int:
    from bugclone_bench.cli import main

    return main(argv)


def run_shard(
    suite: str,
    count: int,
    index: int,
    out: Path,
    run_args: Sequence[str],
    *,
    label_prefix: str = "bench",
    cli: Callable[[list[str]], int] = _default_cli,
) -> int:
    """Run one shard and record ``shard.json``. Gate failures (exit 1) are left to the merge."""
    for arg in run_args:
        flag = arg.split("=", 1)[0]
        if flag in RESERVED_FLAGS:
            raise ValueError(f"{flag} is set by the shard runner and cannot be passed through")
    sid = suite_id(suite)
    ids = shard_ids(suite_item_ids(suite), count, index)
    if not ids:
        write_shard_meta(out, suite=sid, count=count, index=index, item_ids=[], report=None, exit_code=None)
        return EXIT_OK
    label = shard_label(label_prefix, sid, count, index)
    argv = ["run", "--suite", sid]
    for item in ids:
        argv += ["--case", item]
    argv += ["--label", label, "--out", str(out), *run_args]
    out.mkdir(parents=True, exist_ok=True)
    code = cli(argv)
    report = f"{label}.json" if (out / f"{label}.json").is_file() or code in (EXIT_OK, EXIT_FAILED) else None
    write_shard_meta(out, suite=sid, count=count, index=index, item_ids=ids, report=report, exit_code=code)
    return EXIT_OK if code in (EXIT_OK, EXIT_FAILED) else code


# ------------------------------------------------------------------------------ merging
@dataclass
class _Shard:
    meta: dict[str, Any]
    report: BenchReport | None

    @property
    def key(self) -> tuple[str, int]:
        return (str(self.meta["suite"]), int(self.meta["index"]))


def _load_shards(directories: Sequence[Path]) -> list[_Shard]:
    loaded: list[_Shard] = []
    for directory in directories:
        if not directory.exists():
            continue
        for path in sorted(directory.rglob(SHARD_META)):
            meta = json.loads(path.read_text(encoding="utf-8"))
            if meta.get("schema_version") != SHARD_SCHEMA:
                raise MergeError(f"{path.name}: unexpected schema {meta.get('schema_version')!r}")
            report: BenchReport | None = None
            name = meta.get("report")
            if name and (path.parent / name).is_file():
                report = BenchReport.model_validate_json((path.parent / name).read_text(encoding="utf-8"))
            loaded.append(_Shard(meta=meta, report=report))
    return sorted(loaded, key=lambda s: s.key)


def _items(report: BenchReport) -> list[CaseResult | DiscoveryResult]:
    return [
        *(report.reproduction.cases if report.reproduction else []),
        *(report.discovery.scenarios if report.discovery else []),
    ]


def _item_id(item: CaseResult | DiscoveryResult) -> str:
    return item.case_id if isinstance(item, CaseResult) else item.scenario_id


def _carried_notes(reports: Sequence[BenchReport]) -> list[str]:
    notes: list[str] = []
    for report in reports:
        for note in report.limitations:
            if note.startswith(_RECOMPUTED_NOTES) or " BLOCKED (excluded from rates)" in note:
                continue
            if note not in notes:
                notes.append(note)
    return notes


def _short(ids: Sequence[str], limit: int = 40) -> str:
    shown = ", ".join(ids[:limit])
    return shown + (f" and {len(ids) - limit} more" if len(ids) > limit else "")


def merge_shards(
    directories: Sequence[Path],
    *,
    run_label: str,
    baseline: Path | None = None,
    expected: Mapping[str, Sequence[str]] | None = None,
) -> BenchReport:
    """Merge every shard under ``directories`` into one ``bench-report.v1`` report.

    ``expected`` maps suite id to the ids the round should cover (default: every id of each suite
    that has at least one shard). Missing items make the report ``INCOMPLETE``.
    """
    shards = _load_shards(directories)
    reports = [s.report for s in shards if s.report is not None]
    if not reports:
        raise MergeError("no shard report found: every shard failed before writing a report")
    seeds = {r.seed for r in reports}
    if len(seeds) != 1:
        raise MergeError(f"shards ran with different seeds: {sorted(seeds)}")
    commits = {r.environment.git_commit for r in reports}
    if len(commits) != 1:
        raise MergeError("shards ran on different git commits; merge only shards of one round")
    keys = [s.key for s in shards]
    duplicates = sorted({k for k in keys if keys.count(k) > 1})
    if duplicates:
        raise MergeError(f"shard(s) reported more than once: {duplicates}")

    results: dict[str, CaseResult | DiscoveryResult] = {}
    for report in reports:
        for item in _items(report):
            key = _item_id(item)
            if key in results:
                raise MergeError(f"item {key} reported more than once")
            results[key] = item

    suites = sorted({s.key[0] for s in shards})
    wanted = {name: list(expected[name]) for name in expected} if expected is not None else {}
    for name in suites:
        wanted.setdefault(name, suite_item_ids(name))
    notes: list[str] = []
    for name in suites:
        counts = {int(s.meta["count"]) for s in shards if s.key[0] == name}
        if len(counts) != 1:
            raise MergeError(f"{name}: shards use different shard counts {sorted(counts)}")
        count = counts.pop()
        have = {s.key[1] for s in shards if s.key[0] == name and s.report is not None}
        lost = [i for i in range(count) if i not in have and shard_ids(wanted[name], count, i)]
        for index in lost:
            notes.append(f"{name}: shard {index + 1} of {count} produced no report (job failed, timed out or BLOCKED).")
    missing = sorted(i for ids in wanted.values() for i in ids if i not in results)
    if missing:
        notes.append(
            f"{len(missing)} item(s) have no shard result and are excluded from the selection: {_short(missing)}"
        )
    complete = not missing and expected is None
    present = sorted(i for ids in wanted.values() for i in ids if i in results)
    first = reports[0]
    notes.insert(
        0,
        f"Merged from {len(reports)} shard report(s) of {len(shards)} shard(s) "
        f"({', '.join(f'{n}: {len(wanted[n])} items' for n in suites)}); each shard ran in its own job on a "
        f"separate runner, and the environment block describes shard {first.run_label}.",
    )
    config = RunConfig(
        suites=list(wanted),
        patterns=[] if complete else present,
        seed=seeds.pop(),
        run_label=run_label,
        probe_docker=False,
        notes=notes + _carried_notes(reports),
    )
    plan = select(config)
    if expected is not None and not missing:
        plan.complete = all(len(wanted[s.suite_id]) == s.total for s in plan.summaries)
    elif missing:
        plan.complete = False
    case_results = [r for _, c in plan.cases if isinstance(r := results.get(c.id), CaseResult)]
    scenario_results = [r for _, s in plan.scenarios if isinstance(r := results.get(s.id), DiscoveryResult)]
    report = assemble(
        config=config,
        plan=plan,
        env=first.environment,
        simulated=any(r.simulated for r in reports),
        started=min(r.started_at for r in reports),
        finished=max(r.finished_at for r in reports),
        case_results=case_results,
        scenario_results=scenario_results,
        micro=[m for r in reports for m in r.micro],
    )
    if baseline is not None and baseline.is_file():
        base = load_baseline(baseline)
        report = report.model_copy(update={"regressions": compare(extract_metrics(report), base, path=baseline.name)})
    return report


# ------------------------------------------------------------------------------ CLI
def _counts(values: Sequence[str]) -> dict[str, int]:
    counts: dict[str, int] = {}
    for value in values:
        name, sep, number = value.partition("=")
        if not sep or not name or not number.strip().isdigit():
            raise ValueError(f"--shards takes SUITE=COUNT, got {value!r}")
        counts[name] = int(number)
    return counts


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="python -m bugclone_bench.shards", description=__doc__.split("\n")[0])
    sub = parser.add_subparsers(dest="command", required=True)
    mat = sub.add_parser("matrix", help="print the job matrix as compact JSON")
    mat.add_argument("--shards", action="append", default=[], help="SUITE=COUNT (repeatable)")
    ids = sub.add_parser("ids", help="print the ids of one shard")
    run = sub.add_parser("run", help="run one shard (arguments after -- go to `bugclone_bench run`)")
    for p in (ids, run):
        p.add_argument("--suite", required=True)
        p.add_argument("--count", type=int, required=True)
        p.add_argument("--index", type=int, required=True, help="0-based shard index")
    run.add_argument("--out", type=Path, required=True)
    run.add_argument("--label-prefix", default="bench")
    run.add_argument("run_args", nargs=argparse.REMAINDER)
    mer = sub.add_parser("merge", help="merge shard outputs into one report")
    mer.add_argument("inputs", nargs="+", type=Path)
    mer.add_argument("--out", type=Path, required=True)
    mer.add_argument("--label", required=True)
    mer.add_argument("--baseline", type=Path, default=None)
    mer.add_argument("--require-pass", action="store_true", help="exit 1 unless the merged report is PASS")
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    parser = build_parser()
    try:
        args = parser.parse_args(argv)
    except SystemExit as exc:
        return int(exc.code or 0) if exc.code in (0, None) else EXIT_USAGE
    try:
        if args.command == "matrix":
            if not args.shards:
                raise ValueError("pass at least one --shards SUITE=COUNT")
            sys.stdout.write(json.dumps(build_matrix(_counts(args.shards)), separators=(",", ":")) + "\n")
            return EXIT_OK
        if args.command == "ids":
            for item in shard_ids(suite_item_ids(args.suite), args.count, args.index):
                sys.stdout.write(item + "\n")
            return EXIT_OK
        if args.command == "run":
            extra = list(args.run_args)
            if extra and extra[0] == "--":
                extra = extra[1:]
            return run_shard(args.suite, args.count, args.index, args.out, extra, label_prefix=args.label_prefix)
        report = merge_shards(args.inputs, run_label=args.label, baseline=args.baseline)
    except MergeError as exc:
        sys.stderr.write(f"error: {exc}\n")
        return EXIT_BLOCKED if str(exc).startswith("no shard report") else EXIT_USAGE
    except (ValueError, FileNotFoundError) as exc:
        sys.stderr.write(f"error: {exc}\n")
        return EXIT_USAGE
    json_path, md_path = write_report(report, args.out, stem=args.label)
    sys.stdout.write(f"report: {json_path}\nmarkdown: {md_path}\noverall: {report.overall}\n")
    if report.overall == "FAIL" or (report.regressions and report.regressions.regressions):
        return EXIT_FAILED if args.require_pass else EXIT_OK
    if args.require_pass and report.overall != "PASS":
        return EXIT_FAILED
    return EXIT_OK


if __name__ == "__main__":
    raise SystemExit(main())
