# SPDX-License-Identifier: Apache-2.0
"""Workflow guard (SDD-03, SDD-05, SDD-12): ``scripts/spec/workflow_guard.py``.

Each test builds a miniature git repository with one synthetic feature spec, adds the commits of a
pull request on top of a base commit and runs the guard on the range ``base..HEAD`` through its
command-line interface, exactly as CI runs it.
"""

from __future__ import annotations

import json
import shutil
import subprocess
import sys
from pathlib import Path
from typing import Any

import pytest

REPO_ROOT = Path(__file__).resolve().parents[2]
GUARD = REPO_ROOT / "scripts" / "spec" / "workflow_guard.py"
GIT = shutil.which("git")
pytestmark = pytest.mark.skipif(GIT is None, reason="git is not installed")

SPEC = """---
feature: 001-demo
title: "Demo"
status: in_progress
task_prefix: DEMO
requirements: [FR-01]
acceptance: []
---

# Feature specification: Demo
"""

TASKS = """---
feature: 001-demo
---

# Tasks: Demo

## Tasks

### DEMO-01 Parser

- **Requirements:** FR-01
- **Depends on:** none
- **Files:** packages/core/src/core/parse.py, packages/core/tests/
- **Verify:** `uv run python -m pytest packages/core -q`
- **Status:** in_progress

### DEMO-02 Exporter

- **Requirements:** FR-01
- **Depends on:** DEMO-01
- **Files:** packages/core/src/core/export.py
- **Verify:** `uv run python -m pytest packages/core -q`
- **Status:** blocked (waiting for GAP-01)
"""

ANALYZE = "---\nfeature: 001-demo\ngenerated_by: scripts/spec/analyze.py\nresult: consistent\n---\n# Analyze\n"
MARKED_TEST = 'import pytest\n\n\n@pytest.mark.req("FR-01")\ndef test_parse() -> None:\n    assert True\n'
UNMARKED_TEST = "def test_parse() -> None:\n    assert True\n"
SOURCE = "def parse() -> int:\n    return 1\n"


def _git(root: Path, *args: str) -> str:
    assert GIT is not None
    config = ["-c", "user.name=Synthetic Tester", "-c", "user.email=tester@example.com", "-c", "commit.gpgsign=false"]
    proc = subprocess.run([GIT, *config, *args], cwd=root, check=True, capture_output=True, text=True)
    return proc.stdout.strip()


def _commit(root: Path, message: str, files: dict[str, str]) -> None:
    for rel, text in files.items():
        path = root / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8", newline="\n")
    _git(root, "add", "--all")
    _git(root, "commit", "--quiet", "-m", message)


@pytest.fixture
def repo(tmp_path: Path) -> tuple[Path, str]:
    root = tmp_path / "repo"
    root.mkdir()
    _git(root, "init", "--quiet")
    _commit(
        root,
        "chore: initial layout",
        {
            "README.md": "# Mini\n",
            "specs/001-demo/spec.md": SPEC,
            "specs/001-demo/plan.md": "# Plan\n",
            "specs/001-demo/tasks.md": TASKS,
            "specs/001-demo/analyze.md": ANALYZE,
            "packages/core/src/core/__init__.py": "",
        },
    )
    return root, _git(root, "rev-parse", "HEAD")


def _guard(root: Path, base: str, *extra: str) -> tuple[int, dict[str, Any]]:
    proc = subprocess.run(
        [sys.executable, str(GUARD), "--root", str(root), "--base", base, "--json", *extra],
        capture_output=True,
        text=True,
        encoding="utf-8",
        check=False,
    )
    try:
        return proc.returncode, json.loads(proc.stdout)
    except json.JSONDecodeError as exc:  # pragma: no cover - diagnostic path
        raise AssertionError(f"no JSON: {proc.stdout[:400]!r} {proc.stderr[:400]!r}") from exc


def _rules(report: dict[str, Any]) -> list[str]:
    return [v["rule"] for v in report["violations"]]


@pytest.mark.req("SDD-05")
def test_feature_with_tests_in_the_same_commit_passes(repo: tuple[Path, str]) -> None:
    root, base = repo
    _commit(
        root,
        "feat(core): add the parser",
        {"packages/core/src/core/parse.py": SOURCE, "packages/core/tests/test_parse.py": MARKED_TEST},
    )
    code, report = _guard(root, base)
    assert code == 0, report
    assert report["ok"] is True
    assert report["commits_checked"] == 1
    assert report["violations"] == []


@pytest.mark.req("SDD-05")
def test_test_commit_before_the_implementation_passes(repo: tuple[Path, str]) -> None:
    root, base = repo
    _commit(root, "test(core): failing parser test", {"packages/core/tests/test_parse.py": MARKED_TEST})
    _commit(root, "feat(core): add the parser", {"packages/core/src/core/parse.py": SOURCE})
    code, report = _guard(root, base)
    assert code == 0, report


@pytest.mark.req("SDD-05")
def test_behaviour_change_without_tests_is_rejected(repo: tuple[Path, str]) -> None:
    root, base = repo
    _commit(root, "feat(core): add the parser", {"packages/core/src/core/parse.py": SOURCE})
    code, report = _guard(root, base)
    assert code == 1
    assert _rules(report) == ["SDD-05"]
    assert report["violations"][0]["file"] == "packages/core/src/core/parse.py"


@pytest.mark.req("SDD-05")
def test_tests_added_after_the_implementation_are_not_test_first(repo: tuple[Path, str]) -> None:
    root, base = repo
    _commit(root, "feat(core): add the parser", {"packages/core/src/core/parse.py": SOURCE})
    _commit(root, "test(core): cover the parser", {"packages/core/tests/test_parse.py": MARKED_TEST})
    code, report = _guard(root, base)
    assert code == 1
    assert _rules(report) == ["SDD-05"]


@pytest.mark.req("SDD-05")
def test_documented_exemption_is_reported_not_rejected(repo: tuple[Path, str]) -> None:
    root, base = repo
    _commit(
        root,
        "feat(core): spike the parser\n\nTDD-Exempt: throwaway spike, removed before the feature lands",
        {"packages/core/src/core/parse.py": SOURCE},
    )
    code, report = _guard(root, base)
    assert code == 0, report
    assert report["exemptions"][0]["reason"].startswith("throwaway spike")


@pytest.mark.req("SDD-05")
def test_refactor_and_non_source_commits_need_no_tests(repo: tuple[Path, str]) -> None:
    root, base = repo
    _commit(root, "test(core): parser test", {"packages/core/tests/test_parse.py": MARKED_TEST})
    _commit(root, "feat(core): add the parser", {"packages/core/src/core/parse.py": SOURCE})
    _commit(root, "refactor(core): rename a local", {"packages/core/src/core/parse.py": SOURCE + "\n"})
    _commit(root, "docs: describe the parser", {"README.md": "# Mini\n\nParser.\n"})
    code, report = _guard(root, base)
    assert code == 0, report


@pytest.mark.req("SDD-05")
def test_non_conventional_commit_touching_source_is_rejected(repo: tuple[Path, str]) -> None:
    root, base = repo
    _commit(
        root,
        "Update parser",
        {"packages/core/src/core/parse.py": SOURCE, "packages/core/tests/test_parse.py": MARKED_TEST},
    )
    code, report = _guard(root, base)
    assert code == 1
    assert _rules(report) == ["conventional-commits"]


@pytest.mark.req("SDD-12")
def test_fix_needs_a_regression_test_linked_to_a_requirement(repo: tuple[Path, str]) -> None:
    root, base = repo
    _commit(
        root,
        "fix(core): reject empty input",
        {"packages/core/src/core/parse.py": SOURCE, "packages/core/tests/test_parse.py": UNMARKED_TEST},
    )
    code, report = _guard(root, base)
    assert code == 1
    assert _rules(report) == ["SDD-12"]


@pytest.mark.req("SDD-12")
def test_fix_with_a_marked_regression_test_passes(repo: tuple[Path, str]) -> None:
    root, base = repo
    _commit(root, "test(core): reproduce the empty input defect", {"packages/core/tests/test_parse.py": MARKED_TEST})
    _commit(root, "fix(core): reject empty input", {"packages/core/src/core/parse.py": SOURCE})
    code, report = _guard(root, base)
    assert code == 0, report


@pytest.mark.req("SDD-12")
def test_fix_may_name_an_existing_regression_test(repo: tuple[Path, str]) -> None:
    root, base = repo
    _commit(root, "test(core): parser test", {"packages/core/tests/test_parse.py": MARKED_TEST})
    base = _git(root, "rev-parse", "HEAD")
    _commit(
        root,
        "fix(core): reject empty input\n\nRegression-Test: packages/core/tests/test_parse.py",
        {"packages/core/src/core/parse.py": SOURCE},
    )
    code, report = _guard(root, base)
    assert code == 0, report
    _commit(
        root,
        "fix(core): reject blank input\n\nRegression-Test: packages/core/tests/test_missing.py",
        {"packages/core/src/core/parse.py": SOURCE + "# blank\n"},
    )
    code, report = _guard(root, base)
    assert code == 1
    assert _rules(report) == ["SDD-05", "SDD-12"]


@pytest.mark.req("SDD-03")
def test_source_outside_every_feature_task_is_rejected(repo: tuple[Path, str]) -> None:
    root, base = repo
    _commit(
        root,
        "feat(other): unspecified module",
        {"packages/other/src/other/mod.py": SOURCE, "packages/other/tests/test_mod.py": MARKED_TEST},
    )
    code, report = _guard(root, base)
    assert code == 1
    assert _rules(report) == ["SDD-03"]
    assert "no feature task" in report["violations"][0]["message"]


@pytest.mark.req("SDD-03")
def test_source_owned_only_by_a_blocked_task_is_rejected(repo: tuple[Path, str]) -> None:
    root, base = repo
    _commit(
        root,
        "feat(core): add the exporter",
        {"packages/core/src/core/export.py": SOURCE, "packages/core/tests/test_parse.py": MARKED_TEST},
    )
    code, report = _guard(root, base)
    assert code == 1
    assert _rules(report) == ["SDD-03"]
    assert "DEMO-02" in report["violations"][0]["message"]


@pytest.mark.req("SDD-03")
def test_feature_without_a_consistent_analyze_record_is_rejected(repo: tuple[Path, str]) -> None:
    root, base = repo
    (root / "specs/001-demo/analyze.md").unlink()
    _commit(
        root,
        "feat(core): add the parser",
        {"packages/core/src/core/parse.py": SOURCE, "packages/core/tests/test_parse.py": MARKED_TEST},
    )
    code, report = _guard(root, base)
    assert code == 1
    assert _rules(report) == ["SDD-03"]
    assert "analyze" in report["violations"][0]["message"]


@pytest.mark.req("SDD-03", "SDD-05")
def test_text_output_lists_violations(repo: tuple[Path, str]) -> None:
    root, base = repo
    _commit(root, "feat(core): add the parser", {"packages/core/src/core/parse.py": SOURCE})
    proc = subprocess.run(
        [sys.executable, str(GUARD), "--root", str(root), "--base", base],
        capture_output=True,
        text=True,
        encoding="utf-8",
        check=False,
    )
    assert proc.returncode == 1
    assert "SDD-05" in proc.stdout and "packages/core/src/core/parse.py" in proc.stdout


@pytest.mark.req("SDD-05", "SDD-12")
def test_units_mode_checks_each_pull_request_and_direct_commit_separately(repo: tuple[Path, str]) -> None:
    root, base = repo
    trunk = _git(root, "rev-parse", "--abbrev-ref", "HEAD")
    _git(root, "checkout", "--quiet", "-b", "good")
    _commit(root, "test(core): parser test", {"packages/core/tests/test_parse.py": MARKED_TEST})
    _commit(root, "feat(core): add the parser", {"packages/core/src/core/parse.py": SOURCE})
    _git(root, "checkout", "--quiet", trunk)
    _git(root, "merge", "--quiet", "--no-ff", "-m", "Merge pull request #1 from good", "good")
    _commit(root, "fix(core): direct fix without a test", {"packages/core/src/core/parse.py": SOURCE + "# fix\n"})
    code, report = _guard(root, base, "--units")
    assert code == 1
    assert report["units"] == 2
    assert report["units_changing_source"] == 2
    assert report["units_with_violations"] == 1
    assert report["units_by_rule"] == {"SDD-05": 1, "SDD-12": 1}
    merge, direct = report["unit_reports"]
    assert merge["kind"] == "merge" and merge["violations"] == []
    assert direct["kind"] == "commit" and {v["rule"] for v in direct["violations"]} == {"SDD-05", "SDD-12"}


@pytest.mark.req("SDD-03")
def test_unknown_base_is_a_usage_error(repo: tuple[Path, str]) -> None:
    root, _ = repo
    proc = subprocess.run(
        [sys.executable, str(GUARD), "--root", str(root), "--base", "no-such-rev"],
        capture_output=True,
        text=True,
        encoding="utf-8",
        check=False,
    )
    assert proc.returncode == 2
    assert "no-such-rev" in proc.stderr
