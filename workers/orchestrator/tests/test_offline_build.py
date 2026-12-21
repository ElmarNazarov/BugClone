# SPDX-License-Identifier: Apache-2.0
"""Offline-first image builds fail fast (FR-19): an offline build gets the fail-fast proxy build
arguments; builds with approved network access and every other docker command are unchanged."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest

from bugclone_orchestrator.offline_build import (
    FAIL_FAST_PROXY,
    PROXY_BUILD_ARGS,
    FailFastOfflineDocker,
    fail_fast_args,
    is_offline_build,
)

OFFLINE = ["build", "--network", "none", "--tag", "bctest-img", "--file", "Dockerfile", "ctx"]


@pytest.mark.req("FR-13", "TH-02")
def test_offline_builds_get_fail_fast_proxies_and_nothing_else_changes() -> None:
    args = fail_fast_args(OFFLINE)
    assert args[0] == "build" and args[-7:] == OFFLINE[1:]
    pairs = [args[i + 1] for i, a in enumerate(args[:-1]) if a == "--build-arg"]
    assert pairs == [f"{name}={FAIL_FAST_PROXY}" for name in PROXY_BUILD_ARGS]
    assert FAIL_FAST_PROXY.startswith("http://127.0.0.1:")
    online = ["build", "--network", "default", "--tag", "t", "ctx"]
    assert fail_fast_args(online) == online
    assert fail_fast_args(["ps", "-a"]) == ["ps", "-a"]
    assert is_offline_build(["build", "--network=none", "ctx"])
    assert not is_offline_build(["run", "--network", "none", "img"])
    # an explicitly given proxy argument is kept as is
    custom = ["build", "--build-arg", "HTTP_PROXY=http://127.0.0.1:3128", "--network", "none", "ctx"]
    kept = fail_fast_args(custom)
    assert kept.count("--build-arg") == len(PROXY_BUILD_ARGS)
    assert "HTTP_PROXY=http://127.0.0.1:3128" in kept and f"HTTP_PROXY={FAIL_FAST_PROXY}" not in kept


@pytest.mark.req("FR-13")
async def test_the_worker_runner_uses_the_fail_fast_docker_cli(short_tmp: Path, monkeypatch: Any) -> None:
    from bugclone_api.settings import Settings
    from bugclone_orchestrator import replay
    from bugclone_orchestrator.context import build_context

    seen: list[list[str]] = []

    async def fake_run(self: Any, args: Any, **kwargs: Any) -> Any:
        seen.append(list(args))
        return None

    monkeypatch.setattr("bugclone_runner.docker_cli.DockerCLI.run", fake_run)
    ctx = build_context(Settings(home=short_tmp / "home"), executor_id="bctest-offline")
    try:
        runner = ctx.runner()
        assert isinstance(runner.docker, FailFastOfflineDocker)
        await runner.docker.run(OFFLINE, timeout_s=5)
        assert seen[-1] == fail_fast_args(OFFLINE)
    finally:
        await ctx.database.dispose()
    assert isinstance(replay._default_runner(short_tmp).docker, FailFastOfflineDocker)
