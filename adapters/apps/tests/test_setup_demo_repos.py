# SPDX-License-Identifier: Apache-2.0
"""scripts/demo/setup_demo_repos.py: bugged + fixed commits per demo, idempotent, safe on reruns."""

from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

SCRIPT = Path(__file__).resolve().parents[3] / "scripts" / "demo" / "setup_demo_repos.py"
DEMOS = ["demo-api", "demo-data-only", "demo-events", "demo-order-system", "demo-source-included", "warehouse-crm"]
FIX_FILES = {
    "demo-api": {"src/invoices.js", "test/invoice-total.test.js"},
    "demo-data-only": {"revenue_report/report.py"},
    "demo-events": {"app/reservations.py"},
    "demo-order-system": {"app/orders.py", "app/ui.py"},
    "demo-source-included": {"revenue_report/report.py"},
    "warehouse-crm": {"app/service.py"},
}

pytestmark = pytest.mark.skipif(shutil.which("git") is None, reason="git is not installed")


def run(home: Path | None, *args: str, env_home: Path | None = None) -> subprocess.CompletedProcess[str]:
    env = {k: v for k, v in os.environ.items() if k != "BUGCLONE_HOME"}
    if env_home is not None:
        env["BUGCLONE_HOME"] = str(env_home)
    argv = [sys.executable, "-I", str(SCRIPT), *args]
    if home is not None:
        argv += ["--home", str(home)]
    return subprocess.run(argv, capture_output=True, text=True, timeout=300, env=env)


def git(repo: Path, *args: str) -> str:
    env = {**os.environ, "GIT_CONFIG_NOSYSTEM": "1"}
    return subprocess.run(
        ["git", "-C", str(repo), *args], capture_output=True, text=True, timeout=60, check=True, env=env
    ).stdout.strip()


@pytest.mark.req("FR-48", "T-18", "T-30")
def test_creates_bugged_and_fixed_commits(tmp_path: Path) -> None:
    result = run(tmp_path / "home")
    assert result.returncode == 0, result.stderr
    repos = json.loads(result.stdout)
    assert sorted(repos) == DEMOS
    for name, info in repos.items():
        repo = Path(info["path"])
        assert repo == (tmp_path / "home" / "demo-repos" / name).resolve()
        log = git(repo, "log", "--format=%H|%an|%ae|%cn|%ce|%aI").splitlines()
        assert [line.split("|")[0] for line in log] == [info["fixed_sha"], info["bugged_sha"]]
        for line in log:
            _, an, ae, cn, ce, _date = line.split("|")
            assert (an, ae, cn, ce) == (
                "BugClone Demo",
                "demo@example.invalid",
                "BugClone Demo",
                "demo@example.invalid",
            )
        assert git(repo, "rev-parse", "--abbrev-ref", "HEAD") == "main"
        assert git(repo, "status", "--porcelain") == ""
        tracked = git(repo, "ls-files").splitlines()
        assert "bugclone.app.yaml" in tracked
        assert not any(p.startswith("patches/") or "__pycache__" in p for p in tracked)
        changed = set(git(repo, "diff", "--name-only", info["bugged_sha"], info["fixed_sha"]).splitlines())
        assert changed == FIX_FILES[name]
    assert "QUANTITY_EXCEEDS_ORDER" in git(Path(repos["demo-order-system"]["path"]), "show", "HEAD~1:app/orders.py")
    assert "QUANTITY_EXCEEDS_REMAINING" in git(Path(repos["demo-order-system"]["path"]), "show", "HEAD:app/orders.py")


@pytest.mark.req("FR-48", "T-09")
def test_reruns_are_idempotent_and_shas_reproducible(tmp_path: Path) -> None:
    first = run(tmp_path / "a", "--demo", "demo-api")
    again = run(tmp_path / "a", "--demo", "demo-api")
    other = run(tmp_path / "b", "--demo", "demo-api")
    assert first.returncode == again.returncode == other.returncode == 0
    assert "demo-api: created" in first.stderr and "demo-api: unchanged" in again.stderr
    assert json.loads(first.stdout) == json.loads(again.stdout)
    a, b = json.loads(first.stdout)["demo-api"], json.loads(other.stdout)["demo-api"]
    assert (a["bugged_sha"], a["fixed_sha"]) == (b["bugged_sha"], b["fixed_sha"])
    leftovers = [p.name for p in (tmp_path / "a" / "demo-repos").iterdir()]
    assert leftovers == ["demo-api"]


@pytest.mark.req("FR-48")
def test_outdated_demo_repository_is_replaced(tmp_path: Path) -> None:
    home = tmp_path / "home"
    assert run(home, "--demo", "demo-api").returncode == 0
    repo = home / "demo-repos" / "demo-api"
    (repo / "README.md").write_text("locally modified\n", encoding="utf-8")
    result = run(home, "--demo", "demo-api")
    assert result.returncode == 0, result.stderr
    assert "demo-api: replaced" in result.stderr
    assert git(repo, "status", "--porcelain") == ""
    assert "locally modified" not in (repo / "README.md").read_text(encoding="utf-8")


@pytest.mark.req("FR-48", "TH-06")
def test_foreign_directory_is_never_touched(tmp_path: Path) -> None:
    home = tmp_path / "home"
    foreign = home / "demo-repos" / "demo-api"
    foreign.mkdir(parents=True)
    (foreign / "notes.txt").write_text("user data\n", encoding="utf-8")
    result = run(home, "--demo", "demo-api")
    assert result.returncode == 2
    assert "not a BugClone demo repository" in result.stderr
    assert [p.name for p in foreign.iterdir()] == ["notes.txt"]
    assert sorted(p.name for p in (home / "demo-repos").iterdir()) == ["demo-api"]


@pytest.mark.req("FR-48")
def test_bugclone_home_environment_variable(tmp_path: Path) -> None:
    result = run(None, "--demo", "demo-data-only", env_home=tmp_path / "env-home")
    assert result.returncode == 0, result.stderr
    info = json.loads(result.stdout)["demo-data-only"]
    assert Path(info["path"]) == (tmp_path / "env-home" / "demo-repos" / "demo-data-only").resolve()
