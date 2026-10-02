"""Runner image build helper: ``python -m bugclone_runner images build``.

The image is built from the repository root as build context (the Dockerfile copies
``packages/domain`` and ``workers/runner-launcher``); a Dockerfile-specific ignore file keeps every
other path out of the context.
"""

from __future__ import annotations

import shutil
from pathlib import Path

from bugclone_runner.constants import DEFAULT_RUNNER_IMAGE, RUNNER_DOCKERFILE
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


def runner_build_argv(
    repo_root: Path,
    *,
    tag: str = DEFAULT_RUNNER_IMAGE,
    docker: str | None = None,
    no_cache: bool = False,
    pull: bool = False,
) -> list[str]:
    argv = [
        docker or shutil.which("docker") or "docker",
        "build",
        "--file",
        str(repo_root / RUNNER_DOCKERFILE),
        "--tag",
        tag,
        "--label",
        "org.opencontainers.image.title=bugclone-runner",
    ]
    if no_cache:
        argv.append("--no-cache")
    if pull:
        argv.append("--pull")
    argv.append(str(repo_root))
    return argv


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
