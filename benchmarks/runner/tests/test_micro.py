# SPDX-License-Identifier: Apache-2.0
"""Micro-benchmarks in quick mode (stack-free) and the engine summary; the containerized engine run
is Docker-gated."""

from __future__ import annotations

import os
import shutil
import subprocess
from pathlib import Path

import pytest

from bugclone_bench.micro import MICRO_NAMES, run_micro
from bugclone_bench.micro.engine import ENV_BIN, ENV_IMAGE, run_engine, runner_kind, summarize

DEV_IMAGE = "bugclone/engine:dev"


@pytest.mark.req("FP-29", "NFR-24")
def test_quick_oracle_capsule_and_privacy_benchmarks_run_and_self_check() -> None:
    results = {r.name: r for r in run_micro(["oracle", "capsule", "privacy"], quick=True)}
    assert set(results) == {"oracle", "capsule", "privacy"}
    for result in results.values():
        assert result.status == "OK", (result.name, result.reason)
        assert result.quick
    assert results["oracle"].metrics["evaluations_per_s"] > 0
    assert results["capsule"].metrics["build_per_s"] > 0 and results["capsule"].metrics["inspect_per_s"] > 0
    assert results["privacy"].metrics["scan_mib_per_s"] > 0
    assert results["privacy"].details["canary_detected"] is True


@pytest.mark.req("FP-29")
def test_unknown_micro_benchmark_is_rejected() -> None:
    assert MICRO_NAMES == ("engine", "oracle", "capsule", "privacy")
    with pytest.raises(ValueError):
        run_micro(["nope"], quick=True)


@pytest.mark.req("NFR-11")
def test_engine_summary_of_ok_blocked_and_disagreeing_reports(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv(ENV_IMAGE, DEV_IMAGE)
    monkeypatch.delenv(ENV_BIN, raising=False)
    assert runner_kind() == "container"
    row = {
        "rows": 1000,
        "operation": "graph.closure",
        "speedup": 3.0,
        "speedup_roundtrip": 2.5,
        "rust_process_s": 0.01,
        "rust_roundtrip_s": 0.012,
        "python_s": 0.03,
    }
    ok = summarize({"status": "OK", "results": [row], "summary": {"all_agree": True}}, quick=False)
    assert ok.status == "OK" and ok.metrics["min_speedup_at_largest"] == 3.0
    assert ok.metrics["speedup_graph_closure_1000"] == 3.0 and ok.details["runner"] == "container"
    bad = summarize({"status": "DISAGREEMENT", "results": [row], "summary": {"all_agree": False}}, quick=True)
    assert bad.status == "DISAGREEMENT" and bad.reason
    blocked = summarize({"status": "BLOCKED", "reason": "no engine", "details": {}}, quick=True)
    assert blocked.status == "BLOCKED" and blocked.remediation and "BUGCLONE_ENGINE_IMAGE" in blocked.remediation
    empty = summarize({"status": "OK", "results": []}, quick=True)
    assert empty.status == "ERROR"


@pytest.mark.req("NFR-11", "FP-29")
def test_engine_without_a_usable_binary_is_blocked(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv(ENV_IMAGE, raising=False)
    monkeypatch.setenv(ENV_BIN, str(tmp_path / "missing-bugclone-engine.exe"))
    result = run_engine(quick=True)
    assert result.status == "BLOCKED" and result.reason
    assert result.remediation


def _engine_image() -> str:
    docker = shutil.which("docker")
    if docker is None:
        pytest.skip("docker CLI is not installed")
    if subprocess.run([docker, "info"], capture_output=True, timeout=60, check=False).returncode != 0:
        pytest.skip("Docker engine is not reachable")
    image = os.environ.get(ENV_IMAGE) or DEV_IMAGE
    probe = subprocess.run([docker, "image", "inspect", image], capture_output=True, timeout=60, check=False)
    if probe.returncode != 0:
        pytest.skip(f"engine image {image} is not built (uv run python -m bugclone_engine.build --mode docker)")
    return image


@pytest.mark.docker
@pytest.mark.slow
@pytest.mark.req("NFR-11", "FP-29")
def test_engine_micro_benchmark_in_container_quick_mode(monkeypatch: pytest.MonkeyPatch) -> None:
    image = _engine_image()
    monkeypatch.delenv(ENV_BIN, raising=False)
    monkeypatch.delenv(ENV_IMAGE, raising=False)
    result = run_engine(quick=True, image=image)
    assert ENV_IMAGE not in os.environ, "the engine image override is restored"
    assert result.status == "OK", result.reason
    assert result.details["runner"] == "container" and result.details["all_agree"] is True
    assert result.metrics["largest_rows"] == 2000.0
    assert result.metrics["min_speedup_at_largest"] > 0
