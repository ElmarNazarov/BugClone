# SPDX-License-Identifier: Apache-2.0
"""Shared fixtures: locate a runnable engine or skip with the concrete reason.

The engine is resolved exactly like :class:`EngineClient` does (``BUGCLONE_ENGINE_BIN``,
``BUGCLONE_ENGINE_IMAGE``, workspace builds, ``PATH``) and probed once per session with
``engine.info``. Tests that need it skip with the reason (binary absent, blocked by Windows
Application Control, Docker unavailable) instead of failing.
"""

from __future__ import annotations

import asyncio
import json
from collections.abc import Callable, Coroutine, Iterator
from functools import cache
from pathlib import Path
from typing import Any

import pytest

from bugclone_domain.errors import BackendUnavailableError
from bugclone_engine.client import EngineCallError, EngineClient, resolve_engine_command
from bugclone_engine.golden import golden_dir


@cache
def _probe() -> tuple[tuple[str, ...] | None, str]:
    try:
        argv = resolve_engine_command()
    except BackendUnavailableError as exc:
        hint = exc.details.get("remediation", "just build-engine")
        return None, f"bugclone-engine is not available: {exc.message} (remediation: {hint})"

    async def info() -> None:
        async with EngineClient.from_command(argv, timeout_s=120) as client:
            await client.info()

    try:
        asyncio.run(info())
    except BackendUnavailableError as exc:
        return None, f"bugclone-engine cannot be started: {exc.message} ({exc.details.get('remediation', '')})"
    except EngineCallError as exc:
        return None, f"bugclone-engine does not answer engine.info: {exc.message}"
    return tuple(argv), ""


@pytest.fixture(scope="session")
def engine_command() -> tuple[str, ...]:
    argv, reason = _probe()
    if argv is None:
        pytest.skip(reason)
    return argv


@pytest.fixture
async def engine(engine_command: tuple[str, ...]) -> Any:
    async with EngineClient.from_command(engine_command, timeout_s=120) as client:
        yield client


SyncCall = Callable[[Callable[[EngineClient], Coroutine[Any, Any, Any]]], Any]


@pytest.fixture(scope="module")
def sync_engine(engine_command: tuple[str, ...]) -> Iterator[SyncCall]:
    """One engine process for a whole module, driven from synchronous (hypothesis) tests."""
    loop = asyncio.new_event_loop()
    client = EngineClient.from_command(engine_command, timeout_s=120)
    loop.run_until_complete(client.start())

    def run(fn: Callable[[EngineClient], Coroutine[Any, Any, Any]]) -> Any:
        return loop.run_until_complete(fn(client))

    try:
        yield run
    finally:
        loop.run_until_complete(client.close())
        loop.close()


@pytest.fixture(scope="session")
def golden_path() -> Path:
    return golden_dir()


@pytest.fixture(scope="session")
def golden_requests(golden_path: Path) -> list[dict[str, Any]]:
    lines = (golden_path / "requests.jsonl").read_text(encoding="utf-8").splitlines()
    return [json.loads(line) for line in lines]


@pytest.fixture(scope="session")
def golden_responses(golden_path: Path) -> dict[str, dict[str, Any]]:
    lines = (golden_path / "responses.jsonl").read_text(encoding="utf-8").splitlines()
    out = {}
    for line in lines:
        resp = json.loads(line)
        out[resp["request_id"]] = resp
    return out
