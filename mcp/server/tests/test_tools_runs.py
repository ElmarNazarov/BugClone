# SPDX-License-Identifier: Apache-2.0
"""Run, event, report, oracle-result, dataset, capsule, replay and verify-fix tools against the real API."""

from __future__ import annotations

from datetime import timedelta
from typing import Any

import pytest
from sqlalchemy import update

from bugclone_api.db.models import Approval
from bugclone_api.services._common import utcnow
from bugclone_domain.enums import ExportGate, Verdict

from .conftest import PLAN, ApiEnv, structured, tool_error


async def _plan_case(api: ApiEnv) -> tuple[dict[str, Any], dict[str, Any], str]:
    project = await api.create_project()
    case = await api.create_case(project["id"])
    response = await api.client.post(
        f"/api/v1/cases/{case['id']}/plans", json={"plan": {**PLAN, "case_id": case["id"]}}, headers=api.owner.headers
    )
    assert response.status_code == 201, response.text
    return project, case, str(response.json()["plan_approval_id"])


@pytest.mark.req("FR-41", "T-21")
async def test_start_run_with_pending_plan_approval_returns_approval_required_and_starts_nothing(api: ApiEnv) -> None:
    _project, case, approval_id = await _plan_case(api)
    async with api.mcp() as mcp:
        result = structured(
            await mcp.call_tool(
                "bugclone_start_run",
                {"case_id": case["id"], "approved_spec_id": "plan-1", "idempotency_key": "run-key-0001"},
            )
        )
    assert result["outcome"] == "approval_required"
    assert result["run"] is None
    assert result["approval"]["approval_id"] == approval_id
    runs = (await api.client.get(f"/api/v1/cases/{case['id']}/runs", headers=api.owner.headers)).json()
    assert runs["items"] == []


@pytest.mark.req("FR-41", "T-21")
@pytest.mark.security
async def test_start_run_with_expired_plan_approval_is_denied_and_needs_new_review(api: ApiEnv) -> None:
    _project, case, approval_id = await _plan_case(api)
    async with api.tx() as session:
        await session.execute(
            update(Approval).where(Approval.id == approval_id).values(expires_at=utcnow() - timedelta(minutes=1))
        )
    async with api.mcp() as mcp:
        error = tool_error(
            await mcp.call_tool(
                "bugclone_start_run",
                {"case_id": case["id"], "approved_spec_id": "plan-1", "idempotency_key": "run-key-0002"},
            )
        )
    assert error["code"] == "APPROVAL_EXPIRED"
    assert error["details"]["approval_id"] == approval_id
    assert "human review" in error["message"]
    runs = (await api.client.get(f"/api/v1/cases/{case['id']}/runs", headers=api.owner.headers)).json()
    assert runs["items"] == []


@pytest.mark.req("FR-41", "T-21")
async def test_start_run_with_approved_plan_starts_the_run(api: ApiEnv) -> None:
    _project, case, approval_id = await _plan_case(api)
    approval = (await api.client.get(f"/api/v1/approvals/{approval_id}", headers=api.owner.headers)).json()
    decided = await api.client.post(
        f"/api/v1/approvals/{approval_id}/decide",
        json={"decision": "approve", "reviewed_scope_hash": approval["scope_hash"]},
        headers=api.owner.headers,
    )
    assert decided.status_code == 200, decided.text
    async with api.mcp() as mcp:
        args = {"case_id": case["id"], "approved_spec_id": "plan-1", "idempotency_key": "run-key-0003"}
        started = structured(await mcp.call_tool("bugclone_start_run", args))
        again = structured(await mcp.call_tool("bugclone_start_run", args))
    assert started["outcome"] == "started"
    assert started["run"]["status"] == "QUEUED"
    assert started["run"]["report_resource"] == f"bugclone://runs/{started['run']['run_id']}/report"
    assert again["run"]["run_id"] == started["run"]["run_id"]


@pytest.mark.req("FR-41", "G-06")
async def test_run_lifecycle_status_events_report_and_results(api: ApiEnv) -> None:
    project = await api.create_project()
    case = await api.create_case(project["id"])
    async with api.mcp() as mcp:
        started = structured(
            await mcp.call_tool("bugclone_start_run", {"case_id": case["id"], "idempotency_key": "run-key-0004"})
        )
        run_id = started["run"]["run_id"]
        status = structured(await mcp.call_tool("bugclone_get_run", {"run_id": run_id}))
        assert status["run"]["terminal"] is False
        assert status["run"]["budget"]["candidate_limit"] >= 0
        early = tool_error(await mcp.call_tool("bugclone_get_report", {"run_id": run_id}))
        assert early["code"] == "CONFLICT"
        assert "poll bugclone_get_run" in early["remediation"]

        await api.complete_run(
            run_id,
            verdict=Verdict.NO_REPRODUCTION,
            report={"summary": "not reproduced", "limitations": ["synthetic data only"]},
        )
        done = structured(await mcp.call_tool("bugclone_get_run", {"run_id": run_id}))
        assert done["run"]["status"] == "COMPLETED"
        assert done["run"]["terminal"] is True
        assert done["run"]["verdict"] == "NO_REPRODUCTION"

        events = structured(await mcp.call_tool("bugclone_list_run_events", {"run_id": run_id, "after": 0}))
        assert events["items"], "transitions produce timeline events"
        assert events["terminal_seen"] is True
        assert events["next_after"] == events["items"][-1]["seq"]
        later = structured(
            await mcp.call_tool("bugclone_list_run_events", {"run_id": run_id, "after": events["next_after"]})
        )
        assert later["items"] == [] and later["next_after"] == events["next_after"]

        report = structured(await mcp.call_tool("bugclone_get_report", {"run_id": run_id}))
        assert report["verdict"] == "NO_REPRODUCTION"
        assert report["summary"] == "not reproduced"
        assert "synthetic data only" in report["limitations"]
        assert report["report_resource"] == f"bugclone://runs/{run_id}/report"

        results = structured(await mcp.call_tool("bugclone_list_oracle_results", {"run_id": run_id}))
        assert results["items"] == []
        no_dataset = tool_error(await mcp.call_tool("bugclone_get_dataset", {"run_id": run_id}))
        assert no_dataset["code"] == "NOT_FOUND"

        artifacts = structured(await mcp.call_tool("bugclone_list_artifacts", {"run_id": run_id}))
        assert artifacts["case_id"] == case["id"]
        assert artifacts["run_id"] == run_id


@pytest.mark.req("FR-41")
async def test_cancel_run_acknowledges(api: ApiEnv) -> None:
    project = await api.create_project()
    case = await api.create_case(project["id"])
    run = await api.create_run(case["id"])
    async with api.mcp() as mcp:
        cancelled = structured(await mcp.call_tool("bugclone_cancel_run", {"run_id": run["id"]}))
        again = structured(await mcp.call_tool("bugclone_cancel_run", {"run_id": run["id"]}))
    assert cancelled["acknowledged"] is True
    assert cancelled["run"]["status"] in {"CANCELLING", "CANCELLED"}
    assert again["acknowledged"] is True


@pytest.mark.req("FR-41", "FR-36", "T-21")
async def test_capsule_request_returns_job_then_approval_handle_never_decides(api: ApiEnv) -> None:
    project = await api.create_project()
    case = await api.create_case(project["id"])
    run = await api.create_run(case["id"])
    await api.complete_run(run["id"])
    async with api.mcp() as mcp:
        requested = structured(
            await mcp.call_tool("bugclone_request_capsule", {"run_id": run["id"], "idempotency_key": "cap-key-0001"})
        )
        assert requested["outcome"] == "queued"
        capsule_id = requested["capsule"]["capsule_id"]
        assert requested["capsule"]["manifest_resource"] == f"bugclone://capsules/{capsule_id}/manifest"

        approval_id = await api.build_capsule(
            capsule_id, project_id=project["id"], run_id=run["id"], case_id=case["id"], gate=ExportGate.PASSED
        )
        assert approval_id
        status = structured(await mcp.call_tool("bugclone_get_capsule", {"capsule_id": capsule_id}))
        assert status["outcome"] == "approval_required"
        assert status["approval"]["approval_id"] == approval_id
        assert status["approval"]["approval_type"] == "EXPORT_CAPSULE"
        assert status["capsule"]["manifest_hash"]
        assert "MCP cannot approve" in status["next_step"]

        forbidden = tool_error(
            await mcp.call_tool(
                "bugclone_request_capsule",
                {"run_id": run["id"], "idempotency_key": "cap-key-0002", "variant": "SOURCE_INCLUDED"},
            )
        )
        assert forbidden["code"] == "POLICY_DENIED"
    approval = (await api.client.get(f"/api/v1/approvals/{approval_id}", headers=api.owner.headers)).json()
    assert approval["status"] == "PENDING"


@pytest.mark.req("FR-41")
async def test_replay_and_verify_fix_validate_against_the_api(api: ApiEnv) -> None:
    project = await api.create_project()
    case = await api.create_case(project["id"])
    run = await api.create_run(case["id"])
    await api.complete_run(run["id"])
    async with api.mcp() as mcp:
        requested = structured(
            await mcp.call_tool("bugclone_request_capsule", {"run_id": run["id"], "idempotency_key": "cap-key-0003"})
        )
        capsule_id = requested["capsule"]["capsule_id"]
        not_built = tool_error(
            await mcp.call_tool(
                "bugclone_replay_capsule", {"capsule_id": capsule_id, "idempotency_key": "replay-key-0001"}
            )
        )
        assert not_built["code"] == "CONFLICT"
        await api.build_capsule(capsule_id, project_id=project["id"], run_id=run["id"], case_id=case["id"])
        missing_source = tool_error(
            await mcp.call_tool(
                "bugclone_replay_capsule", {"capsule_id": capsule_id, "idempotency_key": "replay-key-0002"}
            )
        )
        assert missing_source["code"] == "VALIDATION_FAILED"
        unknown_source = tool_error(
            await mcp.call_tool(
                "bugclone_verify_fix",
                {"capsule_id": capsule_id, "approved_source_id": "src-unknown", "idempotency_key": "fix-key-0001"},
            )
        )
        assert unknown_source["code"] == "NOT_FOUND"
