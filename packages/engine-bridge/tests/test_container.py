# SPDX-License-Identifier: Apache-2.0
"""Container mode: the engine image builds, runs locked down and leaves nothing behind."""

from __future__ import annotations

import asyncio
import importlib.metadata
import shutil
import subprocess
import uuid
from collections.abc import Iterator

import pytest

from bugclone_domain.models.dataset import DatasetSchema, Fixture
from bugclone_engine import build, golden
from bugclone_engine.client import ENV_ENGINE_BIN, ENV_ENGINE_IMAGE, EngineClient

pytestmark = [pytest.mark.docker, pytest.mark.slow]


def _run(argv: list[str]) -> str:
    return subprocess.run(argv, capture_output=True, text=True, timeout=120, check=False).stdout


def _docker() -> str:
    docker = shutil.which("docker")
    if docker is None:
        pytest.skip("docker CLI is not installed")
    probe = subprocess.run(
        [docker, "info", "--format", "{{.OSType}}"], capture_output=True, text=True, timeout=60, check=False
    )
    if probe.returncode != 0:
        pytest.skip("Docker engine is not reachable")
    if probe.stdout.strip() != "linux":
        # e.g. the Docker engine of a GitHub windows-latest runner, which only runs Windows containers
        pytest.skip(f"the engine image needs a Linux Docker engine; this one runs {probe.stdout.strip()!r} containers")
    return docker


@pytest.fixture(scope="module")
def engine_image() -> Iterator[str]:
    docker = _docker()
    tag = f"bctest-engine-{uuid.uuid4().hex[:10]}:test"
    try:
        assert build.main(["--mode", "docker", "--image", tag]) == 0
        yield tag
    finally:
        subprocess.run([docker, "image", "rm", "--force", tag], capture_output=True, timeout=120, check=False)


@pytest.mark.req("FR-28", "T-05")
@pytest.mark.security
async def test_engine_runs_in_locked_down_container(engine_image: str, monkeypatch: pytest.MonkeyPatch) -> None:
    docker = _docker()
    monkeypatch.delenv(ENV_ENGINE_BIN, raising=False)
    monkeypatch.setenv(ENV_ENGINE_IMAGE, engine_image)
    async with EngineClient(timeout_s=120) as engine:
        assert engine.command is not None and "--network" in engine.command
        info = await engine.info()
        # the engine and its bridge package carry the product version (bumped together at each release)
        assert info.engine_version == importlib.metadata.version("bugclone-engine")
        result = await engine.validate(
            DatasetSchema.model_validate(golden.SHOP_SCHEMA), Fixture.model_validate(golden.SHOP_FIXTURE)
        )
        assert result.valid
        running = await asyncio.to_thread(
            _run, [docker, "ps", "--filter", f"ancestor={engine_image}", "--format", "{{.ID}}"]
        )
        assert running.strip(), "engine container is running while the client is open"
        fmt = "{{.HostConfig.NetworkMode}} {{.HostConfig.ReadonlyRootfs}} {{.Config.User}}"
        inspect = await asyncio.to_thread(_run, [docker, "inspect", running.split()[0], "--format", fmt])
        assert inspect.split() == ["none", "true", "65532:65532"]
    for _ in range(20):
        leftover = await asyncio.to_thread(
            _run, [docker, "ps", "-a", "--filter", f"ancestor={engine_image}", "--format", "{{.ID}}"]
        )
        if not leftover.strip():
            break
        await asyncio.sleep(0.5)
    assert leftover.strip() == "", "the --rm container is gone after close()"
