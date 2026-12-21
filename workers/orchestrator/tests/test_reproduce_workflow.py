# SPDX-License-Identifier: Apache-2.0
"""ReproduceWorkflow end to end with the runner/engine doubles and the real oracle (Master §7.2-7.6)."""

from __future__ import annotations

from typing import Any

import pytest
from orch_testkit import FakeEngine, FakeRunner
from sqlalchemy import func, select

from bugclone_api.db.models import ActivityReceipt, Capsule, OracleRun, Sandbox
from bugclone_domain.enums import RunStatus, Verdict


async def _reproduce(stack: Any) -> tuple[str, str, str]:
    project = await stack.project()
    source = await stack.source(project, stack.repo.bugged_sha)
    case = await stack.case(project, source)
    plan_id, _ = await stack.submit_plan(case)
    run_id = await stack.start_run(case, plan_id=plan_id)
    await stack.drain()
    return project, case, run_id


@pytest.mark.req("FR-20", "FR-21", "FR-22", "FR-24", "FR-25", "T-11", "T-12")
async def test_reproduce_verifies_minimal_dataset_and_packages_a_capsule(stack_factory: Any) -> None:
    async with stack_factory() as stack:
        _, _, run_id = await _reproduce(stack)
        run = await stack.run(run_id)
        assert run["status"] == RunStatus.COMPLETED.value, await stack.explain(run_id)
        assert run["verdict"] == Verdict.VERIFIED_REPRODUCTION.value, await stack.explain(run_id)
        report = await stack.get(f"/runs/{run_id}/report")
        dataset = await stack.get(f"/runs/{run_id}/datasets")
        assert dataset["report"]["status"] == "one_minimal"
        assert dataset["report"]["final_rows"] < 10
        async with stack.ctx.database.session() as session:
            capsule = (await session.execute(select(Capsule).where(Capsule.run_id == run_id))).scalar_one()
            assert capsule.capsule_artifact_id is not None, await stack.explain(run_id)
            assert capsule.manifest_hash
            oracle_runs = (
                await session.execute(select(func.count()).select_from(OracleRun).where(OracleRun.run_id == run_id))
            ).scalar_one()
            assert oracle_runs >= 5
            sandboxes = (await session.execute(select(Sandbox).where(Sandbox.run_id == run_id))).scalars().all()
            assert sandboxes and all(s.cleanup_state == "CLEANED" for s in sandboxes)
        assert isinstance(stack.runner, FakeRunner) and not stack.runner.live
        assert isinstance(stack.engine, FakeEngine) and "closure" in stack.engine.calls
        assert report is not None


@pytest.mark.req("FR-39", "T-19")
async def test_receipts_make_completed_activities_idempotent(stack_factory: Any) -> None:
    async with stack_factory() as stack:
        _, _, run_id = await _reproduce(stack)
        async with stack.ctx.database.session() as session:
            keys = (
                (await session.execute(select(ActivityReceipt.logical_key).where(ActivityReceipt.run_id == run_id)))
                .scalars()
                .all()
            )
        assert len(keys) == len(set(keys))
        assert any(k.startswith("eval:verify:") for k in keys)
        assert any(k.startswith("provision:") for k in keys)
