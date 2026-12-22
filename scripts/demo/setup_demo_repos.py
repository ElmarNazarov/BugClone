#!/usr/bin/env python3
# SPDX-License-Identifier: Apache-2.0
"""Create local git repositories for the fictional demo apps.

For every demo under ``examples/`` this builds ``{BUGCLONE_HOME}/demo-repos/<name>`` with exactly
two commits on ``main``:

1. the bugged revision (the demo without its ``patches/`` directory; the top-level ``patches:``
   list is removed from the committed ``bugclone.app.yaml`` as well, because the repository does
   not ship the patch files and the app adapter rejects a manifest that names missing files);
2. the fixed revision (all known-good patches from ``patches/`` applied).

Commits use the fictional identity ``BugClone Demo <demo@example.invalid>`` and fixed dates, so
the SHAs are reproducible. Git runs isolated from the user's global/system configuration (no
hooks, no signing). Re-running is idempotent: an up-to-date repository is left untouched, an
outdated BugClone demo repository is replaced, and any other existing directory is never touched.

Prints ``{"<name>": {"path": ..., "bugged_sha": ..., "fixed_sha": ...}}`` as JSON on stdout.
``BUGCLONE_HOME`` defaults to ``~/.bugclone``. Standard library only.
"""

from __future__ import annotations

import argparse
import json
import os
import secrets
import shutil
import stat
import subprocess
import sys
import tempfile
from pathlib import Path
from typing import Any

DEMOS = ("demo-order-system", "demo-api", "demo-data-only", "warehouse-crm", "demo-source-included", "demo-events")
DEFAULT_EXAMPLES = Path(__file__).resolve().parents[2] / "examples"
DEMO_NAME = "BugClone Demo"
DEMO_EMAIL = "demo@example.invalid"
BUGGED_DATE = "2026-01-05T09:00:00+00:00"
FIXED_DATE = "2026-01-06T09:00:00+00:00"
IGNORED = ("patches", "__pycache__", "node_modules", ".pytest_cache", ".ruff_cache", "*.pyc", ".venv")
EXIT_FOREIGN_DESTINATION = 2
EXIT_GIT_FAILURE = 3
MANIFEST = "bugclone.app.yaml"


class SetupError(Exception):
    def __init__(self, message: str, exit_code: int) -> None:
        super().__init__(message)
        self.exit_code = exit_code


class Git:
    """Runs git with an isolated, empty configuration and the fictional demo identity."""

    def __init__(self, scratch: Path) -> None:
        self.global_config = scratch / "gitconfig"
        self.global_config.write_text("", encoding="utf-8")
        self.hooks = scratch / "no-hooks"
        self.hooks.mkdir()

    def env(self, date: str | None = None) -> dict[str, str]:
        env = {k: v for k, v in os.environ.items() if not k.startswith("GIT_")}
        env.update(
            {
                "GIT_CONFIG_GLOBAL": str(self.global_config),
                "GIT_CONFIG_NOSYSTEM": "1",
                "GIT_TERMINAL_PROMPT": "0",
            }
        )
        if date is not None:
            env.update({"GIT_AUTHOR_DATE": date, "GIT_COMMITTER_DATE": date})
        return env

    def __call__(self, cwd: Path, *args: str, date: str | None = None) -> str:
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
            f"core.hooksPath={self.hooks}",
            *args,
        ]
        result = subprocess.run(argv, cwd=cwd, env=self.env(date), capture_output=True, text=True, timeout=120)
        if result.returncode != 0:
            raise SetupError(f"git {args[0]} failed in {cwd.name}: {result.stderr.strip()[-500:]}", EXIT_GIT_FAILURE)
        return result.stdout.strip()


def _force_remove(path: Path) -> None:
    def retry(func: Any, target: str, _exc: BaseException) -> None:
        os.chmod(target, stat.S_IWRITE)  # git marks object files read-only on Windows
        func(target)

    shutil.rmtree(path, onexc=retry)


def strip_patches_block(text: str) -> str:
    """Remove the top-level ``patches:`` key (and its indented items) from a manifest text.

    Only that block changes; every other line, comment and the key order stay byte-identical. A
    manifest without the key is returned unchanged.
    """
    out: list[str] = []
    skipping = False
    for line in text.splitlines(keepends=True):
        top_level = bool(line.strip()) and not line[0].isspace() and not line.lstrip().startswith("#")
        if top_level:
            skipping = line.rstrip().split("#", 1)[0].strip() == "patches:"
            if skipping:
                continue
        elif skipping and (not line.strip() or line[0].isspace()):
            continue
        out.append(line)
    return "".join(out)


def build_repo(git: Git, demo_dir: Path, target: Path) -> tuple[str, str]:
    """Create the two-commit repository in ``target`` (which must not exist)."""
    shutil.copytree(demo_dir, target, ignore=shutil.ignore_patterns(*IGNORED))
    manifest = target / MANIFEST
    text = manifest.read_text(encoding="utf-8")
    manifest.write_text(strip_patches_block(text), encoding="utf-8", newline="")
    patches = sorted((demo_dir / "patches").glob("*.patch"))
    if not patches:
        raise SetupError(f"{demo_dir.name} has no patches/*.patch", EXIT_GIT_FAILURE)
    git(target, "init", "-q", "-b", "main")
    git(target, "add", "-A")
    git(target, "commit", "-q", "-m", f"{demo_dir.name}: bugged revision (fictional demo)", date=BUGGED_DATE)
    for patch in patches:
        git(target, "apply", "--whitespace=nowarn", str(patch))
    git(target, "add", "-A")
    message = f"{demo_dir.name}: apply known-good fix\n\n" + "\n".join(f"- {p.name}" for p in patches)
    git(target, "commit", "-q", "-m", message, date=FIXED_DATE)
    return git(target, "rev-parse", "HEAD~1"), git(target, "rev-parse", "HEAD")


def existing_state(git: Git, path: Path) -> tuple[bool, tuple[str, str] | None]:
    """(is a BugClone demo repo, (bugged, fixed) SHAs if clean with exactly our two commits)."""
    if not (path / ".git").is_dir():
        return False, None
    try:
        emails = git(path, "log", "--all", "--format=%ae%n%ce").split()
        commits = git(path, "rev-list", "--all").split()
        dirty = git(path, "status", "--porcelain", "--untracked-files=all")
    except SetupError:
        return False, None
    if not emails or any(e != DEMO_EMAIL for e in emails):
        return False, None
    if len(commits) != 2 or dirty:
        return True, None
    return True, (git(path, "rev-parse", "HEAD~1"), git(path, "rev-parse", "HEAD"))


def setup_demo(git: Git, examples: Path, repos: Path, name: str, scratch: Path) -> dict[str, str]:
    demo_dir = examples / name
    if not (demo_dir / "bugclone.app.yaml").is_file():
        raise SetupError(f"unknown demo {name!r}", EXIT_GIT_FAILURE)
    staging = scratch / f"build-{name}"
    bugged, fixed = build_repo(git, demo_dir, staging)
    destination = repos / name
    action = "created"
    if destination.exists():
        ours, shas = existing_state(git, destination)
        if not ours:
            raise SetupError(
                f"{destination} exists and is not a BugClone demo repository; move it away first",
                EXIT_FOREIGN_DESTINATION,
            )
        if shas == (bugged, fixed):
            action = "unchanged"
        else:
            trash = repos / f".replaced-{name}-{secrets.token_hex(4)}"
            destination.rename(trash)
            _force_remove(trash)
            action = "replaced"
    if action != "unchanged":
        shutil.move(str(staging), str(destination))
    print(f"{name}: {action}", file=sys.stderr)
    return {"path": str(destination), "bugged_sha": bugged, "fixed_sha": fixed}


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=(__doc__ or "").splitlines()[0])
    parser.add_argument("--home", type=Path, help="BugClone home (default: $BUGCLONE_HOME or ~/.bugclone)")
    parser.add_argument("--demo", action="append", choices=DEMOS, help="only this demo (repeatable)")
    parser.add_argument("--examples", type=Path, default=DEFAULT_EXAMPLES, help=argparse.SUPPRESS)
    args = parser.parse_args(argv)
    if shutil.which("git") is None:
        print("git is required but was not found on PATH", file=sys.stderr)
        return EXIT_GIT_FAILURE
    home = args.home or Path(os.environ.get("BUGCLONE_HOME") or Path.home() / ".bugclone")
    repos = home.expanduser().resolve() / "demo-repos"
    repos.mkdir(parents=True, exist_ok=True)
    result: dict[str, dict[str, str]] = {}
    with tempfile.TemporaryDirectory(prefix=".staging-", dir=repos) as tmp:
        scratch = Path(tmp)
        git = Git(scratch)
        try:
            for name in args.demo or DEMOS:
                result[name] = setup_demo(git, args.examples.resolve(), repos, name, scratch)
        except SetupError as exc:
            print(str(exc), file=sys.stderr)
            return exc.exit_code
        finally:
            for leftover in scratch.glob("build-*"):
                _force_remove(leftover)
    print(json.dumps(result, indent=2, sort_keys=True))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
