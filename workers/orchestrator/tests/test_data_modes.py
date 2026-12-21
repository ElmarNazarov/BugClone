# SPDX-License-Identifier: Apache-2.0
"""Data modes of a reproduce run (FR-34).

``synthetic_only`` never asks for reference data; ``approved_reference_reduction`` cannot start
without a reference dataset and parks the run until a human approves USE_REFERENCE_DATA for exactly
that artifact (its id and content hash), before any sandbox is provisioned.
"""

from __future__ import annotations

from typing import Any

import pytest
from orch_testkit import API, FakeRunner
from sqlalchemy import select

from bugclone_api.db.models import Approval, Artifact
from bugclone_domain.enums import ApprovalStatus, ApprovalType, DataMode, RunStatus, Verdict

REFERENCE_DATASET = b'{"tables": {"public.orders": []}}'


async def _case(stack: Any) -> tuple[str, str]:
    project = await stack.project()
    source = await stack.source(project, stack.repo.bugged_sha)
    return project, str(await stack.case(project, source))


async def _approvals(stack: Any, case_id: str) -> list[dict[str, Any]]:
    async with stack.ctx.database.session() as session:
        rows = (await session.execute(select(Approval).where(Approval.case_id == case_id))).scalars()
        return [{"id": a.id, "type": a.approval_type, "status": a.status, "scope": dict(a.scope)} for a in rows]


@pytest.mark.req("FR-34")
async def test_a_synthetic_only_run_never_asks_for_reference_data(stack_factory: Any) -> None:
    async with stack_factory() as stack:
        _, case = await _case(stack)
        plan_id, _ = await stack.submit_plan(case)
        run_id = await stack.start_run(case, plan_id=plan_id, data_mode=DataMode.SYNTHETIC_ONLY.value)
        await stack.drain()
        run = await stack.run(run_id)
        assert run["verdict"] == Verdict.VERIFIED_REPRODUCTION.value, await stack.explain(run_id)
        report = (await stack.get(f"/runs/{run_id}/datasets"))["report"]
        assert report["data_mode"] == DataMode.SYNTHETIC_ONLY.value
        types = {a["type"] for a in await _approvals(stack, case)}
        assert ApprovalType.USE_REFERENCE_DATA not in types, types


@pytest.mark.req("FR-34")
async def test_an_approved_reference_reduction_needs_the_dataset_and_its_exact_approval(stack_factory: Any) -> None:
    runner = FakeRunner()
    async with stack_factory(runner=runner) as stack:
        _, case = await _case(stack)
        plan_id, _ = await stack.submit_plan(case)
        mode = DataMode.APPROVED_REFERENCE_REDUCTION.value

        # without a reference dataset the run is refused up front
        refused = await stack.client.post(
            f"{API}/cases/{case}/runs", json={"idempotency_key": "no-reference", "plan_id": plan_id, "data_mode": mode}
        )
        assert refused.status_code in (400, 422), refused.text
        assert "reference_dataset_artifact_id" in refused.text

        artifact_id = await stack.attach_evidence(
            case, REFERENCE_DATASET, role="reference_dataset", name="reference.json", media_type="application/json"
        )
        run_id = await stack.start_run(case, plan_id=plan_id, data_mode=mode, reference_dataset_artifact_id=artifact_id)
        await stack.drain()
        run = await stack.run(run_id)
        assert run["status"] == RunStatus.WAITING_APPROVAL.value, await stack.explain(run_id)
        assert runner.provisioned == [], "no sandbox before the reference data is approved"

        async with stack.ctx.database.session() as session:
            artifact = await session.get(Artifact, artifact_id)
            assert artifact is not None
            sha = artifact.sha256
        (pending,) = [a for a in await _approvals(stack, case) if a["type"] == ApprovalType.USE_REFERENCE_DATA]
        assert pending["status"] == ApprovalStatus.PENDING
        assert run["pending_approval_id"] == pending["id"]
        assert pending["scope"]["materials"] == [artifact_id]
        assert pending["scope"]["spec_hash"] == f"sha256:{sha}"
        assert pending["scope"]["destinations"] == ["local-sandbox"]

        await stack.approve(pending["id"])
        await stack.drain()
        after = await stack.run(run_id)
        assert after["pending_approval_id"] != pending["id"], await stack.explain(run_id)
        assert runner.provisioned, "the approved reference reduction goes on to the sandbox"
