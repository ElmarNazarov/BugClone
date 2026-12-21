# SPDX-License-Identifier: Apache-2.0
"""Discovery tools (§21.8) against the REAL discovery routes of ``bugclone_api``.

* An API build without the discovery module is the real app built without its ``discovery`` and ``invariants``
  routers: the tools answer a typed ``unsupported`` error instead of a misleading ``NOT_FOUND``.
* The supported path is the full agent flow on the real routes: a service principal starts a campaign, which
  waits for a human START_DISCOVERY approval (decided over REST, never through MCP); the in-process discovery
  worker explores the synthetic warehouse replica; the agent reads status, coverage and findings, cannot triage
  (human-only), and hands a finding off for reproduction, which waits for a human LAUNCH_PLAN approval.
"""

from __future__ import annotations

import hashlib
import io
import tarfile
from collections.abc import AsyncIterator
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import pytest
from mcp.shared.exceptions import McpError
from sqlalchemy import func, select

from bugclone_api import app as api_app
from bugclone_api.db.models import Approval, Artifact, Source
from bugclone_domain.enums import (
    ArtifactRole,
    ArtifactStatus,
    DataClassification,
    PrincipalKind,
    Role,
    SourceKind,
)
from bugclone_domain.errors import BackendUnavailableError
from bugclone_domain.ids import new_id

from .conftest import ApiEnv, build_env, error_body, resource_json, structured, tool_error

REPO = Path(__file__).resolve().parents[3]
WAREHOUSE = REPO / "examples" / "warehouse-crm"
#: Router modules of the discovery module (campaigns, findings, schedules; invariant rules).
DISCOVERY_ROUTERS = frozenset({"discovery", "invariants"})


@pytest.fixture
async def api_without_discovery(
    tmp_path: Path, template_db: Path, monkeypatch: pytest.MonkeyPatch
) -> AsyncIterator[ApiEnv]:
    """The real app as an API build that does not ship the discovery module (its routers are not mounted)."""
    every = api_app.discover_routers()
    assert DISCOVERY_ROUTERS <= {name for name, _ in every}
    monkeypatch.setattr(
        api_app, "discover_routers", lambda: [(name, r) for name, r in every if name not in DISCOVERY_ROUTERS]
    )
    async for env in build_env(tmp_path, template_db):
        yield env


def _spec(project_id: str, source_id: str = "src-1") -> dict[str, Any]:
    return {
        "project_id": project_id,
        "source_ref": source_id,
        "profile": "compose-pg-chromium",
        "actor_profiles": ["buyer", "warehouse_operator"],
        "allowed_capabilities": ["rest_contract", "store_observation"],
        "strategies": ["model_based", "multi_actor", "async_fault", "boundary_values"],
        "budget": {"max_episodes": 8, "max_actions": 400, "max_wall_seconds": 600},
        "seed": 7,
    }


async def _register_source(api: ApiEnv, project_id: str) -> str:
    """A source revision with a stored snapshot of the synthetic warehouse example (what discovery explores)."""
    buffer = io.BytesIO()
    skip = {"__pycache__", "node_modules", ".venv", ".pytest_cache"}
    with tarfile.open(fileobj=buffer, mode="w") as tar:
        for path in sorted(WAREHOUSE.rglob("*")):
            rel = path.relative_to(WAREHOUSE)
            if path.is_file() and not any(part in skip for part in rel.parts):
                tar.add(path, arcname=rel.as_posix(), recursive=False)
    data = buffer.getvalue()
    store = api.ports.store
    assert store is not None
    ref = await store.put_bytes(project_id, data, "application/x-tar", DataClassification.PROJECT_RESTRICTED)
    sha = hashlib.sha256(data).hexdigest()
    async with api.tx() as session:
        session.add(
            Artifact(
                id=ref.artifact_id,
                project_id=project_id,
                sha256=sha,
                media_type="application/x-tar",
                bytes=len(data),
                storage_key=ref.storage_key,
                store_artifact_id=ref.artifact_id,
                classification=DataClassification.PROJECT_RESTRICTED,
                status=ArtifactStatus.PUBLISHED,
                role=ArtifactRole.SOURCE_SNAPSHOT,
                uploader_id=api.owner.id,
                original_name="warehouse-crm.tar",
            )
        )
        await session.flush()
        source = Source(
            id=new_id(),
            project_id=project_id,
            kind=SourceKind.GIT_REVISION,
            repo_uri_redacted="https://git.example.test/warehouse-crm.git",
            commit_sha="d" * 40,
            snapshot_artifact_id=ref.artifact_id,
            snapshot_sha256=sha,
            created_by=api.owner.id,
        )
        session.add(source)
        await session.flush()
        return str(source.id)


@dataclass
class _WorkerCtx:
    """The slice of the worker context the discovery worker uses (no Docker: the in-process sandbox runs it)."""

    settings: Any
    database: Any
    home: Path
    artifacts: Any
    executor_id: str = "bctest-mcp-discovery"
    journal: dict[str, Any] = field(default_factory=dict)

    def runner_factory(self) -> Any:
        raise BackendUnavailableError("Docker engine is not reachable", details={"remediation": "start Docker"})

    async def activity(self, run_id: str | None, logical_key: str, fn: Any, *, scope: str | None = None) -> Any:
        if logical_key not in self.journal:
            self.journal[logical_key] = await fn()
        return self.journal[logical_key]


async def _explore(api: ApiEnv, campaign_id: str, home: Path) -> None:
    from bugclone_discovery.replicas import WarehouseReplica
    from bugclone_discovery.testing import InProcessSandbox
    from bugclone_discovery.worker import DiscoveryWorker

    ctx = _WorkerCtx(settings=api.settings, database=api.state.db, home=home, artifacts=api.ports.store)
    worker = DiscoveryWorker(ctx, sandbox_factory=lambda app, info: InProcessSandbox(WarehouseReplica(app)))
    await worker.start({"campaign_id": campaign_id})


async def _decided_approvals(api: ApiEnv) -> int:
    async with api.session() as session:
        return int(
            (
                await session.execute(
                    select(func.count()).select_from(Approval).where(Approval.decided_at.is_not(None))
                )
            ).scalar_one()
        )


# ------------------------------------------------------------------------------------------ unsupported
@pytest.mark.req("BD-20", "DT-16", "FR-41")
async def test_discovery_tools_report_unsupported_when_the_api_lacks_the_module(api_without_discovery: ApiEnv) -> None:
    api = api_without_discovery
    served = await api.client.get("/api/v1/discovery/campaigns/c-1", headers=api.owner.headers)
    assert served.status_code == 404
    project = await api.create_project()
    async with api.mcp() as mcp:
        error = tool_error(
            await mcp.call_tool(
                "bugclone_start_discovery",
                {"project_id": project["id"], "spec": _spec(project["id"]), "idempotency_key": "disc-key-0001"},
            )
        )
        assert error["code"] == "BACKEND_UNAVAILABLE"
        assert error["details"] == {"feature": "discovery", "status": "unsupported"}
        assert error["retryable"] is False
        assert "discovery module" in error["remediation"]
        for tool, args in (
            ("bugclone_get_discovery_status", {"campaign_id": "c-1"}),
            ("bugclone_list_discovery_campaigns", {"project_id": project["id"]}),
            ("bugclone_list_discovery_findings", {"campaign_id": "c-1"}),
            ("bugclone_reproduce_discovery_finding", {"finding_id": "f-1", "idempotency_key": "repro-key-0000"}),
        ):
            assert tool_error(await mcp.call_tool(tool, args))["details"]["status"] == "unsupported", tool
        with pytest.raises(McpError) as exc_info:
            await mcp.read_resource("bugclone://discovery/campaigns/c-1/summary")  # type: ignore[arg-type]
        assert error_body(exc_info.value)["details"] == {"feature": "discovery", "status": "unsupported"}
        # the rest of the API keeps working and a real missing resource stays NOT_FOUND
        assert structured(await mcp.call_tool("bugclone_list_projects", {}))["items"]
        missing = tool_error(await mcp.call_tool("bugclone_get_case", {"case_id": "nope"}))
        assert missing["code"] == "NOT_FOUND"


# ------------------------------------------------------------------------------------------ real flow
@pytest.mark.req("BD-01", "BD-15", "BD-17", "BD-20", "BD-24", "DT-16", "FR-41", "T-21")
async def test_discovery_flow_against_the_real_api(api: ApiEnv, tmp_path: Path) -> None:
    pytest.importorskip("bugclone_discovery", reason="the discovery worker package is not installed")
    project = await api.create_project("Warehouse")
    source_id = await _register_source(api, project["id"])
    bot = await api.user("triage-bot", kind=PrincipalKind.SERVICE)
    await api.add_member(project["id"], bot.id, Role.DEVELOPER)
    spec = _spec(project["id"], source_id)
    decided_before = await _decided_approvals(api)

    async with api.mcp(bot) as agent, api.mcp() as human:
        mismatch = tool_error(
            await agent.call_tool(
                "bugclone_start_discovery",
                {"project_id": project["id"], "spec": _spec("other", source_id), "idempotency_key": "disc-key-0002"},
            )
        )
        assert mismatch["code"] == "VALIDATION_FAILED"

        # 1. a service principal starts the campaign: it waits for a human START_DISCOVERY approval
        args = {"project_id": project["id"], "spec": spec, "idempotency_key": "disc-key-0003"}
        started = structured(await agent.call_tool("bugclone_start_discovery", args))
        assert started["outcome"] == "approval_required"
        assert started["approval"]["approval_type"] == "START_DISCOVERY"
        assert started["approval"]["status"] == "PENDING"
        assert "MCP clients cannot approve" in started["approval"]["how_to_decide"]
        campaign_id = started["campaign"]["campaign_id"]
        assert started["campaign"]["status"] == "WAITING_APPROVAL"
        replay = structured(await agent.call_tool("bugclone_start_discovery", args))
        assert replay["campaign"]["campaign_id"] == campaign_id

        waiting = structured(await agent.call_tool("bugclone_get_discovery_status", {"campaign_id": campaign_id}))
        assert waiting["campaign"]["status"] == "WAITING_APPROVAL"
        assert waiting["approval"]["approval_id"] == started["approval"]["approval_id"]
        listed = structured(
            await agent.call_tool(
                "bugclone_list_discovery_campaigns", {"project_id": project["id"], "status": "WAITING_APPROVAL"}
            )
        )
        assert [c["campaign_id"] for c in listed["items"]] == [campaign_id]

        # 2. the human owner decides over REST (the bot cannot, through MCP or REST)
        approval_id = started["approval"]["approval_id"]
        approval = (await api.client.get(f"/api/v1/approvals/{approval_id}", headers=api.owner.headers)).json()
        decision = {"decision": "approve", "reviewed_scope_hash": approval["scope_hash"]}
        refused = await api.client.post(f"/api/v1/approvals/{approval_id}/decide", json=decision, headers=bot.headers)
        assert refused.status_code == 403
        decided = await api.client.post(
            f"/api/v1/approvals/{approval_id}/decide", json=decision, headers=api.owner.headers
        )
        assert decided.status_code == 200, decided.text
        queued = structured(await agent.call_tool("bugclone_get_discovery_status", {"campaign_id": campaign_id}))
        assert queued["campaign"]["status"] == "QUEUED"
        assert queued["outcome"] == "status"

        # 3. the discovery worker explores the synthetic replica
        await _explore(api, campaign_id, tmp_path / "worker")
        done = structured(await agent.call_tool("bugclone_get_discovery_status", {"campaign_id": campaign_id}))
        assert done["campaign"]["status"] == "COMPLETED" and done["campaign"]["terminal"] is True
        assert done["campaign"]["findings_count"] > 0
        coverage = structured(await agent.call_tool("bugclone_get_discovery_coverage", {"campaign_id": campaign_id}))
        assert coverage["campaign_id"] == campaign_id and coverage["metrics"]
        summary = resource_json(
            await agent.read_resource(f"bugclone://discovery/campaigns/{campaign_id}/summary")  # type: ignore[arg-type]
        )
        assert summary["data"]["campaign"]["campaign_id"] == campaign_id
        assert summary["data"]["coverage"]["campaign_id"] == campaign_id

        candidates = structured(
            await agent.call_tool(
                "bugclone_list_discovery_findings", {"campaign_id": campaign_id, "status": "CANDIDATE", "limit": 100}
            )
        )
        assert candidates["items"] and {f["status"] for f in candidates["items"]} == {"CANDIDATE"}
        assert "items[].actual" in candidates["untrusted_fields"]
        review = structured(
            await agent.call_tool(
                "bugclone_list_discovery_findings",
                {"campaign_id": campaign_id, "status": "NEEDS_ORACLE_REVIEW", "limit": 100},
            )
        )
        assert review["items"]
        target = review["items"][0]["finding_id"]
        one = structured(await agent.call_tool("bugclone_get_discovery_finding", {"finding_id": target}))
        assert one["finding"]["finding_id"] == target and one["finding"]["actions"]
        assert "finding.actual" in one["untrusted_fields"]

        # 4. triage is a human decision
        denied = tool_error(
            await agent.call_tool("bugclone_review_discovery_finding", {"finding_id": target, "decision": "dismiss"})
        )
        assert denied["code"] == "FORBIDDEN"
        confirmed = structured(
            await human.call_tool(
                "bugclone_review_discovery_finding", {"finding_id": target, "decision": "confirm_rule"}
            )
        )
        assert confirmed["finding"]["status"] == "CANDIDATE"

        # 5. hand-off for reproduction: a case and a reviewed plan that waits for a human LAUNCH_PLAN approval
        handoff_args = {"finding_id": target, "idempotency_key": "repro-key-0001"}
        handed = structured(await agent.call_tool("bugclone_reproduce_discovery_finding", handoff_args))
        assert handed["outcome"] == "approval_required"
        assert handed["plan_id"] == f"discovery-{target}"[:64]
        assert handed["case_id"] and handed["finding"]["case_id"] == handed["case_id"]
        assert handed["approval"]["approval_type"] == "LAUNCH_PLAN" and handed["approval"]["status"] == "PENDING"
        again = structured(await agent.call_tool("bugclone_reproduce_discovery_finding", handoff_args))
        assert (again["case_id"], again["approval"]["approval_id"]) == (
            handed["case_id"],
            handed["approval"]["approval_id"],
        )
        run = structured(
            await agent.call_tool(
                "bugclone_start_run",
                {"case_id": handed["case_id"], "approved_spec_id": handed["plan_id"], "idempotency_key": "run-key-9"},
            )
        )
        assert run["outcome"] == "approval_required" and run.get("run") is None
        assert run["approval"]["approval_id"] == handed["approval"]["approval_id"]
        inbox = structured(
            await agent.call_tool("bugclone_list_approvals", {"case_id": handed["case_id"], "status": "PENDING"})
        )
        assert [a["approval_type"] for a in inbox["items"]] == ["LAUNCH_PLAN"]

        missing = tool_error(await agent.call_tool("bugclone_get_discovery_status", {"campaign_id": "c-missing"}))
        assert missing["code"] == "NOT_FOUND"
        finished = tool_error(await agent.call_tool("bugclone_cancel_discovery", {"campaign_id": campaign_id}))
        assert finished["code"] in {"CONFLICT", "INVALID_STATE_TRANSITION"}, finished

    # the only decision in the whole flow is the owner's REST decision
    assert await _decided_approvals(api) == decided_before + 1
