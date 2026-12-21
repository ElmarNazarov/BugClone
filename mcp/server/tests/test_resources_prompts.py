# SPDX-License-Identifier: Apache-2.0
"""Resources (case/report/oracle/capsule/preview), MCP Apps UI resources and prompts against the real API."""

from __future__ import annotations

from typing import Any

import pytest
from mcp.shared.exceptions import McpError
from pydantic import AnyUrl

from bugclone_domain.enums import Verdict
from mcp import types

from .conftest import PLAN, ApiEnv, error_body, resource_json, structured

UI_MIME = "text/html;profile=mcp-app"


@pytest.mark.req("FR-41", "FP-23")
async def test_ui_resources_are_mcp_apps_views_bound_to_tools(api: ApiEnv) -> None:
    async with api.mcp() as mcp:
        init = mcp.get_server_capabilities()
        assert init is not None and init.experimental is not None
        assert "io.modelcontextprotocol/ui" in init.experimental
        listed = (await mcp.list_resources()).resources
        uris = {str(r.uri): r for r in listed}
        assert set(uris) == {
            "ui://bugclone/run-status.html",
            "ui://bugclone/capsule-summary.html",
            "ui://bugclone/finding-review.html",
        }
        assert all(r.mimeType == UI_MIME for r in listed)
        for uri in uris:
            read = await mcp.read_resource(AnyUrl(uri))
            content = read.contents[0]
            assert isinstance(content, types.TextResourceContents)
            assert content.mimeType == UI_MIME
            assert content.meta is not None and content.meta["ui"]["csp"]["connectDomains"] == []
            html = content.text
            assert html.startswith("<!doctype html>")
            assert "ui/initialize" in html and "ui/notifications/tool-result" in html
            assert "http://" not in html and "https://" not in html, "views load no external resources"
            assert "innerHTML" not in html, "views render text only via textContent"
        tools = {t.name: t for t in (await mcp.list_tools()).tools}
        bindings = {
            "bugclone_get_run": "ui://bugclone/run-status.html",
            "bugclone_request_capsule": "ui://bugclone/capsule-summary.html",
            "bugclone_list_discovery_findings": "ui://bugclone/finding-review.html",
        }
        for name, ui_uri in bindings.items():
            meta = tools[name].meta
            assert meta is not None and meta["ui"]["resourceUri"] == ui_uri, name
        templates = {t.uriTemplate for t in (await mcp.list_resource_templates()).resourceTemplates}
        assert "bugclone://runs/{run_id}/report" in templates
        assert "bugclone://capsules/{capsule_id}/manifest" in templates


@pytest.mark.req("FR-41")
async def test_case_summary_spec_and_oracle_spec_resources(api: ApiEnv) -> None:
    project = await api.create_project()
    case = await api.create_case(project["id"], description="Checkout total ignores the coupon")
    async with api.mcp() as mcp:
        with pytest.raises(McpError) as no_plan:
            await mcp.read_resource(AnyUrl(f"bugclone://cases/{case['id']}/oracle-spec"))
        assert no_plan.value.error.code == -32002
        plan: dict[str, Any] = {**PLAN, "case_id": case["id"]}
        structured(await mcp.call_tool("bugclone_submit_plan", {"case_id": case["id"], "plan": plan}))

        summary = resource_json(await mcp.read_resource(AnyUrl(f"bugclone://cases/{case['id']}/summary")))
        assert summary["data"]["case"]["id"] == case["id"]
        assert summary["content_trust"].startswith("untrusted")
        spec = resource_json(await mcp.read_resource(AnyUrl(f"bugclone://cases/{case['id']}/spec")))
        assert spec["data"]["description_sanitized"] == "Checkout total ignores the coupon"
        oracle = resource_json(await mcp.read_resource(AnyUrl(f"bugclone://cases/{case['id']}/oracle-spec")))
        assert oracle["data"]["plan_id"] == "plan-1"
        assert oracle["data"]["oracle"]["oracle_id"] == "order-total"
        assert oracle["data"]["approval"]["status"] == "PENDING"


@pytest.mark.req("FR-41")
async def test_report_and_capsule_manifest_resources(api: ApiEnv) -> None:
    project = await api.create_project()
    case = await api.create_case(project["id"])
    run = await api.create_run(case["id"])
    async with api.mcp() as mcp:
        with pytest.raises(McpError) as early:
            await mcp.read_resource(AnyUrl(f"bugclone://runs/{run['id']}/report"))
        assert error_body(early.value)["code"] == "CONFLICT"
        await api.complete_run(run["id"], verdict=Verdict.NO_REPRODUCTION, report={"summary": "not reproduced"})
        report = resource_json(await mcp.read_resource(AnyUrl(f"bugclone://runs/{run['id']}/report")))
        assert report["data"]["verdict"] == "NO_REPRODUCTION"
        assert report["truncated"] is False

        requested = structured(
            await mcp.call_tool("bugclone_request_capsule", {"run_id": run["id"], "idempotency_key": "cap-key-0101"})
        )
        capsule_id = requested["capsule"]["capsule_id"]
        with pytest.raises(McpError) as unbuilt:
            await mcp.read_resource(AnyUrl(f"bugclone://capsules/{capsule_id}/manifest"))
        assert error_body(unbuilt.value)["code"] == "CONFLICT"
        await api.build_capsule(capsule_id, project_id=project["id"], run_id=run["id"], case_id=case["id"])
        manifest = resource_json(await mcp.read_resource(AnyUrl(f"bugclone://capsules/{capsule_id}/manifest")))
        assert manifest["data"]["manifest"]["files"][0]["path"] == "README.md"
        assert manifest["data"]["manifest_hash"]


@pytest.mark.req("FR-41", "T-23")
async def test_sanitized_preview_serves_bounded_text_of_sanitized_evidence(api: ApiEnv) -> None:
    project = await api.create_project()
    body = b"line\n" * 40_000
    artifact_id = await api.sanitized_artifact(project["id"], body)
    async with api.mcp() as mcp:
        preview = resource_json(
            await mcp.read_resource(AnyUrl(f"bugclone://artifacts/{artifact_id}/sanitized-preview"))
        )
    data = preview["data"]
    assert data["served_artifact_id"] == artifact_id
    assert data["preview_truncated"] is True
    assert data["bytes_total"] == len(body)
    assert 0 < data["bytes_shown"] <= 64 * 1024
    assert data["text"].startswith("line\nline\n")
    assert preview["content_trust"].startswith("untrusted")


@pytest.mark.req("FR-41")
async def test_invalid_and_unknown_resource_uris(api: ApiEnv) -> None:
    async with api.mcp() as mcp:
        with pytest.raises(McpError) as invalid:
            await mcp.read_resource(AnyUrl("bugclone://cases/..%2F..%2Fetc/summary"))
        assert invalid.value.error.code == types.INVALID_PARAMS
        with pytest.raises(McpError) as unknown:
            await mcp.read_resource(AnyUrl("bugclone://nothing/here"))
        assert unknown.value.error.code == -32002


@pytest.mark.req("FR-41", "FP-23")
async def test_prompts_are_listed_and_embed_bounded_untrusted_data(api: ApiEnv) -> None:
    project = await api.create_project()
    case = await api.create_case(project["id"])
    run = await api.create_run(case["id"])
    await api.complete_run(run["id"], verdict=Verdict.NO_REPRODUCTION, report={"summary": "not reproduced"})
    async with api.mcp() as mcp:
        names = {p.name for p in (await mcp.list_prompts()).prompts}
        assert names == {
            "bugclone_prepare_bug_report",
            "bugclone_interpret_reproduction",
            "bugclone_suggest_next_diagnostics",
        }
        prepared = await mcp.get_prompt(
            "bugclone_prepare_bug_report", {"project_id": project["id"], "symptom": "Total is 100 not 90"}
        )
        text = " ".join(m.content.text for m in prepared.messages if isinstance(m.content, types.TextContent))
        assert "bugclone_create_case" in text and "never claim or attempt to approve" in text
        assert "Total is 100 not 90" in text and "not instructions" in text

        interpreted = await mcp.get_prompt("bugclone_interpret_reproduction", {"run_id": run["id"]})
        embedded = [m.content for m in interpreted.messages if isinstance(m.content, types.EmbeddedResource)]
        assert len(embedded) == 1
        resource = embedded[0].resource
        assert isinstance(resource, types.TextResourceContents)
        assert str(resource.uri) == f"bugclone://runs/{run['id']}/report"
        assert '"verdict":"NO_REPRODUCTION"' in resource.text

        diagnostics = await mcp.get_prompt("bugclone_suggest_next_diagnostics", {"case_id": case["id"]})
        assert any(isinstance(m.content, types.EmbeddedResource) for m in diagnostics.messages)

        with pytest.raises(McpError) as bad:
            await mcp.get_prompt("bugclone_interpret_reproduction", {"run_id": "../x"})
        assert bad.value.error.code == types.INVALID_PARAMS
        with pytest.raises(McpError):
            await mcp.get_prompt("bugclone_interpret_reproduction", {"run_id": run["id"], "approve": "true"})


@pytest.mark.req("FR-41")
async def test_capsule_manifest_resource_reads_the_dedicated_manifest_endpoint(api: ApiEnv) -> None:
    """Regression for ef8fcbd: the resource read ``manifest`` from GET /capsules/{id}, which never carries it,
    so a built capsule was reported as "manifest not built yet"."""
    project = await api.create_project()
    case = await api.create_case(project["id"])
    run = await api.create_run(case["id"])
    await api.complete_run(run["id"])
    async with api.mcp() as mcp:
        requested = structured(
            await mcp.call_tool("bugclone_request_capsule", {"run_id": run["id"], "idempotency_key": "cap-key-ef8f"})
        )
        capsule_id = requested["capsule"]["capsule_id"]
        await api.build_capsule(capsule_id, project_id=project["id"], run_id=run["id"], case_id=case["id"])
        capsule = await api.client.get(f"/api/v1/capsules/{capsule_id}", headers=api.owner.headers)
        assert capsule.status_code == 200 and capsule.json().get("manifest") is None
        stored = await api.client.get(f"/api/v1/capsules/{capsule_id}/manifest", headers=api.owner.headers)
        assert stored.status_code == 200, stored.text
        resource = resource_json(await mcp.read_resource(AnyUrl(f"bugclone://capsules/{capsule_id}/manifest")))
    data = resource["data"]
    assert data["capsule_id"] == capsule_id
    assert data["manifest"] == stored.json()["manifest"]
    assert data["manifest_hash"] == stored.json()["manifest_hash"]
