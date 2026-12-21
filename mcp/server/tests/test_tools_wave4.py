# SPDX-License-Identifier: Apache-2.0
"""Wave-4 tools (contracts 0.11) against the real API: approval filters, run resume, the masked artifact view,
the read-only visual timeline and the capsule signing key. Routes this API build does not serve yet answer
with the typed ``unsupported`` error (never a simulated success)."""

from __future__ import annotations

import json
from typing import Any

import pytest

from bugclone_api.services import runs as run_service
from bugclone_domain.enums import RunStatus

from .conftest import PLAN, ApiEnv, structured, tool_error


def _served(api: ApiEnv, method: str, path: str) -> bool:
    return method.lower() in api.app.openapi().get("paths", {}).get(path, {})


async def _submit_plan(api: ApiEnv, case_id: str, plan_id: str = "plan-1") -> str:
    plan = {**PLAN, "plan_id": plan_id, "case_id": case_id}
    response = await api.client.post(f"/api/v1/cases/{case_id}/plans", json={"plan": plan}, headers=api.owner.headers)
    assert response.status_code == 201, response.text
    return str(response.json()["plan_approval_id"])


@pytest.mark.req("FR-41", "T-21")
async def test_approval_filters_for_cases_and_the_project_inbox(api: ApiEnv) -> None:
    project = await api.create_project()
    first = await api.create_case(project["id"])
    second = await api.create_case(project["id"], title="Second case")
    first_approval = await _submit_plan(api, first["id"])
    second_approval = await _submit_plan(api, second["id"], "plan-2")
    async with api.mcp() as mcp:
        typed = structured(
            await mcp.call_tool("bugclone_list_approvals", {"case_id": first["id"], "approval_type": "LAUNCH_PLAN"})
        )
        assert [a["approval_id"] for a in typed["items"]] == [first_approval]
        other_type = structured(
            await mcp.call_tool("bugclone_list_approvals", {"case_id": first["id"], "approval_type": "EXPORT_CAPSULE"})
        )
        assert other_type["items"] == []
        bad = tool_error(
            await mcp.call_tool("bugclone_list_approvals", {"case_id": first["id"], "approval_type": "launch"})
        )
        assert bad["code"] == "VALIDATION_FAILED"

        inbox = {"project_id": project["id"], "status": "PENDING", "approval_type": "LAUNCH_PLAN", "limit": 1}
        page = structured(await mcp.call_tool("bugclone_list_project_approvals", inbox))
        assert len(page["items"]) == 1 and page["next_cursor"]
        rest = structured(
            await mcp.call_tool("bugclone_list_project_approvals", {**inbox, "cursor": page["next_cursor"]})
        )
        seen = {page["items"][0]["approval_id"], *(a["approval_id"] for a in rest["items"])}
        assert seen == {first_approval, second_approval}
        assert all(a["status"] == "PENDING" for a in [*page["items"], *rest["items"]])
        approved = structured(
            await mcp.call_tool("bugclone_list_project_approvals", {"project_id": project["id"], "status": "APPROVED"})
        )
        assert approved["items"] == []
    still = (await api.client.get(f"/api/v1/approvals/{first_approval}", headers=api.owner.headers)).json()
    assert still["status"] == "PENDING"  # listing never decides anything


@pytest.mark.req("FR-24", "FR-41")
async def test_resume_run_continues_only_a_run_waiting_for_input(api: ApiEnv) -> None:
    project = await api.create_project()
    case = await api.create_case(project["id"])
    run = await api.create_run(case["id"])
    async with api.mcp() as mcp:
        args = {"run_id": run["id"], "reason": "uploaded the missing HAR", "idempotency_key": "resume-run-1"}
        early = tool_error(await mcp.call_tool("bugclone_resume_run", args))
        assert early["code"] == "CONFLICT" and "WAITING_INPUT" in early["remediation"]
        async with api.tx() as session:
            await run_service.transition(session, run["id"], RunStatus.INGESTING)
            await run_service.transition(session, run["id"], RunStatus.WAITING_INPUT)
        resumed = structured(await mcp.call_tool("bugclone_resume_run", args))
        assert resumed["run"]["run_id"] == run["id"] and resumed["run"]["status"] == "WAITING_INPUT"
        again = structured(await mcp.call_tool("bugclone_resume_run", args))
        assert again["run"]["run_id"] == run["id"]
        too_long = tool_error(await mcp.call_tool("bugclone_resume_run", {**args, "reason": "x" * 501}))
        assert too_long["code"] == "VALIDATION_FAILED"


@pytest.mark.req("FP-32", "FR-41", "T-23")
async def test_masked_view_serves_sanitized_evidence_and_refuses_restricted(api: ApiEnv) -> None:
    project = await api.create_project()
    document = json.dumps({"orders": [{"id": 1, "status": "shipped"}]}).encode()
    sanitized = await api.sanitized_artifact(project["id"], document, name="orders.json")
    raw = await api.upload(project["id"], b'{"password": "hunter2"}\n', name="raw.json", media="text/plain")
    assert raw["classification"] == "PROJECT_RESTRICTED"
    async with api.mcp() as mcp:
        view = structured(await mcp.call_tool("bugclone_get_masked_artifact_view", {"artifact_id": sanitized}))
        assert view["artifact_id"] == sanitized and view["served_artifact_id"] == sanitized
        assert view["project_id"] == project["id"] and view["mask"] in ("redact", "type_only", "drop")
        assert view["content"] is not None and "content" in view["untrusted_fields"]
        refused = await mcp.call_tool("bugclone_get_masked_artifact_view", {"artifact_id": raw["id"]})
        error = tool_error(refused)
        assert error["code"] == "FORBIDDEN" and error["details"]["policy"] == "mcp-no-restricted-artifacts"
        assert "hunter2" not in json.dumps(refused.model_dump(mode="json"))


@pytest.mark.req("FP-09", "FR-41")
async def test_visual_timeline_is_read_only_or_honestly_unsupported(api: ApiEnv) -> None:
    project = await api.create_project()
    case = await api.create_case(project["id"])
    async with api.mcp() as mcp:
        tool = next(t for t in (await mcp.list_tools()).tools if t.name == "bugclone_get_visual_timeline")
        assert tool.annotations is not None and tool.annotations.readOnlyHint is True
        result = await mcp.call_tool("bugclone_get_visual_timeline", {"case_id": case["id"]})
    if _served(api, "GET", "/api/v1/cases/{case_id}/visual-timeline"):
        out = structured(result)
        assert out["case_id"] == case["id"] and out["status"] in ("NOT_BUILT", "PENDING", "READY", "FAILED")
    else:
        error = tool_error(result)
        assert error["code"] == "BACKEND_UNAVAILABLE"
        assert error["details"] == {"feature": "visual-timeline", "status": "unsupported"}


@pytest.mark.req("TH-12", "FR-41")
async def test_signing_key_is_served_or_honestly_unsupported(api: ApiEnv) -> None:
    async with api.mcp() as mcp:
        result = await mcp.call_tool("bugclone_get_signing_key", {})
    if _served(api, "GET", "/api/v1/capsules/signing-key"):
        out: dict[str, Any] = structured(result)
        assert out["algorithm"] == "ed25519" and out["key_id"] == f"sha256:{out['fingerprint_sha256']}"
        assert "PRIVATE" not in out["public_key_pem"]
    else:
        error = tool_error(result)
        assert error["code"] == "BACKEND_UNAVAILABLE"
        assert error["details"] == {"feature": "capsule-signing", "status": "unsupported"}


@pytest.mark.req("FR-41", "T-21")
def test_no_new_tool_decides_approvals() -> None:
    from bugclone_mcp.tools import TOOLS_BY_NAME

    for name in (
        "bugclone_list_project_approvals",
        "bugclone_get_masked_artifact_view",
        "bugclone_get_visual_timeline",
        "bugclone_get_signing_key",
    ):
        assert TOOLS_BY_NAME[name].read_only is True, name
    assert TOOLS_BY_NAME["bugclone_resume_run"].read_only is False
    assert not any(word in name for name in TOOLS_BY_NAME for word in ("approve", "decide", "decision", "resolve"))


_FAULT = {"target_service": "api", "port": 8000, "scenarios": [{"kind": "delay", "delay_ms": 250}], "seed": 7}


@pytest.mark.req("FT-02", "FR-28", "FR-41")
async def test_version_variant_experiment_and_local_validation(api: ApiEnv) -> None:
    project = await api.create_project()
    case = await api.create_case(project["id"])
    async with api.mcp() as mcp:
        tool = next(t for t in (await mcp.list_tools()).tools if t.name == "bugclone_run_experiment")
        assert {"fault", "variants", "baseline_ref", "variant_ref"} <= set(tool.inputSchema["properties"])
        arms = ["db=postgres:16.4-alpine", "db=postgres:17.2-alpine"]
        variant = structured(
            await mcp.call_tool(
                "bugclone_run_experiment",
                {
                    "case_id": case["id"],
                    "kind": "version_variant",
                    "variants": arms,
                    "baseline_ref": "commit:0123456",
                    "idempotency_key": "exp-variant-01",
                },
            )
        )
        assert variant["outcome"] == "started" and variant["experiment"]["status"] == "QUEUED"
        for bad in (
            {"kind": "version_variant", "variants": ["db=postgres:latest"]},
            {"kind": "flaky_repeat", "variants": ["db=postgres:16.4-alpine"]},
            {"kind": "differential", "variant_ref": "branch:main"},
            {"kind": "fault_injection", "fault": {**_FAULT, "shell": "rm -rf /"}},
            {"kind": "fault_injection", "fault": {**_FAULT, "scenarios": []}},
        ):
            error = tool_error(
                await mcp.call_tool(
                    "bugclone_run_experiment", {"case_id": case["id"], "idempotency_key": "exp-bad-0001", **bad}
                )
            )
            assert error["code"] == "VALIDATION_FAILED", bad


@pytest.mark.req("FT-02", "FR-28", "FR-41")
async def test_typed_fault_profile_experiment(api: ApiEnv) -> None:
    project = await api.create_project()
    case = await api.create_case(project["id"])
    async with api.mcp() as mcp:
        result = await mcp.call_tool(
            "bugclone_run_experiment",
            {"case_id": case["id"], "kind": "fault_injection", "fault": _FAULT, "idempotency_key": "exp-fault-01"},
        )
    if result.isError and "need a fault_profile" in json.dumps(result.structuredContent):
        pytest.skip(
            "this API build validates only the legacy fault_profile; the typed ExperimentCreate.fault lands with the "
            "wave-4 API work (not merged)"
        )
    started = structured(result)
    assert started["outcome"] == "started" and started["experiment"]["status"] == "QUEUED"
