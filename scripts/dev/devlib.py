# SPDX-License-Identifier: Apache-2.0
"""Shared helpers for the cross-platform developer scripts in ``scripts/dev``.

The scripts are invoked by the root ``justfile`` as ``uv run python scripts/dev/<name>.py``. They use
only the standard library (plus PyYAML where noted), run external tools with argv lists (never a
shell) and print a short, honest status line: ``OK``, ``SKIP`` (nothing to do, with the reason) or
``BLOCKED`` (a required tool is missing, with remediation).
"""

from __future__ import annotations

import os
import shutil
import subprocess
import sys
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path

EXIT_OK = 0
EXIT_FAILED = 1
EXIT_BLOCKED = 2

ENGINE_MANIFEST = Path("packages/engine-rs/Cargo.toml")
ENGINE_BINARY = "bugclone-engine"


def repo_root() -> Path:
    """Repository root: two levels above this file (``scripts/dev/devlib.py``)."""
    return Path(__file__).resolve().parents[2]


def configure_stdout() -> None:
    """Force UTF-8 output so that non-ASCII paths never crash on legacy Windows consoles."""
    for stream in (sys.stdout, sys.stderr):
        reconfigure = getattr(stream, "reconfigure", None)
        if reconfigure is not None:
            reconfigure(encoding="utf-8", errors="replace")


def cargo_home_bin() -> Path:
    cargo_home = os.environ.get("CARGO_HOME")
    base = Path(cargo_home) if cargo_home else Path.home() / ".cargo"
    return base / "bin"


def tool_env(extra_path: Sequence[Path] = ()) -> dict[str, str]:
    """Copy of the environment with ``extra_path`` directories prepended to ``PATH``."""
    env = dict(os.environ)
    prepend = [str(p) for p in extra_path if p.is_dir()]
    if prepend:
        env["PATH"] = os.pathsep.join([*prepend, env.get("PATH", "")])
    return env


def find_tool(name: str, extra_path: Sequence[Path] = ()) -> str | None:
    """Locate an executable on ``PATH`` or in ``extra_path`` (e.g. ``~/.cargo/bin``)."""
    search = os.pathsep.join([*(str(p) for p in extra_path), os.environ.get("PATH", "")])
    return shutil.which(name, path=search)


def find_cargo() -> str | None:
    return find_tool("cargo", [cargo_home_bin()])


@dataclass(frozen=True)
class Outcome:
    code: int
    message: str


def run(
    argv: Sequence[str],
    *,
    cwd: Path,
    env: Mapping[str, str] | None = None,
    timeout: float | None = None,
) -> int:
    """Run ``argv`` streaming its output; return the exit status (124 on timeout)."""
    print("$ " + " ".join(_display(a) for a in argv), flush=True)
    try:
        completed = subprocess.run(list(argv), cwd=cwd, env=dict(env) if env else None, timeout=timeout, check=False)
    except subprocess.TimeoutExpired:
        print(f"ERROR: command timed out after {timeout} s", file=sys.stderr)
        return 124
    except OSError as exc:
        print(f"ERROR: cannot start {argv[0]}: {exc.strerror or exc}", file=sys.stderr)
        return 127
    return completed.returncode


def capture(argv: Sequence[str], *, cwd: Path, env: Mapping[str, str] | None = None, timeout: float = 120) -> str:
    """Run ``argv`` and return stdout; raise ``RuntimeError`` with a bounded message on failure."""
    try:
        completed = subprocess.run(
            list(argv),
            cwd=cwd,
            env=dict(env) if env else None,
            timeout=timeout,
            check=False,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
        )
    except (OSError, subprocess.TimeoutExpired) as exc:
        raise RuntimeError(f"{argv[0]} failed to run: {type(exc).__name__}") from exc
    if completed.returncode != 0:
        tail = (completed.stderr or completed.stdout).strip().splitlines()[-5:]
        raise RuntimeError(f"{Path(argv[0]).name} exited with {completed.returncode}: " + " | ".join(tail))
    return completed.stdout


def capture_quiet(argv: Sequence[str], *, cwd: Path, timeout: float = 60) -> int:
    """Run ``argv`` discarding its output (best-effort cleanup); return the exit status."""
    try:
        return subprocess.run(list(argv), cwd=cwd, capture_output=True, timeout=timeout, check=False).returncode
    except (OSError, subprocess.TimeoutExpired):
        return 127


def _display(arg: str) -> str:
    return f'"{arg}"' if (" " in arg or not arg) else arg


def report(outcome: Outcome) -> int:
    stream = sys.stdout if outcome.code == EXIT_OK else sys.stderr
    print(outcome.message, file=stream)
    return outcome.code
