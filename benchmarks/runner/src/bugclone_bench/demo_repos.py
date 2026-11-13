"""Local git repositories of the demo apps (bugged and fixed revisions).

The stack registers sources from local checkouts (``SourceCreate(kind=git_revision, repo_path=...,
commit=...)``). The repositories are produced by the repository's own
``scripts/demo/setup_demo_repos.py`` (two reproducible commits per demo); a JSON file with the same
shape can be passed instead when the stack runs elsewhere.
"""

from __future__ import annotations

import json
import shutil
import subprocess
import sys
from dataclasses import dataclass
from pathlib import Path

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
        proc = subprocess.run(argv, capture_output=True, text=True, timeout=SETUP_TIMEOUT_S, check=False)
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
