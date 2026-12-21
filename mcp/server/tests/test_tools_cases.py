# SPDX-License-Identifier: Apache-2.0
"""Project, source, case, evidence, analysis, plan and approval tools against the real API (FR-41, §10.4)."""

from __future__ import annotations

from typing import Any

import pytest

from bugclone_domain.enums import ConfidenceClass, FactKind
from bugclone_domain.models.evidence import AnalysisResult, Hypothesis, MissingInput, Observation

from .conftest import PLAN, ApiEnv, structured, tool_error


@pytest.mark.req("FR-41", "G-06")
async def test_project_and_case_tools_round_trip(api: ApiEnv) -> None:
    project = await api.create_project("Shop")
    async with api.mcp() as mcp:
        projects = structured(await mcp.call_tool("bugclone_list_projects", {}))
        assert [p["id"] for p in projects["items"]] == [project["id"]]
        got = structured(await mcp.call_tool("bugclone_get_project", {"project_id": project["id"]}))
        assert got["project"]["slug"] == project["slug"]
        assert got["project"]["allowed_profiles"]

        created = structured(
            await mcp.call_tool(
                "bugclone_create_case",
                {
                    "project_id": project["id"],
                    "title": "Order total ignores discount",
                    "expected": "total equals 90.00",
                    "observed": "total equals 100.00",
                    "idempotency_key": "case-key-0001",
                },
            )
        )
        case_id = created["case_id"]
        assert created["state"] == "DRAFT"
        assert created["summary_resource"] == f"bugclone://cases/{case_id}/summary"
        again = structured(
            await mcp.call_tool(
                "bugclone_create_case",
                {
                    "project_id": project["id"],
                    "title": "Order total ignores discount",
                    "expected": "total equals 90.00",
                    "observed": "total equals 100.00",
                    "idempotency_key": "case-key-0001",
                },
            )
        )
        assert again["case_id"] == case_id

        cases = structured(await mcp.call_tool("bugclone_list_cases", {"project_id": project["id"], "limit": 5}))
        assert [c["id"] for c in cases["items"]] == [case_id]
        assert "items[].title" in cases["untrusted_fields"]
        case = structured(await mcp.call_tool("bugclone_get_case", {"case_id": case_id}))
        assert case["case"]["expected"] == "total equals 90.00"
        assert case["case"]["observed"] == "total equals 100.00"

        sources = structured(await mcp.call_tool("bugclone_list_sources", {"project_id": project["id"]}))
        assert sources["items"] == []


@pytest.mark.req("FR-41", "T-23")
async def test_attach_artifact_and_list_artifacts_expose_metadata_and_policy_only(api: ApiEnv) -> None:
    project = await api.create_project()
    case = await api.create_case(project["id"])
    upload = await api.upload(project["id"], b"ERROR total mismatch\n", name="app.log", media="text/plain")
    async with api.mcp() as mcp:
        attached = structured(
            await mcp.call_tool(
                "bugclone_attach_artifact", {"case_id": case["id"], "artifact_id": upload["id"], "role": "log"}
            )
        )
        assert attached["artifact"]["id"] == upload["id"]
        assert attached["artifact"]["policy"]["restricted"] is True
        assert attached["artifact"]["preview_resource"] is None
        listed = structured(await mcp.call_tool("bugclone_list_artifacts", {"case_id": case["id"]}))
        assert [a["id"] for a in listed["items"]] == [upload["id"]]
        item = listed["items"][0]
        assert {"bytes", "media_type", "sha256", "classification", "policy"} <= set(item)
        assert "storage_key" not in str(listed) and "quarantine" not in str(listed)
        filtered = structured(await mcp.call_tool("bugclone_list_artifacts", {"case_id": case["id"], "kind": "har"}))
        assert filtered["items"] == []
        both = tool_error(await mcp.call_tool("bugclone_list_artifacts", {"case_id": case["id"], "run_id": "r-1"}))
        assert both["code"] == "VALIDATION_FAILED"


@pytest.mark.req("FR-41")
async def test_attach_artifact_never_accepts_a_host_path(api: ApiEnv) -> None:
    project = await api.create_project()
    case = await api.create_case(project["id"])
    async with api.mcp() as mcp:
        for bogus in ("C:/Windows/win.ini", "/etc/passwd", "../../secret", "file:///etc/passwd"):
            error = tool_error(
                await mcp.call_tool(
                    "bugclone_attach_artifact", {"case_id": case["id"], "artifact_id": bogus, "role": "log"}
                )
            )
            assert error["code"] == "VALIDATION_FAILED"
            assert bogus not in str(error)
        extra = tool_error(
            await mcp.call_tool(
                "bugclone_attach_artifact",
                {"case_id": case["id"], "artifact_id": "a1", "role": "log", "path": "/etc/passwd"},
            )
        )
        assert extra["code"] == "VALIDATION_FAILED"


def _analysis(case_id: str) -> AnalysisResult:
    return AnalysisResult(
        case_id=case_id,
        observations=[
            Observation(
                id="o1",
                case_id=case_id,
                fact_kind=FactKind.REPORTED,
                text_sanitized="Total shows 100.00",
                confidence_class=ConfidenceClass.LIKELY,
            )
        ],
        hypotheses=[Hypothesis(id="h1", case_id=case_id, statement="discount is not applied")],
        missing_inputs=[MissingInput(field="steps", question="Which coupon was used?")],
    )


@pytest.mark.req("FR-41", "G-06")
async def test_analyze_case_hypotheses_and_analysis(api: ApiEnv) -> None:
    project = await api.create_project()
    case = await api.create_case(project["id"])
    async with api.mcp() as mcp:
        queued = structured(await mcp.call_tool("bugclone_analyze_case", {"case_id": case["id"]}))
        assert queued["case_id"] == case["id"]
        assert queued["oracle_spec_resource"] == f"bugclone://cases/{case['id']}/oracle-spec"
        await api.record_analysis(case["id"], _analysis(case["id"]))
        analysis = structured(await mcp.call_tool("bugclone_get_analysis", {"case_id": case["id"]}))
        assert [o["text"] for o in analysis["observations"]] == ["Total shows 100.00"]
        assert analysis["missing_inputs"][0]["question"] == "Which coupon was used?"
        assert "observations[].text" in analysis["untrusted_fields"]
        hypotheses = structured(await mcp.call_tool("bugclone_list_hypotheses", {"case_id": case["id"]}))
        assert [h["statement"] for h in hypotheses["items"]] == ["discount is not applied"]
        assert hypotheses["items"][0]["state"]


@pytest.mark.req("FR-41", "T-21")
async def test_submit_plan_returns_approval_handle_and_approvals_are_read_only(api: ApiEnv) -> None:
    project = await api.create_project()
    case = await api.create_case(project["id"])
    plan: dict[str, Any] = {**PLAN, "case_id": case["id"]}
    async with api.mcp() as mcp:
        submitted = structured(await mcp.call_tool("bugclone_submit_plan", {"case_id": case["id"], "plan": plan}))
        assert submitted["outcome"] == "approval_required"
        approval = submitted["approval"]
        assert approval["approval_type"] == "LAUNCH_PLAN"
        assert approval["status"] == "PENDING"
        assert approval["scope_hash"]
        assert "MCP clients cannot approve" in approval["how_to_decide"]

        listed = structured(await mcp.call_tool("bugclone_list_approvals", {"case_id": case["id"]}))
        assert [a["approval_id"] for a in listed["items"]] == [approval["approval_id"]]
        assert listed["items"][0]["materials"] == ["plan-1"]
        none = structured(await mcp.call_tool("bugclone_list_approvals", {"case_id": case["id"], "status": "APPROVED"}))
        assert none["items"] == []
        one = structured(await mcp.call_tool("bugclone_get_approval", {"approval_id": approval["approval_id"]}))
        assert one["approval"]["status"] == "PENDING"

        tools = {t.name for t in (await mcp.list_tools()).tools}
        assert not any("decide" in name or "approve" in name for name in tools)
        unknown = await mcp.call_tool("bugclone_decide_approval", {"approval_id": approval["approval_id"]})
        assert tool_error(unknown)["code"] == "NOT_FOUND"
    still = (await api.client.get(f"/api/v1/approvals/{approval['approval_id']}", headers=api.owner.headers)).json()
    assert still["status"] == "PENDING"


@pytest.mark.req("FR-41", "FR-45")
async def test_list_capabilities_reports_api_components_and_mcp_info(api: ApiEnv) -> None:
    async with api.mcp() as mcp:
        caps = structured(await mcp.call_tool("bugclone_list_capabilities", {}))
    components = {c["component"]: c for c in caps["components"]}
    assert components["metadata-db"]["level"] == "supported"
    assert caps["mcp"]["approval_decisions"] == "never"
    assert caps["mcp"]["apps_extension"] == "io.modelcontextprotocol/ui"
    assert caps["tool_version"] == caps["mcp"]["server_version"]
