# SPDX-License-Identifier: Apache-2.0
"""Base images are pulled by the Docker daemon before a sandbox image build (stage 24, cluster-live).

BuildKit fetches registry tokens on the client side (the docker CLI's session), so a worker whose
NetworkPolicy allows only the remote runner host could not build ``FROM node:...``: the Helm demo
failed with "failed to fetch anonymous token ... i/o timeout". A daemon-side ``docker pull`` first
puts the base image in the runner host's store, and BuildKit then resolves it locally. The pull
does not widen egress: the daemon fetched base images before as well; ``--network`` of the build
governs RUN steps only.
"""

from __future__ import annotations

from collections.abc import Sequence
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest

from bugclone_runner.build_context import dockerfile_base_images
from bugclone_runner.docker_cli import DockerCLI
from bugclone_runner.docker_runner import DockerRunner
from bugclone_runner.naming import network_name, project_name
from bugclone_runner.proc import ProcResult
from bugclone_runner.sandbox_state import SandboxRecord, write_record

RUNTIME_ID = "01a29021-d01a-73e3-9182-c6e625b01a3c"


@pytest.mark.req("FR-13", "T-31")
def test_dockerfile_base_images_skips_stages_scratch_and_arguments() -> None:
    text = (
        "# syntax=docker/dockerfile:1\n"
        "ARG BASE=python:3.12-slim\n"
        "FROM --platform=linux/amd64 node:24.19.0-alpine3.24 AS deps\n"
        "RUN npm ci\n"
        "from deps as build\n"
        "FROM \\\n"
        "  registry.example.test/team/base@sha256:" + "a" * 64 + "\n"
        "FROM $BASE\n"
        "FROM scratch\n"
        "FROM node:24.19.0-alpine3.24\n"
        "FROM Bad Image\n"
    )
    assert dockerfile_base_images(text) == [
        "node:24.19.0-alpine3.24",
        "registry.example.test/team/base@sha256:" + "a" * 64,
    ]


class RecordingDocker(DockerCLI):
    def __init__(self, present: set[str]) -> None:
        super().__init__(docker="docker-test-double", env={})
        self.present = present
        self.calls: list[list[str]] = []

    async def run(
        self,
        args: Sequence[str],
        *,
        input_bytes: bytes | None = None,
        timeout_s: float = 60.0,
        max_output: int = 1 << 20,
    ) -> ProcResult:
        argv = [str(a) for a in args]
        self.calls.append(argv)
        code = 0
        if argv[:2] == ["image", "inspect"]:
            code = 0 if argv[-1] in self.present else 1
        return ProcResult(argv=argv, returncode=code, stdout=b"", stderr=b"", duration_ms=1)


@pytest.mark.req("FR-13", "FP-26", "T-31")
async def test_build_pulls_missing_base_images_through_the_daemon_first(tmp_path: Path, h: Any) -> None:
    snapshot = tmp_path / "snapshot"
    (snapshot / "app").mkdir(parents=True)
    (snapshot / "app" / "Dockerfile").write_text(
        "FROM node:24.19.0-alpine3.24 AS deps\nFROM deps\nFROM postgres:16.16-alpine\n", encoding="utf-8"
    )
    docker = RecordingDocker(present={"postgres:16.16-alpine"})
    runner = DockerRunner(home=tmp_path / "home", docker=docker, executor_id="exec-1")
    manifest = h.compile_manifest(h.app_spec())
    now = datetime.now(UTC)
    record = SandboxRecord(
        runtime_id=RUNTIME_ID,
        run_id=manifest.run_id,
        project_id=manifest.project_id,
        executor_id="exec-1",
        manifest=manifest,
        created_at=now,
        expires_at=now + timedelta(seconds=600),
        project_name=project_name(RUNTIME_ID),
        network_name=network_name(RUNTIME_ID),
    )
    write_record(runner.home, record)
    built = await runner._build_images(record, snapshot)
    assert set(built) == {"api"}
    verbs = [c[0] if c[0] != "image" else " ".join(c[:2]) for c in docker.calls]
    assert verbs == ["image inspect", "pull", "image inspect", "build"], docker.calls
    assert docker.calls[1] == ["pull", "node:24.19.0-alpine3.24"]
    build = docker.calls[-1]
    assert build[build.index("--network") + 1] == "none"
