# SPDX-License-Identifier: Apache-2.0
"""Fixtures of the orchestrator tests (helpers live in ``orch_testkit``)."""

from __future__ import annotations

import logging
import shutil
import sys
import tempfile
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest

sys.path.insert(0, str(Path(__file__).parent))

from orch_testkit import DemoRepo, make_demo_repo, open_stack


def _git_available() -> bool:
    return shutil.which("git") is not None


@pytest.fixture(scope="session")
def demo_repo(tmp_path_factory: pytest.TempPathFactory) -> DemoRepo:
    if not _git_available():
        pytest.skip("git is required to build the demo repository")
    return make_demo_repo(tmp_path_factory.mktemp("demo-home"))


@pytest.fixture(autouse=True)
def _isolated_env(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> Iterator[None]:
    """Never touch the developer's BugClone home or worker identity."""
    monkeypatch.setenv("BUGCLONE_HOME", str(tmp_path / "env-home"))
    for name in ("BUGCLONE_WORKER_ID", "BUGCLONE_DATABASE_URL", "BUGCLONE_CAPSULE_SIGNING_KEY_FILE"):
        monkeypatch.delenv(name, raising=False)
    yield


@pytest.fixture(autouse=True)
def _restore_logging() -> Iterator[None]:
    """``configure_logging`` (CLI) detaches the orchestrator logger from the root; undo it."""
    logger = logging.getLogger("bugclone_orchestrator")
    saved = (list(logger.handlers), logger.propagate, logger.level)
    yield
    logger.handlers[:] = saved[0]
    logger.propagate, logger.level = saved[1], saved[2]


@pytest.fixture
def short_tmp() -> Iterator[Path]:
    """A short temporary directory: the content-addressed store nests deeply and Windows paths are
    limited to 260 characters, which pytest's long ``tmp_path`` names would exceed."""
    root = Path(tempfile.mkdtemp(prefix="bc"))
    try:
        yield root
    finally:
        shutil.rmtree(root, ignore_errors=True)


@pytest.fixture
def stack_factory(short_tmp: Path, demo_repo: DemoRepo) -> Any:
    """``async with stack_factory(runner=..., engine=...) as stack`` -> a fresh API + worker stack."""
    counter = {"n": 0}

    def factory(**kwargs: Any) -> Any:
        counter["n"] += 1
        root = short_tmp / f"s{counter['n']}"
        root.mkdir()
        return open_stack(root, demo_repo, **kwargs)

    return factory
