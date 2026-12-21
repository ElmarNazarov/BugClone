# SPDX-License-Identifier: Apache-2.0
"""Shared helpers for the whole-stack end-to-end tests (``tests/e2e``).

The tests drive the real Docker stack (``infrastructure/compose/compose.local.yaml``) under a
throw-away compose project ``bctest-stack-<random>`` with ephemeral loopback ports, a short
temporary ``BUGCLONE_HOME`` and a worker id equal to the project name, so the sandboxes of the run
can be found by label and removed. Nothing touches ``~/.bugclone`` or the developer stack on
7460-7462.

``scripts/dev/stack.py`` and ``scripts/demo/run_demo.py`` are imported from their directories (they
are scripts, not packages) and removed from ``sys.modules`` afterwards.
"""

from __future__ import annotations

import importlib
import os
import shutil
import stat
import subprocess
import sys
import tempfile
from collections.abc import Callable, Iterator
from pathlib import Path
from types import ModuleType

import pytest

REPO_ROOT = Path(__file__).resolve().parents[2]
SCRIPT_DIRS = (REPO_ROOT / "scripts" / "dev", REPO_ROOT / "scripts" / "demo")
SCRIPT_MODULES = ("stack", "devlib", "run_demo", "build_images", "install_smoke", "small_profile")


@pytest.fixture(scope="session")
def docker_bin() -> str:
    """Path of the docker CLI; skips when no Docker engine answers."""
    docker = shutil.which("docker")
    if docker is None:
        pytest.skip("Docker CLI is not installed")
    try:
        proc = subprocess.run(
            [docker, "version", "--format", "{{.Server.Version}}"], capture_output=True, timeout=30, check=False
        )
    except (OSError, subprocess.SubprocessError):
        pytest.skip("Docker engine is not available")
    if proc.returncode != 0:
        pytest.skip("Docker engine is not available")
    return docker


@pytest.fixture(scope="session")
def scripts() -> Iterator[tuple[ModuleType, ModuleType]]:
    """``(stack, run_demo)`` modules imported from ``scripts/``."""
    added = [str(d) for d in SCRIPT_DIRS if str(d) not in sys.path]
    sys.path[:0] = added
    try:
        yield importlib.import_module("stack"), importlib.import_module("run_demo")
    finally:
        for name in SCRIPT_MODULES:
            sys.modules.pop(name, None)
        for entry in added:
            if entry in sys.path:
                sys.path.remove(entry)


def _make_writable_and_retry(func: Callable[..., object], path: str, _exc: BaseException) -> None:
    # Git writes its object files read-only; Windows refuses to delete read-only files.
    os.chmod(path, stat.S_IWRITE | stat.S_IREAD)
    func(path)


def remove_tree(path: Path) -> None:
    if path.exists():
        shutil.rmtree(path, onexc=_make_writable_and_retry)


@pytest.fixture
def short_home() -> Iterator[Path]:
    """A short temporary BUGCLONE_HOME (Windows MAX_PATH), removed afterwards."""
    path = Path(tempfile.mkdtemp(prefix="bce-"))
    try:
        yield path
    finally:
        remove_tree(path)
        assert not path.exists(), f"temporary home {path} was not removed"


@pytest.fixture(scope="module")
def module_home() -> Iterator[Path]:
    """Like ``short_home``, shared by the tests of one module (one stack per module)."""
    path = Path(tempfile.mkdtemp(prefix="bce-"))
    try:
        yield path
    finally:
        remove_tree(path)
        assert not path.exists(), f"temporary home {path} was not removed"
