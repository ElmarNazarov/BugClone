# SPDX-License-Identifier: Apache-2.0
"""Sandbox image build helpers: ``python -m bugclone_runner images build [--image runner|fault-proxy]``.

Both images are built from the repository root as build context: the runner Dockerfile copies
``packages/domain`` and ``workers/runner-launcher``, the fault-proxy Dockerfile copies the single
stdlib-only proxy program from ``adapters/dependencies``. Dockerfile-specific ignore files keep every
other path out of the context.
"""

from __future__ import annotations

import shutil
from pathlib import Path

from bugclone_runner.constants import (
    DEFAULT_FAULT_PROXY_IMAGE,
    DEFAULT_RUNNER_IMAGE,
    FAULT_PROXY_DOCKERFILE,
    RUNNER_DOCKERFILE,
)
from bugclone_runner.proc import ProcResult, run_process


class RepoRootNotFoundError(FileNotFoundError):
    pass


def find_repo_root(start: Path | None = None) -> Path:
    """Nearest ancestor containing the runner Dockerfile and the domain package."""
    candidates = [start] if start is not None else [Path.cwd(), Path(__file__).resolve()]
    for origin in candidates:
        assert origin is not None
        for directory in [origin, *origin.parents]:
            if (directory / RUNNER_DOCKERFILE).is_file() and (directory / "packages" / "domain").is_dir():
                return directory
    raise RepoRootNotFoundError(
        "BugClone repository root not found (expected infrastructure/runner-images/runner/Dockerfile)"
    )


#: name -> (Dockerfile relative to the repository root, default tag, OCI title)
SANDBOX_IMAGES: dict[str, tuple[str, str, str]] = {
    "runner": (RUNNER_DOCKERFILE, DEFAULT_RUNNER_IMAGE, "bugclone-runner"),
    "fault-proxy": (FAULT_PROXY_DOCKERFILE, DEFAULT_FAULT_PROXY_IMAGE, "bugclone-fault-proxy"),
}


def image_build_argv(
    repo_root: Path,
    image: str = "runner",
    *,
    tag: str | None = None,
    docker: str | None = None,
    no_cache: bool = False,
    pull: bool = False,
) -> list[str]:
    dockerfile, default_tag, title = SANDBOX_IMAGES[image]
    argv = [
        docker or shutil.which("docker") or "docker",
        "build",
        "--file",
        str(repo_root / dockerfile),
        "--tag",
        tag or default_tag,
        "--label",
        f"org.opencontainers.image.title={title}",
    ]
    if no_cache:
        argv.append("--no-cache")
    if pull:
        argv.append("--pull")
    argv.append(str(repo_root))
    return argv


def runner_build_argv(
    repo_root: Path,
    *,
    tag: str = DEFAULT_RUNNER_IMAGE,
    docker: str | None = None,
    no_cache: bool = False,
    pull: bool = False,
) -> list[str]:
    return image_build_argv(repo_root, "runner", tag=tag, docker=docker, no_cache=no_cache, pull=pull)


async def build_runner_image(
    repo_root: Path | None = None,
    *,
    tag: str = DEFAULT_RUNNER_IMAGE,
    no_cache: bool = False,
    timeout_s: float = 1800.0,
) -> ProcResult:
    root = repo_root or find_repo_root()
    return await run_process(
        runner_build_argv(root, tag=tag, no_cache=no_cache), timeout_s=timeout_s, max_output=2 * 1024 * 1024
    )


async def build_fault_proxy_image(
    repo_root: Path | None = None,
    *,
    tag: str = DEFAULT_FAULT_PROXY_IMAGE,
    no_cache: bool = False,
    timeout_s: float = 900.0,
) -> ProcResult:
    root = repo_root or find_repo_root()
    return await run_process(
        image_build_argv(root, "fault-proxy", tag=tag, no_cache=no_cache),
        timeout_s=timeout_s,
        max_output=2 * 1024 * 1024,
    )
