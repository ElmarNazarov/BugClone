# SPDX-License-Identifier: Apache-2.0
"""End to end on the Demo Order System with the real Docker runner, runner image and engine image.

API (httpx ASGI) -> outbox -> local executor -> DockerRunner sandboxes (PostgreSQL 17.5 + the demo
FastAPI service built from its Dockerfile) -> engine container (closure, reduction, negative
control) -> real oracle -> signed capsule -> standalone replay and fix verification.

Every Docker resource carries a unique ``bctest-`` executor label and is force-removed afterwards.
"""

from __future__ import annotations

import asyncio
import dataclasses
import shutil
import subprocess
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest
from orch_testkit import FAST_CONFIG, DemoRepo, open_stack
from sqlalchemy import select

from bugclone_api.db.models import Approval, Artifact, Capsule, OracleRun
from bugclone_api.services.artifacts import to_ref
from bugclone_domain.enums import ApprovalType, FixVerdict, OracleOutcome, RunStatus, Verdict
from bugclone_domain.ids import new_id
from bugclone_orchestrator import replay_capsule, verify_fix_capsule
from bugclone_orchestrator.signing import public_key

pytestmark = [pytest.mark.docker, pytest.mark.slow, pytest.mark.e2e]

RUNNER_IMAGE = "bugclone/runner:dev"
ENGINE_IMAGE = "bugclone/engine:dev"
REQUIRED_IMAGES = (RUNNER_IMAGE, ENGINE_IMAGE, "postgres:17.5-alpine", "python:3.12.12-slim-bookworm")
LABEL = "org.bugclone.executor_id"
E2E_TIMEOUT_S = 2400
E2E_CONFIG = dataclasses.replace(
    FAST_CONFIG,
    run_lease_s=300,
    activity_lease_s=900,
    outbox_lease_s=900,
    cleanup_timeout_s=180,
    max_run_retries=3,
)


def _docker(*args: str, timeout: float = 120) -> subprocess.CompletedProcess[str]:
    docker = shutil.which("docker") or "docker"
    return subprocess.run([docker, *args], capture_output=True, text=True, timeout=timeout, check=False)


def _docker_ready() -> str | None:
    if shutil.which("docker") is None:
        return "docker CLI not found"
    try:
        if _docker("info", "--format", "{{.ServerVersion}}", timeout=30).returncode != 0:
            return "Docker engine not reachable"
        for image in REQUIRED_IMAGES:
            if _docker("image", "inspect", image, "--format", "{{.Id}}", timeout=30).returncode != 0:
                return f"image {image} is not present (build or pull it first)"
    except (OSError, subprocess.TimeoutExpired) as exc:
        return f"docker unavailable: {type(exc).__name__}"
    return None


def _ids(kind: str, label: str) -> list[str]:
    args = {
        "container": ["ps", "--all", "--quiet"],
        "network": ["network", "ls", "--quiet"],
        "volume": ["volume", "ls", "--quiet"],
        "image": ["image", "ls", "--quiet"],
    }[kind]
    return [line for line in _docker(*args, "--filter", f"label={label}").stdout.split() if line]


def _force_remove(label: str) -> None:
    for kind, rm in (
        ("container", ["rm", "--force", "--volumes"]),
        ("network", ["network", "rm"]),
        ("volume", ["volume", "rm", "--force"]),
        ("image", ["image", "rm", "--force"]),
    ):
        ids = _ids(kind, label)
        if ids:
            _docker(*rm, *ids, timeout=300)


@pytest.fixture
def e2e_executor() -> Iterator[str]:
    reason = _docker_ready()
    if reason is not None:
        pytest.skip(reason)
    ident = f"bctest-e2e-{new_id()[-10:]}"
    yield ident
    _force_remove(f"{LABEL}={ident}")


async def _pending_approval(stack: Any, run: dict[str, Any]) -> ApprovalType | None:
    approval_id = run.get("pending_approval_id")
    if not approval_id:
        return None
    async with stack.ctx.database.session() as session:
        approval = await session.get(Approval, approval_id)
        return None if approval is None else ApprovalType(approval.approval_type)


async def _scenario(stack: Any, repo: DemoRepo, work: Path) -> None:
    project = await stack.project()
    source = await stack.source(project, repo.bugged_sha)
    case = await stack.case(project, source)
    plan_id, plan_approval = await stack.submit_plan(case, approve=False)
    run_id = await stack.start_run(case, plan_id=plan_id)

    await stack.drain()
    run = await stack.run(run_id)
    assert run["status"] == RunStatus.WAITING_APPROVAL.value, await stack.explain(run_id)
    assert run["pending_approval_id"] == plan_approval
    await stack.approve(plan_approval)  # a human principal (the owner token) reviews the launch plan

    egress_approved = False
    for _ in range(4):
        await stack.drain()
        run = await stack.run(run_id)
        if run["status"] != RunStatus.WAITING_APPROVAL.value:
            break
        kind = await _pending_approval(stack, run)
        assert kind == ApprovalType.ENABLE_DEPENDENCY_EGRESS, await stack.explain(run_id)
        await stack.approve(run["pending_approval_id"])  # the demo image installs pinned wheels from PyPI
        egress_approved = True

    assert run["status"] == RunStatus.COMPLETED.value, await stack.explain(run_id)
    assert run["verdict"] == Verdict.VERIFIED_REPRODUCTION.value, await stack.explain(run_id)

    datasets = await stack.get(f"/runs/{run_id}/datasets")
    report = datasets["report"]
    assert report["status"] == "one_minimal", report
    assert 0 < report["final_rows"] <= 10 < report["baseline_rows"], report

    async with stack.ctx.database.session() as session:
        rows = (
            await session.execute(
                select(OracleRun.logical_key, OracleRun.outcome, OracleRun.is_negative_control).where(
                    OracleRun.run_id == run_id
                )
            )
        ).all()
        negatives = [outcome for key, outcome, negative in rows if negative and key.startswith("eval:negative")]
        assert negatives and set(negatives) == {OracleOutcome.PASS}, rows
        replays = [o for key, o, negative in rows if not negative and key.startswith("eval:verify")]
        assert len(replays) >= 3 and set(replays) == {OracleOutcome.MATCHED_FAILURE}, rows
        capsule = (await session.execute(select(Capsule).where(Capsule.run_id == run_id))).scalar_one()
        assert capsule.capsule_artifact_id is not None, await stack.explain(run_id)
        artifact = await session.get(Artifact, capsule.capsule_artifact_id)
        assert artifact is not None
        capsule_ref = to_ref(artifact)
    bcz = work / "capsule.bcz"
    await stack.ctx.artifacts.copy_to_path(capsule_ref, bcz)
    assert _ids("container", f"{LABEL}={stack.ctx.executor_id}") == [], "the run cleaned its sandboxes"

    bugged = repo.checkout(repo.bugged_sha, work / "bugged")
    fixed = repo.checkout(repo.fixed_sha, work / "fixed")
    runner = stack.ctx.runner()
    replay = await replay_capsule(
        bcz,
        source=bugged,
        home=stack.home,
        runner=runner,
        public_key_pem=public_key(stack.home),
        require_signature=True,
        allow_dependency_egress=egress_approved,
    )
    assert replay.status == "COMPLETED", replay.model_dump_json(indent=2)
    assert replay.verdict == Verdict.VERIFIED_REPRODUCTION and replay.matches_capsule
    assert replay.negative_control is not None and replay.negative_control.outcome == OracleOutcome.PASS

    fix = await verify_fix_capsule(
        bcz,
        source=fixed,
        baseline_source=bugged,
        home=stack.home,
        runner=runner,
        allow_dependency_egress=egress_approved,
    )
    assert fix.status == "COMPLETED", fix.model_dump_json(indent=2)
    assert fix.verdict == FixVerdict.VERIFIED_ON_PATCH, fix.model_dump_json(indent=2)
    assert fix.baseline_still_fails is True
    assert _ids("container", f"{LABEL}={stack.ctx.executor_id}") == []


@pytest.mark.req("FR-17", "FR-20", "FR-22", "FR-24", "FR-25", "FR-29", "FR-30", "T-11", "T-12", "T-18")
async def test_demo_order_system_reproduces_replays_and_verifies_the_fix(
    short_tmp: Path, demo_repo: DemoRepo, e2e_executor: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("BUGCLONE_ENGINE_IMAGE", ENGINE_IMAGE)
    monkeypatch.delenv("BUGCLONE_ENGINE_BIN", raising=False)
    async with open_stack(
        short_tmp / "e2e",
        demo_repo,
        use_real_backends=True,
        executor_id=e2e_executor,
        config=E2E_CONFIG,
        runner_image=RUNNER_IMAGE,
    ) as stack:
        await asyncio.wait_for(_scenario(stack, demo_repo, short_tmp), timeout=E2E_TIMEOUT_S)
