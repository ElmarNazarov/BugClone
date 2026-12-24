# SPDX-License-Identifier: Apache-2.0
"""Automated review scans (NFR-28, NFR-29, SDD-05/06/12): ``scripts/spec/review_scan.py``.

Each test builds a miniature git repository with synthetic content, runs one scan and checks that the
facts are collected and that matched secrets are never echoed back.
"""

from __future__ import annotations

import importlib
import json
import shutil
import subprocess
import sys
from pathlib import Path
from types import ModuleType

import pytest

REPO_ROOT = Path(__file__).resolve().parents[2]
GIT = shutil.which("git")
pytestmark = pytest.mark.skipif(GIT is None, reason="git is not installed")


@pytest.fixture(scope="module")
def scan() -> ModuleType:
    sys.path.insert(0, str(REPO_ROOT / "scripts" / "spec"))
    try:
        return importlib.import_module("review_scan")
    finally:
        sys.path.remove(str(REPO_ROOT / "scripts" / "spec"))


AGENT_RULES = (
    "Never change requirements silently. Never fabricate tests. Never assign a verdict from model output."
    " Never simulate success. Never weaken security. Read spec.md, plan.md, tasks.md and the constitution."
    " Scope changes only through change-control.\n"
)


@pytest.fixture(autouse=True)
def _no_configured_internal_dir(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("BUGCLONE_INTERNAL_DIR", raising=False)


def _git(root: Path, *args: str) -> None:
    assert GIT is not None
    env_args = ["-c", "user.name=Synthetic Tester", "-c", "user.email=tester@example.com", "-c", "commit.gpgsign=false"]
    subprocess.run([GIT, *env_args, *args], cwd=root, check=True, capture_output=True)


def _write(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8", newline="\n")


def _commit(root: Path, message: str, files: dict[str, str]) -> None:
    for rel, text in files.items():
        _write(root / rel, text)
    _git(root, "add", "--all")
    _git(root, "commit", "--quiet", "-m", message)


@pytest.fixture
def repo(tmp_path: Path) -> Path:
    root = tmp_path / "repo"
    root.mkdir()
    _git(root, "init", "--quiet")
    _commit(
        root,
        "chore: initial layout",
        {
            "README.md": "# Mini\n",
            ".gitignore": "internal/\n",
            "docs/guide.md": "English only.\n",
            "docs/ru/quickstart.md": "\u041f\u0440\u0438\u0432\u0435\u0442\n",
            "specs/001-demo/spec.md": "---\nfeature_id: '001'\nstatus: implemented\n---\n# Spec\n## Clarifications\n",
            "specs/001-demo/plan.md": "# Plan\n## Constitution Checklist\n",
            "specs/001-demo/tasks.md": "# Tasks\n",
        },
    )
    # The internal specification set: an untracked checkout at <repo>/internal with the original paths.
    _write(root / "internal/AGENTS.md", AGENT_RULES)
    _write(root / "internal/docs/specifications/decisions.md", "DEC-001 and GAP-01\n")
    _commit(
        root, "feat(core): add the parser", {"packages/core/src/core/parse.py": "def parse() -> int:\n    return 1\n"}
    )
    _commit(
        root,
        "fix(core): reject empty input",
        {
            "packages/core/src/core/parse.py": "def parse() -> int:\n    return 2\n",
            "packages/core/tests/test_parse.py": "def test_parse() -> None:\n    assert True\n",
        },
    )
    return root


@pytest.mark.req("NFR-28")
def test_language_scan_finds_cyrillic_outside_the_russian_documents(scan: ModuleType, repo: Path) -> None:
    _commit(
        repo,
        "docs: mixed language",
        {
            "docs/mixed.md": "Line one\n\u0421\u0442\u0440\u043e\u043a\u0430 \u0434\u0432\u0430\n",
            "packages/core/src/core/msg.py": 'MESSAGE = "\u041e\u0448\u0438\u0431\u043a\u0430"\n',
        },
    )
    report = scan.scan_language(repo, scan._tracked(repo))
    assert report["root_readme"] is True
    assert report["docs_with_cyrillic"] == [{"file": "docs/mixed.md", "lines": [2], "count": 1}]
    assert report["python_strings_with_cyrillic"] == [{"file": "packages/core/src/core/msg.py", "line": 1}]
    assert report["russian_docs"] == ["docs/ru/quickstart.md"]


@pytest.mark.req("NFR-29")
def test_demo_data_scan_reports_addresses_and_secrets_without_echoing_them(scan: ModuleType, repo: Path) -> None:
    # Built at run time so that this test file does not trip the scan of the repository itself.
    token = "ghp_" + "A1b2C3d4E5f6G7h8I9j0K1l2M3n4O5p6Q7r8"
    foreign = "realcorp-mail" + ".io"
    dsn = "postgresql://app" + ":pw1" + "@db.internal/app"
    organisation = "RM" + " Group"
    _commit(
        repo,
        "test: fixtures",
        {
            "examples/shop/seed.sql": (
                f"-- contacts: alice@example.com, ops@shop.test, bob@{foreign}.\n"
                f"-- dsn {dsn} and git@github.com:x/y.git\n"
                f"-- token {token}\n"
            ),
            "packages/core/tests/fixtures/data.json": '{"note": "' + organisation + ' sample"}\n',
            "examples/shop/logo.png": "not really an image\n",
            "packages/core/src/core/not_data.py": f"x = 'carol@{foreign}'\n",
        },
    )
    report = scan.scan_demo_data(repo, scan._tracked(repo))
    assert report["emails_outside_reserved_domains"] == [
        {"file": "examples/shop/seed.sql", "line": 1, "domain": foreign}
    ]
    assert report["email_domains"] == {"example.com": 1, foreign: 1, "shop.test": 1}
    kinds = sorted((s["file"], s["line"], s["kind"]) for s in report["credential_shaped_strings"])
    assert kinds == [
        ("examples/shop/seed.sql", 2, "connection string with password"),
        ("examples/shop/seed.sql", 3, "GitHub token"),
    ]
    values = [s["value"] for s in sorted(report["credential_shaped_strings"], key=lambda s: s["line"])]
    assert values == [
        f"<connection string with password, {len(dsn) - len('/app')} chars>",
        f"<GitHub token, {len(token)} chars>",
    ]
    assert token not in json.dumps(report) and dsn not in json.dumps(report)
    assert report["proprietary_mentions"] == [{"file": "packages/core/tests/fixtures/data.json", "line": 1}]
    assert report["binary_files_for_manual_review"] == ["examples/shop/logo.png"]


@pytest.mark.req("SDD-05", "SDD-06", "SDD-12")
def test_workflow_scan_counts_behaviour_commits_with_tests_and_agent_rules(scan: ModuleType, repo: Path) -> None:
    report = scan.scan_workflow(repo, scan._tracked(repo), None)
    assert report["commits"] == 3
    assert report["commits_by_type"] == {"chore": 1, "feat": 1, "fix": 1}
    assert report["behaviour_commits_touching_source"] == 2
    assert report["behaviour_commits_with_tests"] == 1
    assert [c["subject"] for c in report["behaviour_commits_without_tests"]] == ["feat(core): add the parser"]
    assert (report["fix_commits_touching_source"], report["fix_commits_with_tests"]) == (1, 1)
    assert all(rule["present"] for rule in report["agents_rules"])
    assert report["decision_ids"] == ["DEC-001", "GAP-01"]
    (feature,) = report["features"]
    assert feature["feature"] == "001-demo" and feature["status"] == "implemented"
    assert feature["has_spec_plan_tasks"] and feature["plan_has_checklist"] and feature["has_clarifications"]


@pytest.mark.req("SDD-06")
def test_missing_agent_rule_is_reported_and_the_cli_prints_a_summary(
    scan: ModuleType, repo: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    _write(repo / "internal/AGENTS.md", "Be nice.\n")
    _commit(repo, "docs: touch the guide", {"docs/guide.md": "English only, really.\n"})
    report = scan.scan_workflow(repo, scan._tracked(repo), None)
    assert report["agents_rules"] and not any(rule["present"] for rule in report["agents_rules"])
    assert scan.main(["--root", str(repo), "--only", "workflow"]) == 0
    out = capsys.readouterr().out
    assert out.startswith("workflow: 1 features; 4 commits;")


@pytest.mark.req("SDD-06", "SDD-09")
def test_workflow_scan_without_the_internal_specification_reports_skipped_facts(
    scan: ModuleType, repo: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    shutil.rmtree(repo / "internal")
    report = scan.scan_workflow(repo, scan._tracked(repo), None)
    assert report["agents_rules"] == [] and report["decision_ids"] == [] and report["master_commits"] == []
    assert len(report["skipped"]) == 3
    assert all("internal specification not available" in s for s in report["skipped"])
    assert report["commits"] == 3, "the public facts are still collected"
    assert scan.main(["--root", str(repo), "--only", "workflow"]) == 0
    assert "SKIPPED: agent rules: internal specification not available" in capsys.readouterr().out


@pytest.mark.req("NFR-29")
def test_scan_of_a_directory_that_is_not_a_repository_fails_cleanly(
    scan: ModuleType, tmp_path: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    plain = tmp_path / "plain"
    plain.mkdir()
    monkeypatch.setenv("GIT_CEILING_DIRECTORIES", str(tmp_path))
    assert scan.main(["--root", str(plain)]) == 2
    assert "cannot list tracked files" in capsys.readouterr().err
