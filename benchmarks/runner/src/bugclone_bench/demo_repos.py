# SPDX-License-Identifier: Apache-2.0
"""Local git repositories of the demo apps (bugged and fixed revisions).

The stack registers sources from local checkouts (``SourceCreate(kind=git_revision, repo_path=...,
commit=...)``). The repositories are produced by the repository's own
``scripts/demo/setup_demo_repos.py`` (two reproducible commits per demo); a JSON file with the same
shape can be passed instead when the stack runs elsewhere.
"""

from __future__ import annotations

import json
import os
import shutil
import stat
import subprocess
import sys
import tempfile
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from bugclone_bench.backends.base import BenchBlocked
from bugclone_bench.paths import repo_root
from bugclone_bench.suite import APPS, Revision

#: A syntactically valid commit id that no demo repository contains (curated infrastructure cases).
UNAVAILABLE_COMMIT = "0" * 40
SETUP_TIMEOUT_S = 300.0


@dataclass(frozen=True)
class DemoRepo:
    path: str
    bugged_sha: str
    fixed_sha: str

    def commit(self, revision: Revision) -> str:
        if revision == Revision.BUGGED:
            return self.bugged_sha
        if revision == Revision.FIXED:
            return self.fixed_sha
        return UNAVAILABLE_COMMIT


def _is_sha(value: object) -> bool:
    return isinstance(value, str) and len(value) in (40, 64) and all(c in "0123456789abcdef" for c in value)


def parse_demo_repos(data: object) -> dict[str, DemoRepo]:
    if not isinstance(data, dict):
        raise ValueError("demo repository map must be a JSON object")
    repos: dict[str, DemoRepo] = {}
    for name, entry in data.items():
        if name not in APPS:
            continue
        if not isinstance(entry, dict):
            raise ValueError(f"demo repository entry for {name} must be an object")
        path, bugged, fixed = entry.get("path"), entry.get("bugged_sha"), entry.get("fixed_sha")
        if not isinstance(path, str) or not path or not _is_sha(bugged) or not _is_sha(fixed):
            raise ValueError(f"demo repository entry for {name} needs path, bugged_sha and fixed_sha")
        repos[name] = DemoRepo(path=path, bugged_sha=str(bugged), fixed_sha=str(fixed))
    return repos


def load_demo_repos_file(path: Path) -> dict[str, DemoRepo]:
    try:
        return parse_demo_repos(json.loads(path.read_text(encoding="utf-8")))
    except (OSError, ValueError) as exc:
        raise BenchBlocked(
            f"cannot read the demo repository map ({exc.__class__.__name__})",
            "pass the JSON printed by scripts/demo/setup_demo_repos.py with --demo-repos",
        ) from exc


#: Fictional identity and fixed dates of the benchmark's demo commits (reproducible SHAs).
DEMO_NAME = "BugClone Demo"
DEMO_EMAIL = "demo@example.invalid"
BUGGED_DATE = "2026-01-05T09:00:00+00:00"
FIXED_DATE = "2026-01-06T09:00:00+00:00"
IGNORED = ("__pycache__", "node_modules", ".pytest_cache", ".ruff_cache", "*.pyc", ".venv")


def _demo_git(repo: Path, scratch: Path, *args: str, date: str) -> str:
    """git with an empty, isolated configuration (no hooks, no signing) and the fictional identity."""
    env = {k: v for k, v in os.environ.items() if not k.startswith("GIT_")}
    env.update(
        {
            "GIT_CONFIG_GLOBAL": str(scratch / "gitconfig"),
            "GIT_CONFIG_NOSYSTEM": "1",
            "GIT_TERMINAL_PROMPT": "0",
            "GIT_AUTHOR_DATE": date,
            "GIT_COMMITTER_DATE": date,
        }
    )
    argv = [
        "git",
        "-c",
        f"user.name={DEMO_NAME}",
        "-c",
        f"user.email={DEMO_EMAIL}",
        "-c",
        "core.autocrlf=false",
        "-c",
        "core.fileMode=false",
        "-c",
        "commit.gpgsign=false",
        "-c",
        f"core.hooksPath={scratch / 'no-hooks'}",
        "-C",
        str(repo),
        *args,
    ]
    proc = subprocess.run(
        argv, capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=120, env=env, check=False
    )
    if proc.returncode != 0:
        raise BenchBlocked(
            f"git {args[0]} failed while building the {repo.name} benchmark repository",
            "check that git works, or pass --demo-repos with prepared repositories",
        )
    return proc.stdout.strip()


def build_bench_repos(home: Path, apps: list[str]) -> dict[str, DemoRepo]:
    """Two-commit repositories of the demo apps under ``<home>/bench-repos/<app>`` (idempotent).

    Commit 1 is ``examples/<app>`` as committed (bugged), commit 2 applies every
    ``patches/*.patch`` (known-good). Unlike ``scripts/demo/setup_demo_repos.py`` the ``patches/``
    directory stays in both commits, because every demo's ``bugclone.app.yaml`` lists its patches and
    the app adapter rejects a snapshot whose manifest references missing paths. Fixed identity and
    dates make the SHAs reproducible; an existing repository with the expected two commits is reused.
    """
    if shutil.which("git") is None:
        raise BenchBlocked("git is not installed", "install git, or pass --demo-repos with prepared repositories")
    examples = repo_root() / "examples"
    base = home / "bench-repos"
    base.mkdir(parents=True, exist_ok=True)
    scratch = Path(tempfile.mkdtemp(prefix=".git-scratch-", dir=base))
    (scratch / "no-hooks").mkdir()
    (scratch / "gitconfig").write_text("", encoding="utf-8")
    repos: dict[str, DemoRepo] = {}
    try:
        for app in sorted(set(apps)):
            source = examples / app
            if app not in APPS or not (source / "bugclone.app.yaml").is_file():
                raise BenchBlocked(f"unknown demo app {app!r}", f"use one of {', '.join(APPS)}")
            target = base / app
            if (target / ".git").is_dir():
                try:
                    shas = _demo_git(target, scratch, "rev-list", "--reverse", "HEAD", date=BUGGED_DATE).split()
                    dirty = _demo_git(target, scratch, "status", "--porcelain", date=BUGGED_DATE)
                except BenchBlocked:
                    shas, dirty = [], "unreadable"
                if len(shas) == 2 and not dirty:
                    repos[app] = DemoRepo(path=str(target), bugged_sha=shas[0], fixed_sha=shas[1])
                    continue
                remove_readonly_tree(target)
            shutil.copytree(source, target, ignore=shutil.ignore_patterns(*IGNORED))
            patches = sorted((target / "patches").glob("*.patch"))
            if not patches:
                raise BenchBlocked(f"{app} has no patches/*.patch", "restore the demo's known-good patches")
            _demo_git(target, scratch, "init", "-q", "-b", "main", date=BUGGED_DATE)
            _demo_git(target, scratch, "add", "-A", date=BUGGED_DATE)
            bugged_message = f"{app}: bugged revision (fictional demo)"
            _demo_git(target, scratch, "commit", "-q", "-m", bugged_message, date=BUGGED_DATE)
            for patch in patches:
                _demo_git(target, scratch, "apply", "--whitespace=nowarn", f"patches/{patch.name}", date=FIXED_DATE)
            _demo_git(target, scratch, "add", "-A", date=FIXED_DATE)
            _demo_git(target, scratch, "commit", "-q", "-m", f"{app}: apply known-good fix", date=FIXED_DATE)
            repos[app] = DemoRepo(
                path=str(target),
                bugged_sha=_demo_git(target, scratch, "rev-parse", "HEAD~1", date=FIXED_DATE),
                fixed_sha=_demo_git(target, scratch, "rev-parse", "HEAD", date=FIXED_DATE),
            )
    finally:
        remove_readonly_tree(scratch)
    return repos


def remove_readonly_tree(path: Path) -> None:
    """Delete a directory tree, including git's read-only object files on Windows."""

    def make_writable(func: Any, target: str, _exc: BaseException) -> None:
        try:
            os.chmod(target, stat.S_IWRITE | stat.S_IREAD)
            func(target)
        except OSError:
            return

    if path.exists():
        shutil.rmtree(path, onexc=make_writable)


def setup_demo_repos(home: Path, apps: list[str]) -> dict[str, DemoRepo]:
    """Run ``scripts/demo/setup_demo_repos.py --home <home> --demo ...`` (argv list, no shell)."""
    script = repo_root() / "scripts" / "demo" / "setup_demo_repos.py"
    if not script.is_file():
        raise BenchBlocked("scripts/demo/setup_demo_repos.py not found", "run from a BugClone checkout")
    if shutil.which("git") is None:
        raise BenchBlocked("git is not installed", "install git, or pass --demo-repos with prepared repositories")
    argv = [sys.executable, str(script), "--home", str(home)]
    for app in sorted(set(apps)):
        argv += ["--demo", app]
    try:
        proc = subprocess.run(
            argv,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=SETUP_TIMEOUT_S,
            check=False,
        )
    except (OSError, subprocess.SubprocessError) as exc:
        raise BenchBlocked(
            f"demo repository setup failed to start ({exc.__class__.__name__})",
            "run scripts/demo/setup_demo_repos.py manually and pass its output with --demo-repos",
        ) from exc
    if proc.returncode != 0:
        raise BenchBlocked(
            f"demo repository setup exited with {proc.returncode}",
            "run scripts/demo/setup_demo_repos.py manually and pass its output with --demo-repos",
        )
    try:
        repos = parse_demo_repos(json.loads(proc.stdout))
    except ValueError as exc:
        raise BenchBlocked(
            "demo repository setup printed an unexpected result",
            "run scripts/demo/setup_demo_repos.py manually and pass its output with --demo-repos",
        ) from exc
    missing = sorted(set(apps) - set(repos))
    if missing:
        raise BenchBlocked(
            f"demo repositories missing for {', '.join(missing)}", "check scripts/demo/setup_demo_repos.py output"
        )
    return repos
