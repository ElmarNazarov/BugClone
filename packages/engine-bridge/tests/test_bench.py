"""NFR-11 benchmark harness."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from bugclone_engine import bench, reference
from bugclone_engine.client import ENV_ENGINE_BIN, ENV_ENGINE_IMAGE


@pytest.mark.req("NFR-11")
def test_synthetic_graph_is_deterministic_and_valid() -> None:
    graph = bench.build_graph(1000)
    assert graph == bench.build_graph(1000)
    assert sum(len(rows) for rows in graph["tables"].values()) == 1000
    result = reference.validate_dict(bench.BENCH_SCHEMA, graph)
    assert result["valid"], result["violations"][:3]
    with pytest.raises(ValueError):
        bench.build_graph(5)


@pytest.mark.req("NFR-11")
def test_benchmark_reports_speedup_and_agreement(engine_command: tuple[str, ...], tmp_path: Path) -> None:
    out = tmp_path / "bench.json"
    assert bench.main(["--sizes", "2000", "--repeat", "1", "--memory", "--out", str(out)]) == 0
    report = json.loads(out.read_text(encoding="utf-8"))
    assert report["status"] == "OK"
    assert report["nfr"] == "NFR-11" and report["target_speedup"] == 2.0
    assert [r["operation"] for r in report["results"]] == list(bench.OPERATIONS)
    for row in report["results"]:
        assert row["agree"] is True
        assert row["rust_s"] > 0 and row["python_s"] > 0
        assert 0 < row["rust_engine_s"] <= row["rust_s"]
        assert row["client_codec_s"] >= 0
        assert row["speedup"] == pytest.approx(row["python_s"] / row["rust_engine_s"], rel=0.01, abs=0.001)
        assert row["speedup_roundtrip"] == pytest.approx(row["python_s"] / row["rust_s"], rel=0.01, abs=0.001)
        assert row["meets_target"] is (row["speedup"] >= bench.TARGET_SPEEDUP)
        assert row["python_peak_bytes"] > 0
    assert report["summary"]["all_agree"] is True


@pytest.mark.req("NFR-11")
def test_benchmark_is_blocked_without_engine(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setenv(ENV_ENGINE_BIN, str(tmp_path / "missing-engine"))
    monkeypatch.delenv(ENV_ENGINE_IMAGE, raising=False)
    assert bench.main(["--sizes", "100", "--repeat", "1"]) == 2
    report = json.loads(capsys.readouterr().out)
    assert report["status"] == "BLOCKED"
    assert report["details"]["remediation"] == "just build-engine"
    assert report["results"] == []


def test_cli_rejects_bad_arguments() -> None:
    with pytest.raises(SystemExit):
        bench.main(["--sizes", "5"])
    with pytest.raises(SystemExit):
        bench.main(["--ops", "graph.nope"])
