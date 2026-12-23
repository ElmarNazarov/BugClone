# SPDX-License-Identifier: Apache-2.0
"""Unit-coverage gate for policy, oracle and state-machine code (Master §17, G-08).

The gate reads coverage.py and cargo-llvm-cov JSON reports, so every outcome is provoked with small
synthetic reports in a temporary directory.
"""

from __future__ import annotations

import json
from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest

GATE = "scripts/dev/coverage_gate.py"
REPO_ROOT = Path(__file__).resolve().parents[2]
EXIT_OK, EXIT_FAILED, EXIT_BLOCKED = 0, 1, 2

RunJson = Callable[..., tuple[int, dict[str, Any]]]


def _scope(tmp_path: Path) -> Path:
    scope = {
        "threshold_percent": 85.0,
        "python": {"policy": ["pkg/src/mod/policy.py"], "oracle": ["pkg/src/mod/oracle.py"]},
        "rust": {"state_machine": ["crates/reducer/src/lib.rs"]},
    }
    path = tmp_path / "scope.json"
    path.write_text(json.dumps(scope), encoding="utf-8")
    return path


def _py_entry(statements: int, covered: int, branches: int = 0, covered_branches: int = 0) -> dict[str, Any]:
    return {
        "summary": {
            "num_statements": statements,
            "covered_lines": covered,
            "num_branches": branches,
            "covered_branches": covered_branches,
        },
        "missing_lines": list(range(1, statements - covered + 1)),
        "missing_branches": [[3, 5]] if covered_branches < branches else [],
    }


def _python_report(tmp_path: Path, files: dict[str, Any]) -> Path:
    path = tmp_path / "python.json"
    path.write_text(json.dumps({"files": files}), encoding="utf-8")
    return path


def _rust_report(tmp_path: Path, lines: int, covered: int) -> Path:
    entry = {
        "filename": "/home/runner/work/x/packages/engine-rs/crates/reducer/src/lib.rs",
        "summary": {"lines": {"count": lines, "covered": covered}, "branches": {"count": 4, "covered": 3}},
        "branches": [[10, 5, 10, 9, 2, 0, 0, 0, 4], [12, 5, 12, 9, 1, 1, 0, 0, 4]],
    }
    path = tmp_path / "rust.json"
    path.write_text(json.dumps({"data": [{"files": [entry]}]}), encoding="utf-8")
    return path


@pytest.mark.req("G-08")
def test_gate_passes_when_every_file_and_group_meets_the_floor(tmp_path: Path, run_json: RunJson) -> None:
    report = _python_report(
        tmp_path,
        {
            "pkg\\src\\mod\\policy.py": _py_entry(100, 90, 10, 6),
            "/abs/pkg/src/mod/oracle.py": _py_entry(40, 40),
        },
    )
    code, result = run_json(GATE, "--scope", str(_scope(tmp_path)), "--python", str(report))
    assert code == EXIT_OK, result
    assert result["status"] == "PASSED" and result["failures"] == []
    policy = result["languages"][0]["groups"][0]
    assert policy["group"] == "policy" and policy["line_percent"] == 90.0
    # branch coverage is reported with its gaps but is not part of the floor
    assert policy["branch_percent"] == 60.0
    assert policy["files"][0]["branch_gaps"] == ["3->5"]


@pytest.mark.req("G-08")
def test_gate_fails_below_the_floor_and_names_the_file(tmp_path: Path, run_json: RunJson) -> None:
    report = _python_report(
        tmp_path,
        {"pkg/src/mod/policy.py": _py_entry(100, 84), "pkg/src/mod/oracle.py": _py_entry(10, 10)},
    )
    code, result = run_json(GATE, "--scope", str(_scope(tmp_path)), "--python", str(report))
    assert code == EXIT_FAILED
    assert result["status"] == "FAILED"
    assert any("pkg/src/mod/policy.py line coverage 84.0%" in f for f in result["failures"])
    assert any("python/policy: group line coverage" in f for f in result["failures"])


@pytest.mark.req("G-08")
def test_unmeasured_scope_file_fails_instead_of_counting_as_covered(tmp_path: Path, run_json: RunJson) -> None:
    report = _python_report(tmp_path, {"pkg/src/mod/policy.py": _py_entry(10, 10)})
    code, result = run_json(GATE, "--scope", str(_scope(tmp_path)), "--python", str(report))
    assert code == EXIT_FAILED
    assert result["failures"] == ["python/oracle: pkg/src/mod/oracle.py was not measured"]


@pytest.mark.req("G-08")
def test_rust_report_lines_and_untaken_branches(tmp_path: Path, run_json: RunJson) -> None:
    ok, passed = run_json(GATE, "--scope", str(_scope(tmp_path)), "--rust", str(_rust_report(tmp_path, 200, 180)))
    assert ok == EXIT_OK, passed
    reducer = passed["languages"][0]["groups"][0]["files"][0]
    assert reducer["line_percent"] == 90.0 and reducer["branch_percent"] == 75.0
    assert reducer["branch_gaps"] == ["10:false"]
    low, failed = run_json(GATE, "--scope", str(_scope(tmp_path)), "--rust", str(_rust_report(tmp_path, 200, 160)))
    assert low == EXIT_FAILED
    assert any("crates/reducer/src/lib.rs line coverage 80.0%" in f for f in failed["failures"])


@pytest.mark.req("G-08")
def test_unreadable_or_missing_reports_are_blocked(tmp_path: Path, run_script: Callable[..., Any]) -> None:
    scope = str(_scope(tmp_path))
    none = run_script(GATE, "--scope", scope)
    assert none.returncode == EXIT_BLOCKED and "pass --python" in none.stderr
    broken = tmp_path / "broken.json"
    broken.write_text("{not json", encoding="utf-8")
    bad = run_script(GATE, "--scope", scope, "--python", str(broken))
    assert bad.returncode == EXIT_BLOCKED and "cannot read coverage.py report" in bad.stderr
    shape = tmp_path / "shape.json"
    shape.write_text(json.dumps({"data": []}), encoding="utf-8")
    wrong = run_script(GATE, "--scope", scope, "--python", str(shape))
    assert wrong.returncode == EXIT_BLOCKED and "no 'files' object" in wrong.stderr


@pytest.mark.req("G-08")
def test_repository_scope_lists_existing_files_for_every_group() -> None:
    scope = json.loads((REPO_ROOT / "scripts/dev/coverage-scope.json").read_text(encoding="utf-8"))
    assert scope["threshold_percent"] == 85.0
    for language in ("python", "rust"):
        assert set(scope[language]) == {"policy", "oracle", "state_machine"}
        for paths in scope[language].values():
            assert paths
            for rel in paths:
                assert (REPO_ROOT / rel).is_file(), rel
