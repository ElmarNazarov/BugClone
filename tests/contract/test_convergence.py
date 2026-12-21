# SPDX-License-Identifier: Apache-2.0
"""Convergence report (SDD-10): ``scripts/spec/convergence.py``.

The unit tests classify synthetic analyses; the repository test runs the CLI on the saved results of
the wave-4 test run, so every claim it lists is backed by a recorded run.
"""

from __future__ import annotations

import importlib
import json
import subprocess
import sys
from collections.abc import Iterator
from pathlib import Path
from types import ModuleType

import pytest

REPO_ROOT = Path(__file__).resolve().parents[2]
SCRIPT = REPO_ROOT / "scripts" / "spec" / "convergence.py"
RESULTS = REPO_ROOT / "docs" / "evidence" / "data" / "wave4-test-results-2026-12-17.json"


@pytest.fixture
def modules(monkeypatch: pytest.MonkeyPatch) -> Iterator[tuple[ModuleType, ModuleType]]:
    monkeypatch.syspath_prepend(str(REPO_ROOT / "scripts" / "spec"))
    yield importlib.import_module("convergence"), importlib.import_module("analyze")
    for name in ("convergence", "analyze", "check_traceability", "speclib"):
        sys.modules.pop(name, None)


def _task(analyze: ModuleType, task_id: str, recorded: str, derived: str, unproven: list[str]) -> object:
    proven = {} if unproven else {"FR-01": "apps/api/tests/test_x.py::test_create"}
    return analyze.TaskState(task_id, "Synthetic", recorded, derived, ["apps/api"], ["FR-01"], proven, unproven, {})


@pytest.mark.req("SDD-10")
def test_done_task_without_passing_evidence_is_an_unsupported_claim(modules: tuple[ModuleType, ModuleType]) -> None:
    convergence, analyze = modules
    feature = analyze.FeatureAnalysis("001-demo", "Demo", "0" * 64)
    feature.tasks = [
        _task(analyze, "DEMO-01", "done", "done", []),
        _task(analyze, "DEMO-02", "done", "in_progress", ["FR-01"]),
        _task(analyze, "DEMO-03", "in_progress", "in_progress", ["FR-01"]),
    ]
    claims = convergence.task_claims([feature])
    assert [(c["id"], c["supported"]) for c in claims] == [("DEMO-01", True), ("DEMO-02", False)]
    assert claims[0]["proof"] == {"FR-01": "apps/api/tests/test_x.py::test_create"}
    assert claims[1]["missing"] == ["FR-01"]


@pytest.mark.req("SDD-10")
def test_requirement_claims_need_evidence_and_acceptance(modules: tuple[ModuleType, ModuleType]) -> None:
    convergence, _analyze = modules
    pending = {"result": "pass", "ref": "docs/evidence/x.md", "by": "automated agent", "accepted": False}
    requirements = {
        "FR-01": {"title": "A", "status": "implemented", "evidence": [pending]},
        "FR-02": {"title": "B", "status": "verified", "evidence": [pending]},
        "FR-03": {"title": "C", "status": "implemented", "evidence": []},
        "FR-04": {"title": "D", "status": "specified", "evidence": []},
    }
    claims = {c["id"]: c for c in convergence.requirement_claims(requirements, [])}
    assert sorted(claims) == ["FR-01", "FR-02", "FR-03"]
    assert claims["FR-01"]["supported"] is True
    assert claims["FR-02"]["supported"] is False and claims["FR-02"]["missing"] == ["accepted evidence"]
    assert claims["FR-03"]["supported"] is False and claims["FR-03"]["missing"] == ["passing test or evidence"]


@pytest.mark.req("SDD-10")
def test_without_results_nothing_converges(tmp_path: Path) -> None:
    proc = subprocess.run(
        [sys.executable, str(SCRIPT), "--json"], capture_output=True, text=True, encoding="utf-8", check=False
    )
    report = json.loads(proc.stdout)
    assert report["converged"] is False
    assert report["results"] == []


@pytest.mark.req("SDD-10")
def test_repository_report_from_the_recorded_run(tmp_path: Path) -> None:
    out = tmp_path / "convergence.md"
    proc = subprocess.run(
        [sys.executable, str(SCRIPT), "--results", str(RESULTS), "--out", str(out), "--json"],
        capture_output=True,
        text=True,
        encoding="utf-8",
        check=False,
    )
    report = json.loads(proc.stdout)
    assert proc.returncode == (0 if report["converged"] else 1)
    assert report["schema_version"] == "bugclone.convergence.v1"
    assert report["features"] >= 26
    done = report["tasks_by_recorded_state"]["done"]
    assert len([c for c in report["claim_list"] if c["kind"] == "task"]) == done
    assert report["supported"] + len(report["unsupported"]) == report["claims"]
    text = out.read_text(encoding="utf-8")
    assert text.startswith("# Convergence report (automated, SDD-10)")
    assert "not that review" in text


@pytest.mark.req("SDD-10")
def test_missing_results_file_is_a_usage_error(tmp_path: Path) -> None:
    proc = subprocess.run(
        [sys.executable, str(SCRIPT), "--results", str(tmp_path / "none.json")],
        capture_output=True,
        text=True,
        encoding="utf-8",
        check=False,
    )
    assert proc.returncode == 2
