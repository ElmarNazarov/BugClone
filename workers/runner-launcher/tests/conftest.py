from __future__ import annotations

import asyncio
import shutil
import subprocess
from collections.abc import Callable, Iterator
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest

from bugclone_domain.enums import ApprovalType, RunProfile
from bugclone_domain.ids import new_id
from bugclone_domain.models.app import ApprovedLaunchManifest, AppSpec, LaunchManifest, LeaseToken
from bugclone_domain.models.policy import ProjectPolicy

FIXTURES = Path(__file__).parent / "fixtures"
POSTGRES_IMAGE = "postgres:16.16-alpine"
TEST_RUNNER_IMAGE = "bugclone/runner:dev"


def app_spec(services: list[dict[str, Any]] | None = None, **overrides: Any) -> AppSpec:
    data: dict[str, Any] = {
        "source": {"snapshot_sha256": "sha256:" + "0" * 64},
        "adapter": "test",
        "services": services
        or [
            {
                "name": "db",
                "role": "target_database",
                "image": POSTGRES_IMAGE,
                "internal_port": 5432,
                "env_keys": ["POSTGRES_PASSWORD", "POSTGRES_USER", "POSTGRES_DB"],
                "healthcheck": {"kind": "pg_ready", "interval_s": 1, "timeout_s": 90, "retries": 90},
            },
            {
                "name": "api",
                "role": "backend",
                "build_context_ref": "app",
                "internal_port": 8080,
                "env_keys": ["DATABASE_URL"],
                "depends_on": ["db"],
                "healthcheck": {"kind": "http_ready", "path": "/healthz", "interval_s": 0.5, "timeout_s": 60},
            },
        ],
        "runtime": {"cpu_cores": 2, "memory_mib": 1024, "pids": 512, "ttl_seconds": 1800},
        "database_service": "db",
        "api_service": "api",
    }
    data.update(overrides)
    return AppSpec.model_validate(data)


@pytest.fixture
def make_app() -> Callable[..., AppSpec]:
    return app_spec


def compile_manifest(
    app: AppSpec,
    *,
    policy: ProjectPolicy | None = None,
    granted: set[ApprovalType] | None = None,
    now: datetime | None = None,
) -> LaunchManifest:
    from bugclone_runner.policy import compile_launch_manifest

    manifest, decision = compile_launch_manifest(
        app,
        project_id="prj-test",
        run_id=new_id(),
        policy=policy or ProjectPolicy(allowed_profiles=[RunProfile.LOCAL_TRUSTED, RunProfile.HARDENED, RunProfile.CLUSTER]),
        granted=granted or set(),
        now=now,
    )
    assert decision.allowed, decision.violations
    return manifest


@pytest.fixture
def make_manifest() -> Callable[..., LaunchManifest]:
    return compile_manifest


def approved(manifest: LaunchManifest) -> ApprovedLaunchManifest:
    return ApprovedLaunchManifest(manifest=manifest, approval_id=None, scope_hash="sha256:" + "1" * 64)


def lease(ttl_s: int = 1800) -> LeaseToken:
    return LeaseToken(lease_id=new_id(), holder="pytest", expires_at=datetime.now(UTC) + timedelta(seconds=ttl_s))


# ----------------------------------------------------------------------------------------- docker
def _docker_ok() -> bool:
    docker = shutil.which("docker")
    if docker is None:
        return False
    try:
        proc = subprocess.run(  # noqa: S603
            [docker, "version", "--format", "{{.Server.Os}}"], capture_output=True, text=True, timeout=30, check=False
        )
    except (OSError, subprocess.TimeoutExpired):
        return False
    return proc.returncode == 0 and proc.stdout.strip() == "linux"


@pytest.fixture(scope="session")
def docker_available() -> bool:
    return _docker_ok()


@pytest.fixture(scope="session")
def runner_image(docker_available: bool) -> str:
    """Build the runner image once per session from the current sources (docker layer cache)."""
    if not docker_available:
        pytest.skip("Docker engine (linux) not available")
    from bugclone_runner.images import build_runner_image, find_repo_root

    result = asyncio.run(build_runner_image(find_repo_root(Path(__file__).resolve()), tag=TEST_RUNNER_IMAGE))
    if not result.ok:
        pytest.fail(f"runner image build failed: {result.err_text(4000)}")
    return TEST_RUNNER_IMAGE


@pytest.fixture(scope="session")
def postgres_image(docker_available: bool) -> str:
    if not docker_available:
        pytest.skip("Docker engine (linux) not available")
    docker = shutil.which("docker") or "docker"
    present = subprocess.run(  # noqa: S603
        [docker, "image", "inspect", POSTGRES_IMAGE], capture_output=True, timeout=60, check=False
    )
    if present.returncode != 0:
        pulled = subprocess.run(  # noqa: S603
            [docker, "pull", POSTGRES_IMAGE], capture_output=True, timeout=600, check=False
        )
        if pulled.returncode != 0:
            pytest.skip(f"{POSTGRES_IMAGE} not available and could not be pulled")
    return POSTGRES_IMAGE


def docker_ids(kind: str, label: str) -> list[str]:
    docker = shutil.which("docker") or "docker"
    args = {
        "container": ["ps", "--all", "--quiet"],
        "network": ["network", "ls", "--quiet"],
        "volume": ["volume", "ls", "--quiet"],
        "image": ["image", "ls", "--quiet"],
    }[kind]
    proc = subprocess.run(  # noqa: S603
        [docker, *args, "--filter", f"label={label}"], capture_output=True, text=True, timeout=60, check=False
    )
    return [line for line in proc.stdout.split() if line]


def force_remove_by_label(label: str) -> None:
    """Last-resort cleanup of every test resource carrying ``label`` (never touches anything else)."""
    docker = shutil.which("docker") or "docker"
    for kind, rm in (
        ("container", ["rm", "--force", "--volumes"]),
        ("network", ["network", "rm"]),
        ("volume", ["volume", "rm", "--force"]),
        ("image", ["image", "rm", "--force"]),
    ):
        ids = docker_ids(kind, label)
        if ids:
            subprocess.run([docker, *rm, *ids], capture_output=True, timeout=180, check=False)  # noqa: S603


@pytest.fixture
def executor_id() -> Iterator[str]:
    """Unique ``bctest-`` executor id; every resource it labels is force-removed afterwards."""
    ident = f"bctest-{new_id()[-12:]}"
    yield ident
    if _docker_ok():
        force_remove_by_label(f"org.bugclone.executor_id={ident}")


class Helpers:
    """Shared helpers exposed as a fixture (tests run with ``--import-mode=importlib``)."""

    app_spec = staticmethod(app_spec)
    compile_manifest = staticmethod(compile_manifest)
    approved = staticmethod(approved)
    lease = staticmethod(lease)
    docker_ids = staticmethod(docker_ids)
    force_remove_by_label = staticmethod(force_remove_by_label)
    fixtures = FIXTURES
    postgres_image = POSTGRES_IMAGE


@pytest.fixture
def h() -> type[Helpers]:
    return Helpers
