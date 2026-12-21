# SPDX-License-Identifier: Apache-2.0
"""Discovery API (guide §7, §21): campaigns, control, coverage, findings, review, reproduction, invariants, schedules.

The worker half runs in-process: ``DiscoveryWorker`` drives the real services and database while the
sandbox is the in-process warehouse-crm replica (no Docker). Synthetic data only.
"""

from __future__ import annotations

import hashlib
import io
import tarfile
from dataclasses import dataclass, field
from datetime import timedelta
from pathlib import Path
from typing import Any

import pytest
from sqlalchemy import select

from bugclone_api.db.models import (
    Approval,
    Artifact,
    CoverageSnapshot,
    DiscoveryCampaign,
    DiscoveryFinding,
    OutboxMessage,
    Run,
    RunSpec,
    Source,
)
from bugclone_api.services import discovery as svc
from bugclone_discovery.replicas import WarehouseReplica
from bugclone_discovery.testing import InProcessSandbox
from bugclone_discovery.worker import DiscoveryWorker, handlers
from bugclone_domain.enums import (
    ApprovalType,
    ArtifactRole,
    ArtifactStatus,
    CampaignStatus,
    DataClassification,
    FindingStatus,
    OracleOutcome,
    PrincipalKind,
    Role,
    RunKind,
    RunStatus,
    Scope,
    SourceKind,
    Verdict,
)
from bugclone_domain.errors import BackendUnavailableError, ConflictError, ValidationFailedError
from bugclone_domain.ids import new_id
from bugclone_domain.models.oracle import VerificationSummary

REPO = Path(__file__).resolve().parents[3]
WAREHOUSE = REPO / "examples" / "warehouse-crm"
SKIP_DIRS = {"__pycache__", "node_modules", ".venv", ".pytest_cache"}


def _snapshot_tar(root: Path) -> bytes:
    buffer = io.BytesIO()
    with tarfile.open(fileobj=buffer, mode="w") as tar:
        for path in sorted(root.rglob("*")):
            rel = path.relative_to(root)
            if any(part in SKIP_DIRS for part in rel.parts) or not path.is_file():
                continue
            tar.add(path, arcname=rel.as_posix(), recursive=False)
    return buffer.getvalue()


async def _source(env: Any, project_id: str, *, snapshot: bool = True) -> str:
    """Register a source the way ``services.sources`` does (CAS snapshot artifact + Source row)."""
    async with env.tx() as session:
        artifact_id = None
        sha = None
        if snapshot:
            data = _snapshot_tar(WAREHOUSE)
            ref = await env.store.put_bytes(
                project_id, data, "application/x-tar", DataClassification.PROJECT_RESTRICTED
            )
            sha = hashlib.sha256(data).hexdigest()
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
                    uploader_id=env.owner.id,
                    original_name="warehouse-crm.tar",
                )
            )
            await session.flush()
            artifact_id = ref.artifact_id
        source = Source(
            id=new_id(),
            project_id=project_id,
            kind=SourceKind.GIT_REVISION,
            repo_uri_redacted="https://git.example.test/warehouse-crm.git",
            commit_sha="d" * 40,
            snapshot_artifact_id=artifact_id,
            snapshot_sha256=sha,
            created_by=env.owner.id,
        )
        session.add(source)
        await session.flush()
        return source.id


def _spec(project_id: str, source_id: str, **extra: Any) -> dict[str, Any]:
    spec: dict[str, Any] = {
        "project_id": project_id,
        "source_ref": source_id,
        "profile": "compose-pg-chromium",
        "actor_profiles": ["buyer", "warehouse_operator"],
        "allowed_capabilities": ["rest_contract", "store_observation"],
        "strategies": ["model_based", "multi_actor", "async_fault", "boundary_values"],
        "budget": {"max_episodes": 8, "max_actions": 400, "max_wall_seconds": 600},
        "seed": 7,
    }
    spec.update(extra)
    return spec


async def _campaign(env: Any, project_id: str, source_id: str, key: str = "c-1", user: Any = None, **extra: Any):
    return await env.client.post(
        f"/api/v1/projects/{project_id}/discovery/campaigns",
        json={"idempotency_key": key, "spec": _spec(project_id, source_id, **extra)},
        headers=(user or env.owner).headers,
    )


@dataclass
class FakeCtx:
    """The WorkerContext subset discovery uses (INTERFACES 1) with an at-most-once activity journal."""

    settings: Any
    database: Any
    home: Path
    artifacts: Any
    executor_id: str = "bctest-discovery-api"
    journal: dict[str, Any] = field(default_factory=dict)

    def runner_factory(self) -> Any:
        raise BackendUnavailableError(
            "Docker engine is not reachable", details={"remediation": "start Docker Desktop or the docker service"}
        )

    async def activity(self, run_id: str | None, logical_key: str, fn: Any, *, scope: str | None = None) -> Any:
        if logical_key not in self.journal:
            self.journal[logical_key] = await fn()
        return self.journal[logical_key]


def _ctx(env: Any, tmp_path: Path) -> FakeCtx:
    return FakeCtx(settings=env.settings, database=env.state.db, home=tmp_path / "worker-home", artifacts=env.store)


def _inprocess_worker(ctx: FakeCtx, **replica: Any) -> DiscoveryWorker:
    return DiscoveryWorker(ctx, sandbox_factory=lambda app, info: InProcessSandbox(WarehouseReplica(app, **replica)))


async def _approvals(env: Any, project_id: str, approval_type: ApprovalType) -> list[dict[str, Any]]:
    async with env.session() as session:
        rows = await session.execute(
            select(Approval.id).where(Approval.project_id == project_id, Approval.approval_type == approval_type)
        )
        ids = list(rows.scalars())
    out = []
    for approval_id in ids:
        response = await env.client.get(f"/api/v1/approvals/{approval_id}", headers=env.owner.headers)
        out.append(response.json())
    return out


async def _outbox(env: Any, event_type: str) -> list[dict[str, Any]]:
    async with env.session() as session:
        rows = await session.execute(
            select(OutboxMessage.payload).where(OutboxMessage.event_type == event_type).order_by(OutboxMessage.id)
        )
        return [dict(p) for p in rows.scalars()]


# ------------------------------------------------------------------------------------------ campaigns
@pytest.mark.req("BD-01", "BD-20", "DT-01")
async def test_campaign_create_is_idempotent_and_queues_the_worker(env, code) -> None:
    project = await env.create_project("Discovery")
    source_id = await _source(env, project["id"])
    created = await _campaign(env, project["id"], source_id)
    assert created.status_code == 201, created.text
    body = created.json()
    assert body["status"] == "QUEUED"
    assert body["spec"]["source_ref"] == source_id
    assert created.headers["Location"].endswith(body["id"])
    again = await _campaign(env, project["id"], source_id)
    assert again.status_code == 200
    assert again.json()["id"] == body["id"]
    conflict = await _campaign(env, project["id"], source_id, seed=8)
    assert conflict.status_code == 409
    assert code(conflict) == "IDEMPOTENCY_CONFLICT"
    events = await _outbox(env, svc.START_EVENT)
    assert events == [{"campaign_id": body["id"]}]
    listed = await env.client.get(f"/api/v1/projects/{project['id']}/discovery/campaigns", headers=env.owner.headers)
    assert [c["id"] for c in listed.json()["items"]] == [body["id"]]
    filtered = await env.client.get(
        f"/api/v1/projects/{project['id']}/discovery/campaigns?status=COMPLETED", headers=env.owner.headers
    )
    assert filtered.json()["items"] == []


@pytest.mark.req("BD-01", "BD-24", "DT-02")
async def test_campaign_requires_a_stored_source_snapshot_of_the_project(env, code) -> None:
    project = await env.create_project("Discovery")
    other = await env.create_project("Other")
    bare = await _source(env, project["id"], snapshot=False)
    foreign = await _source(env, other["id"])
    no_snapshot = await _campaign(env, project["id"], bare)
    assert no_snapshot.status_code == 422
    assert code(no_snapshot) == "VALIDATION_FAILED"
    cross = await _campaign(env, project["id"], foreign, key="c-2")
    assert cross.status_code == 404
    mismatch = await env.client.post(
        f"/api/v1/projects/{project['id']}/discovery/campaigns",
        json={"idempotency_key": "c-3", "spec": _spec(other["id"], foreign)},
        headers=env.owner.headers,
    )
    assert mismatch.status_code == 422


@pytest.mark.req("BD-19", "BD-24", "DT-16")
@pytest.mark.security
async def test_agent_started_campaign_waits_for_human_approval(env) -> None:
    project = await env.create_project("Discovery")
    source_id = await _source(env, project["id"])
    bot = await env.user("ci-bot", kind=PrincipalKind.SERVICE)
    await env.add_member(project["id"], bot.id, Role.DEVELOPER)
    created = await _campaign(env, project["id"], source_id, user=bot)
    assert created.status_code == 201, created.text
    body = created.json()
    assert body["status"] == "WAITING_APPROVAL"
    assert body["pending_approval_id"]
    assert await _outbox(env, svc.START_EVENT) == []
    approval = (
        await env.client.get(f"/api/v1/approvals/{body['pending_approval_id']}", headers=env.owner.headers)
    ).json()
    decided = await env.client.post(
        f"/api/v1/approvals/{approval['id']}/decide",
        json={"decision": "approve", "reviewed_scope_hash": approval["scope_hash"]},
        headers=env.owner.headers,
    )
    assert decided.status_code == 200, decided.text
    current = await env.client.get(f"/api/v1/discovery/campaigns/{body['id']}", headers=bot.headers)
    assert current.json()["status"] == "QUEUED"
    assert current.headers["ETag"].strip('"').isdigit()
    assert len(await _outbox(env, svc.START_EVENT)) == 1


@pytest.mark.req("BD-20", "DT-16")
@pytest.mark.security
async def test_discovery_objects_are_not_disclosed_and_scopes_are_enforced(env, code) -> None:
    project = await env.create_project("Discovery")
    source_id = await _source(env, project["id"])
    campaign = (await _campaign(env, project["id"], source_id)).json()
    outsider = await env.user("outsider")
    agent = await env.user("agent", kind=PrincipalKind.SERVICE)
    await env.add_member(project["id"], agent.id, Role.AGENT)
    reviewer = await env.user("reviewer")
    await env.add_member(project["id"], reviewer.id, Role.REVIEWER)
    for path in (
        f"/api/v1/discovery/campaigns/{campaign['id']}",
        f"/api/v1/discovery/campaigns/{campaign['id']}/coverage",
        f"/api/v1/discovery/campaigns/{campaign['id']}/findings",
        f"/api/v1/projects/{project['id']}/discovery/campaigns",
        f"/api/v1/projects/{project['id']}/invariants",
        f"/api/v1/projects/{project['id']}/discovery/schedules",
        f"/api/v1/discovery/findings/{new_id()}",
    ):
        hidden = await env.client.get(path, headers=outsider.headers)
        assert hidden.status_code == 404, path
        assert code(hidden) == "NOT_FOUND"
    assert (
        await env.client.get(f"/api/v1/discovery/campaigns/{campaign['id']}", headers=agent.headers)
    ).status_code == 200
    denied = await env.client.post(f"/api/v1/discovery/campaigns/{campaign['id']}/pause", headers=agent.headers)
    assert denied.status_code == 403
    assert code(denied) == "FORBIDDEN"
    denied_create = await _campaign(env, project["id"], source_id, key="c-9", user=reviewer)
    assert denied_create.status_code == 403
    no_scope = await env.user("narrow", scopes=frozenset({Scope.CASE_READ}))
    await env.add_member(project["id"], no_scope.id, Role.DEVELOPER)
    narrow = await env.client.get(f"/api/v1/discovery/campaigns/{campaign['id']}", headers=no_scope.headers)
    assert narrow.status_code == 403


@pytest.mark.req("BD-19", "DT-15")
async def test_pause_resume_cancel_follow_the_campaign_state_machine(env, code) -> None:
    project = await env.create_project("Discovery")
    source_id = await _source(env, project["id"])
    campaign = (await _campaign(env, project["id"], source_id)).json()
    base = f"/api/v1/discovery/campaigns/{campaign['id']}"
    paused = await env.client.post(f"{base}/pause", headers=env.owner.headers)
    assert paused.status_code == 202
    assert paused.json()["status"] == "PAUSED"
    assert (await env.client.post(f"{base}/pause", headers=env.owner.headers)).json()["status"] == "PAUSED"
    resumed = await env.client.post(f"{base}/resume", headers=env.owner.headers)
    assert resumed.json()["status"] == "QUEUED"
    cancelled = await env.client.post(f"{base}/cancel", headers=env.owner.headers)
    assert cancelled.json()["status"] == "CANCELLED"
    assert cancelled.json()["stop_reason"] == "cancelled by request"
    again = await env.client.post(f"{base}/resume", headers=env.owner.headers)
    assert again.status_code == 409
    controls = await _outbox(env, svc.CONTROL_EVENT)
    assert [e["action"] for e in controls] == ["pause", "resume", "cancel"]


def _verification(*, control: str, matched: int = 3) -> dict[str, Any]:
    verdict = Verdict.VERIFIED_REPRODUCTION if control == "PASS" and matched >= 3 else Verdict.CANDIDATE
    return VerificationSummary(
        matched_replays=matched,
        total_replays=3,
        negative_control=control,
        outcomes=[OracleOutcome.MATCHED_FAILURE] * 3,
        verdict=verdict,
    ).model_dump(mode="json")


# ------------------------------------------------------------------------------------------ worker + findings
@pytest.mark.req("BD-01", "BD-07", "BD-14", "BD-16", "BD-17", "DT-01", "DT-04", "DT-06", "DT-12")
async def test_worker_finds_both_planted_defects_and_hands_them_off(env, tmp_path) -> None:
    project = await env.create_project("Warehouse")
    source_id = await _source(env, project["id"])
    campaign = (await _campaign(env, project["id"], source_id)).json()
    ctx = _ctx(env, tmp_path)
    worker = _inprocess_worker(ctx)
    await worker.start({"campaign_id": campaign["id"]})

    done = (await env.client.get(f"/api/v1/discovery/campaigns/{campaign['id']}", headers=env.owner.headers)).json()
    assert done["status"] == "COMPLETED", done
    assert done["stop_reason"] == "completed"
    assert done["episodes_done"] >= 4
    assert done["actions_done"] > 0
    assert not (ctx.home / "work" / "discovery" / campaign["id"]).exists()

    findings = (
        await env.client.get(
            f"/api/v1/discovery/campaigns/{campaign['id']}/findings?limit=100", headers=env.owner.headers
        )
    ).json()["items"]
    candidates = {f["invariant_id"]: f for f in findings if f["status"] == "CANDIDATE"}
    assert {"allocation-lte-order-v1", "shipped-lte-order-v1"} <= set(candidates)
    assert len({f["fingerprint"] for f in findings}) == len(findings)
    shipped = candidates["shipped-lte-order-v1"]
    assert shipped["occurrence_count"] >= 1
    assert shipped["actions"] and shipped["case_id"]
    assert shipped["evidence_refs"]
    assert all(f["status"] != "VERIFIED_DEFECT" for f in findings)
    expected = [f for f in findings if f["status"] == "EXPECTED_BEHAVIOR"]
    assert any(f["invariant_id"] == "buyer-cannot-allocate-v1" for f in expected)

    coverage = (
        await env.client.get(f"/api/v1/discovery/campaigns/{campaign['id']}/coverage", headers=env.owner.headers)
    ).json()
    metrics = {m["metric_kind"]: m for m in coverage["metrics"]}
    assert metrics["endpoints"]["numerator"] == metrics["endpoints"]["denominator"] > 0
    assert coverage["campaign_id"] == campaign["id"]

    handoffs = await _outbox(env, svc.REPRODUCE_EVENT)
    by_finding = {e["finding_id"]: e for e in handoffs}
    assert shipped["id"] in by_finding
    payload = by_finding[shipped["id"]]
    await worker.reproduce(payload)
    await worker.reproduce(payload)
    async with env.session() as session:
        runs = list((await session.execute(select(Run).where(Run.case_id == payload["case_id"]))).scalars())
        assert len(runs) == 1
        run_id = runs[0].id
        assert runs[0].kind == RunKind.DISCOVERY_VERIFY
        assert runs[0].reference_signature
        run_spec = await session.get(RunSpec, runs[0].run_spec_id)
        assert run_spec is not None
        assert run_spec.params["finding_id"] == shipped["id"]
        assert run_spec.plan_id == run_spec.params["plan_id"]
    case = (await env.client.get(f"/api/v1/cases/{payload['case_id']}", headers=env.owner.headers)).json()
    assert case["title"].startswith("Discovery: shipped-lte-order-v1")

    finding_url = f"/api/v1/discovery/findings/{shipped['id']}"
    # a verdict without the run's strict evidence (still running, no negative control) is never adopted
    async with env.tx() as session:
        stored = await session.get(Run, run_id)
        stored.verdict = Verdict.VERIFIED_REPRODUCTION
    assert (await env.client.get(finding_url, headers=env.owner.headers)).json()["status"] == "CANDIDATE"
    async with env.tx() as session:
        stored = await session.get(Run, run_id)
        stored.status = RunStatus.COMPLETED
        stored.verification = _verification(control="NOT_RUN")
    assert (await env.client.get(finding_url, headers=env.owner.headers)).json()["status"] == "CANDIDATE"
    async with env.tx() as session:
        stored = await session.get(Run, run_id)
        stored.verification = _verification(control="PASS")
    verified = (await env.client.get(finding_url, headers=env.owner.headers)).json()
    assert verified["status"] == "VERIFIED_DEFECT"
    assert verified["confidence"] == "strict"

    # DT-07: the same strict run never verifies a finding whose rule a human has not approved
    async with env.tx() as session:
        row = await session.get(DiscoveryFinding, shipped["id"])
        row.status = FindingStatus.CANDIDATE
        row.spec = {**row.spec, "strict_capable": False}
    held = (await env.client.get(finding_url, headers=env.owner.headers)).json()
    assert held["status"] == "NEEDS_ORACLE_REVIEW", held
    proposed = await env.client.post(
        f"/api/v1/projects/{project['id']}/invariants",
        json={"spec": {**_invariant(), "invariant_id": "shipped-lte-order-v1"}},
        headers=env.owner.headers,
    )
    assert proposed.status_code == 201, proposed.text
    assert proposed.json()["review_status"] == "PROPOSED"
    async with env.tx() as session:
        row = await session.get(DiscoveryFinding, shipped["id"])
        row.status = FindingStatus.CANDIDATE
        row.invariant_version = proposed.json()["version"]
        row.spec = {**row.spec, "strict_capable": True}
    held = (await env.client.get(finding_url, headers=env.owner.headers)).json()
    assert held["status"] == "NEEDS_ORACLE_REVIEW", held


@pytest.mark.req("BD-15", "BD-24", "DT-14")
async def test_fixed_application_yields_no_strict_findings(env, tmp_path) -> None:
    project = await env.create_project("Warehouse fixed")
    source_id = await _source(env, project["id"])
    campaign = (await _campaign(env, project["id"], source_id)).json()
    await _inprocess_worker(_ctx(env, tmp_path), overcommit=False, duplicate_events=False).start(
        {"campaign_id": campaign["id"]}
    )
    findings = (
        await env.client.get(f"/api/v1/discovery/campaigns/{campaign['id']}/findings", headers=env.owner.headers)
    ).json()["items"]
    assert [f for f in findings if f["status"] in ("CANDIDATE", "VERIFIED_DEFECT")] == []
    assert await _outbox(env, svc.REPRODUCE_EVENT) == []


@pytest.mark.req("BD-24", "DT-14")
async def test_missing_docker_fails_the_campaign_with_remediation(env, tmp_path) -> None:
    project = await env.create_project("Warehouse")
    source_id = await _source(env, project["id"])
    campaign = (await _campaign(env, project["id"], source_id)).json()
    ctx = _ctx(env, tmp_path)
    await handlers(ctx)[svc.START_EVENT]({"campaign_id": campaign["id"]})
    failed = (await env.client.get(f"/api/v1/discovery/campaigns/{campaign['id']}", headers=env.owner.headers)).json()
    assert failed["status"] == "FAILED"
    assert "remediation: start Docker" in failed["stop_reason"]
    assert failed["findings_count"] == 0


@pytest.mark.req("BD-19", "DT-15")
async def test_cancel_during_exploration_stops_and_resume_skips_completed_episodes(env, tmp_path) -> None:
    project = await env.create_project("Warehouse")
    source_id = await _source(env, project["id"])
    campaign = (await _campaign(env, project["id"], source_id)).json()
    ctx = _ctx(env, tmp_path)
    calls = {"n": 0}

    def factory(app: Any, info: dict[str, Any]) -> InProcessSandbox:
        async def pause_after_some_steps(plan: Any) -> None:
            calls["n"] += 1
            if calls["n"] == 12:
                async with env.tx() as session:
                    row = await session.get(DiscoveryCampaign, campaign["id"])
                    await svc.control_campaign(session, row, "pause")

        return InProcessSandbox(WarehouseReplica(app), on_run=pause_after_some_steps)

    worker = DiscoveryWorker(ctx, sandbox_factory=factory)
    await worker.start({"campaign_id": campaign["id"]})
    paused = (await env.client.get(f"/api/v1/discovery/campaigns/{campaign['id']}", headers=env.owner.headers)).json()
    assert paused["status"] == "PAUSED"
    episodes_before = paused["episodes_done"]
    resumed = await env.client.post(f"/api/v1/discovery/campaigns/{campaign['id']}/resume", headers=env.owner.headers)
    assert resumed.json()["status"] == "QUEUED"
    await worker.control({"campaign_id": campaign["id"], "action": "resume"})
    done = (await env.client.get(f"/api/v1/discovery/campaigns/{campaign['id']}", headers=env.owner.headers)).json()
    assert done["status"] == "COMPLETED"
    assert done["episodes_done"] >= episodes_before
    assert done["episodes_done"] <= 8


# ------------------------------------------------------------------------------------------ review
async def _completed_campaign(env: Any, tmp_path: Path) -> tuple[dict[str, Any], list[dict[str, Any]]]:
    project = await env.create_project("Warehouse review")
    source_id = await _source(env, project["id"])
    campaign = (await _campaign(env, project["id"], source_id)).json()
    await _inprocess_worker(_ctx(env, tmp_path)).start({"campaign_id": campaign["id"]})
    findings = (
        await env.client.get(
            f"/api/v1/discovery/campaigns/{campaign['id']}/findings?limit=100", headers=env.owner.headers
        )
    ).json()["items"]
    return campaign, findings


@pytest.mark.req("BD-15", "DT-07", "DT-12")
async def test_review_decisions_and_reproduce_rules(env, tmp_path, code) -> None:
    campaign, findings = await _completed_campaign(env, tmp_path)
    review = [f for f in findings if f["status"] == "NEEDS_ORACLE_REVIEW"]
    expected = [f for f in findings if f["status"] == "EXPECTED_BEHAVIOR"]
    assert review and expected
    target = review[0]
    url = f"/api/v1/discovery/findings/{target['id']}"
    dismissed = await env.client.post(f"{url}/review", json={"decision": "dismiss"}, headers=env.owner.headers)
    assert dismissed.status_code == 200
    assert dismissed.json()["status"] == "DISMISSED"
    blocked = await env.client.post(f"{url}/reproduce", json={"idempotency_key": "r1"}, headers=env.owner.headers)
    assert blocked.status_code == 409
    confirmed = await env.client.post(
        f"{url}/review", json={"decision": "confirm_rule", "comment": "rule is right"}, headers=env.owner.headers
    )
    assert confirmed.json()["status"] == "CANDIDATE"
    handed = await env.client.post(f"{url}/reproduce", json={"idempotency_key": "r1"}, headers=env.owner.headers)
    assert handed.status_code == 202, handed.text
    assert handed.json()["case_id"]
    replay = await env.client.post(f"{url}/reproduce", json={"idempotency_key": "r1"}, headers=env.owner.headers)
    assert replay.json()["case_id"] == handed.json()["case_id"]

    rejection = expected[0]
    unsupported = await env.client.post(
        f"/api/v1/discovery/findings/{rejection['id']}/reproduce",
        json={"idempotency_key": "r2"},
        headers=env.owner.headers,
    )
    assert unsupported.status_code == 409
    duplicate_target = next(f for f in findings if f["id"] not in (target["id"], rejection["id"]))
    bad_dup = await env.client.post(
        f"/api/v1/discovery/findings/{rejection['id']}/review",
        json={"decision": "duplicate"},
        headers=env.owner.headers,
    )
    assert bad_dup.status_code == 422
    dup = await env.client.post(
        f"/api/v1/discovery/findings/{rejection['id']}/review",
        json={"decision": "duplicate", "duplicate_of": duplicate_target["id"]},
        headers=env.owner.headers,
    )
    assert dup.json()["status"] == "DUPLICATE"
    assert dup.json()["duplicate_of"] == duplicate_target["id"]

    bot = await env.user("triage-bot", kind=PrincipalKind.SERVICE)
    project_id = campaign["project_id"]
    await env.add_member(project_id, bot.id, Role.DEVELOPER)
    machine = await env.client.post(f"{url}/review", json={"decision": "dismiss"}, headers=bot.headers)
    assert machine.status_code == 403
    assert code(machine) == "FORBIDDEN"


@pytest.mark.req("BD-15", "DT-12")
async def test_split_separates_occurrences_without_losing_evidence(env, tmp_path, code) -> None:
    _, findings = await _completed_campaign(env, tmp_path)
    multi = next(f for f in findings if f["occurrence_count"] > 1)
    single = next(f for f in findings if f["occurrence_count"] == 1)
    refused = await env.client.post(
        f"/api/v1/discovery/findings/{single['id']}/review", json={"decision": "split"}, headers=env.owner.headers
    )
    assert refused.status_code == 409
    assert code(refused) == "CONFLICT"
    split = await env.client.post(
        f"/api/v1/discovery/findings/{multi['id']}/review", json={"decision": "split"}, headers=env.owner.headers
    )
    async with env.session() as session:
        rows = await session.execute(
            select(DiscoveryFinding.spec, DiscoveryFinding.status).where(
                DiscoveryFinding.campaign_id == multi["campaign_id"]
            )
        )
        twins = [status for spec, status in rows if (spec or {}).get("split_from") == multi["id"]]
    assert split.status_code == 200, split.text
    assert [t.value for t in twins] == ["NEEDS_ORACLE_REVIEW"]
    assert split.json()["occurrence_count"] == 1


# ------------------------------------------------------------------------------------------ invariants
def _invariant(**extra: Any) -> dict[str, Any]:
    spec: dict[str, Any] = {
        "invariant_id": "reserved-lte-on-hand",
        "provenance": "USER_APPROVED",
        "scope": "store",
        "description": "reserved stock never exceeds stock on hand",
        "store_predicates": [
            {
                "id": "reserved-lte-on-hand",
                "scope_table": "public.stock_levels",
                "quantifier": "forall",
                "predicate": {
                    "kind": "cmp",
                    "left": {"kind": "col", "table": "public.stock_levels", "column": "reserved"},
                    "op": "le",
                    "right": {"kind": "col", "table": "public.stock_levels", "column": "on_hand"},
                },
            }
        ],
        "severity": "high",
    }
    spec.update(extra)
    return spec


@pytest.mark.req("BD-10", "BD-22")
async def test_concurrent_registrations_of_one_invariant_version_share_one_record(env, code) -> None:
    """Two campaigns of one project register the same reviewed rule at the same time (the benchmark runs
    its scenarios concurrently): both requests get the one record, neither fails with a conflict."""
    import asyncio

    project = await env.create_project("Concurrent invariants")
    url = f"/api/v1/projects/{project['id']}/invariants"
    body = {"spec": _invariant(review_status="APPROVED")}
    answers = await asyncio.gather(*(env.client.post(url, json=body, headers=env.owner.headers) for _ in range(4)))
    assert sorted(a.status_code for a in answers) == [200, 200, 200, 201], [a.text for a in answers]
    assert len({a.json()["id"] for a in answers}) == 1
    assert len(await _approvals(env, project["id"], ApprovalType.APPROVE_INVARIANT)) == 1


@pytest.mark.req("BD-10", "DT-07")
async def test_invariant_registry_requires_human_approval(env, code) -> None:
    project = await env.create_project("Invariants")
    url = f"/api/v1/projects/{project['id']}/invariants"
    created = await env.client.post(url, json={"spec": _invariant(review_status="APPROVED")}, headers=env.owner.headers)
    assert created.status_code == 201, created.text
    body = created.json()
    assert body["review_status"] == "PROPOSED"
    assert body["version"] == 1
    again = await env.client.post(url, json={"spec": _invariant(review_status="APPROVED")}, headers=env.owner.headers)
    assert again.status_code == 200
    assert again.json()["id"] == body["id"]
    ai = await env.client.post(
        url,
        json={"spec": _invariant(invariant_id="ai-rule", provenance="AI_PROPOSED", review_status="APPROVED")},
        headers=env.owner.headers,
    )
    assert ai.status_code == 422
    pending = await _approvals(env, project["id"], ApprovalType.APPROVE_INVARIANT)
    assert len(pending) == 1
    decided = await env.client.post(
        f"/api/v1/approvals/{pending[0]['id']}/decide",
        json={"decision": "approve", "reviewed_scope_hash": pending[0]["scope_hash"]},
        headers=env.owner.headers,
    )
    assert decided.status_code == 200, decided.text
    listed = (await env.client.get(url, headers=env.owner.headers)).json()["items"]
    assert [(i["invariant_id"], i["review_status"]) for i in listed] == [("reserved-lte-on-hand", "APPROVED")]
    assert listed[0]["approved_by"] == env.owner.id
    async with env.session() as session:
        approved = await svc.approved_invariants(session, project["id"])
    assert [s.invariant_id for s in approved] == ["reserved-lte-on-hand"]
    filtered = (await env.client.get(f"{url}?review_status=PROPOSED", headers=env.owner.headers)).json()
    assert filtered["items"] == []


# ------------------------------------------------------------------------------------------ schedules
@pytest.mark.req("BD-21", "DT-16")
async def test_schedules_need_approval_and_fire_preapproved_campaigns(env, code) -> None:
    project = await env.create_project("Nightly")
    source_id = await _source(env, project["id"])
    url = f"/api/v1/projects/{project['id']}/discovery/schedules"
    invalid = await env.client.post(
        url, json={"cron": "61 * * * *", "spec": _spec(project["id"], source_id)}, headers=env.owner.headers
    )
    assert invalid.status_code == 422
    created = await env.client.post(
        url, json={"cron": "0 2 * * *", "spec": _spec(project["id"], source_id)}, headers=env.owner.headers
    )
    assert created.status_code == 201, created.text
    schedule = created.json()
    assert schedule["approval_status"] == "PENDING"
    assert schedule["next_run_at"]
    async with env.tx() as session:
        fired = await svc.fire_due_schedules(session, now=None, approval_ttl_seconds=3600)
    assert fired == []
    pending = (await _approvals(env, project["id"], ApprovalType.START_DISCOVERY))[0]
    await env.client.post(
        f"/api/v1/approvals/{pending['id']}/decide",
        json={"decision": "approve", "reviewed_scope_hash": pending["scope_hash"]},
        headers=env.owner.headers,
    )
    listed = (await env.client.get(url, headers=env.owner.headers)).json()["items"]
    assert listed[0]["approval_status"] == "APPROVED"
    from datetime import datetime, timedelta

    due = datetime.fromisoformat(listed[0]["next_run_at"]) + timedelta(minutes=1)
    async with env.tx() as session:
        fired = await svc.fire_due_schedules(session, now=due, approval_ttl_seconds=3600)
    assert len(fired) == 1
    campaigns = (
        await env.client.get(f"/api/v1/projects/{project['id']}/discovery/campaigns", headers=env.owner.headers)
    ).json()["items"]
    assert len(campaigns) == 1
    assert campaigns[0]["status"] == "QUEUED"
    async with env.tx() as session:
        again = await svc.fire_due_schedules(session, now=due, approval_ttl_seconds=3600)
    assert again == []


@pytest.mark.req("BD-20", "DT-16")
async def test_worker_entry_point_is_registered() -> None:
    from importlib.metadata import entry_points

    names = {ep.name: ep.value for ep in entry_points(group="bugclone.worker_handlers")}
    assert names.get("discovery") == "bugclone_discovery.worker:handlers"


@pytest.mark.req("BD-19", "DT-15")
async def test_exhausted_action_budget_ends_with_a_truthful_partial_result(env, tmp_path) -> None:
    project = await env.create_project("Warehouse budget")
    source_id = await _source(env, project["id"])
    campaign = (await _campaign(env, project["id"], source_id, budget={"max_episodes": 8, "max_actions": 12})).json()
    await _inprocess_worker(_ctx(env, tmp_path)).start({"campaign_id": campaign["id"]})
    done = (await env.client.get(f"/api/v1/discovery/campaigns/{campaign['id']}", headers=env.owner.headers)).json()
    assert done["status"] == "BUDGET_EXHAUSTED"
    assert done["stop_reason"] == "stopped: budget_actions"
    assert done["finished_at"]
    coverage = (
        await env.client.get(f"/api/v1/discovery/campaigns/{campaign['id']}/coverage", headers=env.owner.headers)
    ).json()
    assert coverage["metrics"], "partial coverage is still reported"


@pytest.mark.req("BD-10", "BD-24")
async def test_unknown_selected_invariant_fails_the_campaign_with_remediation(env, tmp_path) -> None:
    project = await env.create_project("Warehouse invariants")
    source_id = await _source(env, project["id"])
    campaign = (await _campaign(env, project["id"], source_id, invariants=["no-such-rule"])).json()
    await _inprocess_worker(_ctx(env, tmp_path)).start({"campaign_id": campaign["id"]})
    failed = (await env.client.get(f"/api/v1/discovery/campaigns/{campaign['id']}", headers=env.owner.headers)).json()
    assert failed["status"] == "FAILED"
    assert "remediation" in failed["stop_reason"]


# ------------------------------------------------------------------------------------------ wave 4 (0.11)
APP_HASH = "sha256:" + "a1" * 32
OTHER_HASH = "sha256:" + "b2" * 32


async def _decide(env: Any, approval_id: str, decision: str) -> None:
    approval = (await env.client.get(f"/api/v1/approvals/{approval_id}", headers=env.owner.headers)).json()
    decided = await env.client.post(
        f"/api/v1/approvals/{approval_id}/decide",
        json={"decision": decision, "reviewed_scope_hash": approval["scope_hash"]},
        headers=env.owner.headers,
    )
    assert decided.status_code == 200, decided.text


async def _campaign_json(env: Any, campaign_id: str) -> dict[str, Any]:
    response = await env.client.get(f"/api/v1/discovery/campaigns/{campaign_id}", headers=env.owner.headers)
    assert response.status_code == 200, response.text
    return response.json()


@pytest.mark.req("BD-17", "BD-20", "DT-13")
async def test_reproduce_answers_the_handoff_shape_and_deduplicates(env, tmp_path) -> None:
    _, findings = await _completed_campaign(env, tmp_path)
    # Candidates were handed off by the worker already; a finding awaiting oracle review was not.
    target = next(f for f in findings if f["status"] == "NEEDS_ORACLE_REVIEW" and f["case_id"] is None)
    url = f"/api/v1/discovery/findings/{target['id']}"
    first = await env.client.post(f"{url}/reproduce", json={"idempotency_key": "h-1"}, headers=env.owner.headers)
    assert first.status_code == 202, first.text
    body = first.json()
    assert body["status"] == "WAITING_APPROVAL" and body["deduplicated"] is False
    assert body["finding_id"] == target["id"] and body["case_id"] and body["plan_id"] == f"discovery-{target['id']}"
    assert body["run_id"] is None
    assert body["finding"]["id"] == target["id"] and body["finding"]["case_id"] == body["case_id"]
    approval = (await env.client.get(f"/api/v1/approvals/{body['approval_id']}", headers=env.owner.headers)).json()
    assert approval["approval_type"] == "LAUNCH_PLAN" and approval["status"] == "PENDING"

    # The worker enqueues the verification run on the hand-off event; the finding then names it.
    payload = next(e for e in await _outbox(env, svc.REPRODUCE_EVENT) if e["finding_id"] == target["id"])
    await _inprocess_worker(_ctx(env, tmp_path)).reproduce(payload)
    async with env.session() as session:
        run_id = (await session.execute(select(Run.id).where(Run.case_id == body["case_id"]))).scalar_one()
    finding = (await env.client.get(url, headers=env.owner.headers)).json()
    assert finding["reproduction_run_id"] == run_id

    again = await env.client.post(f"{url}/reproduce", json={"idempotency_key": "h-2"}, headers=env.owner.headers)
    assert again.status_code == 202
    repeat = again.json()
    assert repeat["status"] == "DEDUPLICATED" and repeat["deduplicated"] is True
    assert (repeat["case_id"], repeat["plan_id"], repeat["approval_id"], repeat["run_id"]) == (
        body["case_id"],
        body["plan_id"],
        body["approval_id"],
        run_id,
    )
    assert repeat["finding"]["reproduction_run_id"] == run_id
    assert len([e for e in await _outbox(env, svc.REPRODUCE_EVENT) if e["finding_id"] == target["id"]]) == 1


@pytest.mark.req("BD-17")
def test_reproduce_status_follows_the_plan_approval() -> None:
    finding = DiscoveryFinding(id="f-1", campaign_id="c-1", project_id="p-1", fingerprint="fp", status="CANDIDATE",
                               expected="", actual="", occurrence_count=1, confidence="observation",
                               spec={"reproduction": {"run_id": "r-1"}})  # fmt: skip
    pending = Approval(id="a-1", status="PENDING", expires_at=svc.utcnow() + timedelta(hours=1))
    approved = Approval(id="a-1", status="APPROVED", expires_at=svc.utcnow() + timedelta(hours=1))
    assert svc.reproduce_out(svc.Handoff(finding, "case-1", "plan-1", pending, True)).status == "WAITING_APPROVAL"
    queued = svc.reproduce_out(svc.Handoff(finding, "case-1", "plan-1", approved, True))
    assert (queued.status, queued.run_id, queued.approval_id, queued.deduplicated) == ("QUEUED", "r-1", "a-1", False)
    assert svc.reproduce_out(svc.Handoff(finding, "case-1", "plan-1", None, True)).status == "QUEUED"
    dedup = svc.reproduce_out(svc.Handoff(finding, "case-1", "plan-1", pending, False))
    assert dedup.status == "DEDUPLICATED" and dedup.deduplicated is True


@pytest.mark.req("BD-10", "BD-11")
async def test_invariant_out_names_its_approval(env) -> None:
    project = await env.create_project("Invariant approvals")
    url = f"/api/v1/projects/{project['id']}/invariants"
    created = (
        await env.client.post(url, json={"spec": _invariant(review_status="APPROVED")}, headers=env.owner.headers)
    ).json()
    pending = await _approvals(env, project["id"], ApprovalType.APPROVE_INVARIANT)
    assert created["approval_id"] == pending[0]["id"]
    proposed = (
        await env.client.post(
            url,
            json={"spec": _invariant(invariant_id="proposal-only", provenance="AI_PROPOSED")},
            headers=env.owner.headers,
        )
    ).json()
    assert proposed["approval_id"] is None
    listed = {i["invariant_id"]: i for i in (await env.client.get(url, headers=env.owner.headers)).json()["items"]}
    assert listed["reserved-lte-on-hand"]["approval_id"] == pending[0]["id"]


@pytest.mark.req("BD-19", "BD-24")
async def test_campaign_out_reports_pending_approval_type_and_llm_calls(env) -> None:
    project = await env.create_project("Counters")
    source_id = await _source(env, project["id"])
    bot = await env.user("counter-bot", kind=PrincipalKind.SERVICE)
    await env.add_member(project["id"], bot.id, Role.DEVELOPER)
    waiting = (await _campaign(env, project["id"], source_id, key="w-1", user=bot)).json()
    assert waiting["pending_approval_type"] == "START_DISCOVERY" and waiting["llm_calls"] is None
    queued = (await _campaign(env, project["id"], source_id, key="q-1")).json()
    assert queued["pending_approval_type"] is None and queued["llm_calls"] is None
    async with env.tx() as session:
        started = await svc.begin_campaign(session, queued["id"])
        assert started is not None and started.llm_calls == 0
        assert await svc.add_llm_calls(session, queued["id"], 3) == 3
        assert await svc.add_llm_calls(session, queued["id"], 2) == 5
        with pytest.raises(ValidationFailedError):
            await svc.add_llm_calls(session, queued["id"], -1)
    assert (await _campaign_json(env, queued["id"]))["llm_calls"] == 5


@pytest.mark.req("BD-24", "BD-19")
@pytest.mark.security
async def test_dependency_egress_waits_for_one_project_approval_and_resumes(env) -> None:
    project = await env.create_project("Egress")
    source_id = await _source(env, project["id"])
    first = (await _campaign(env, project["id"], source_id, key="e-1")).json()
    second = (await _campaign(env, project["id"], source_id, key="e-2")).json()
    starts_before = len(await _outbox(env, svc.START_EVENT))
    async with env.tx() as session:
        row = await svc.get_campaign(session, first["id"])
        assert await svc.begin_campaign(session, row.id) is not None  # QUEUED -> PROVISIONING
        approval = await svc.request_dependency_egress(session, row, app_spec_hash=APP_HASH, reason="offline build")
        again = await svc.request_dependency_egress(session, row, app_spec_hash=APP_HASH, reason="retry")
        assert again.id == approval.id
        assert (approval.approval_type, approval.case_id, approval.scope["spec_hash"]) == (
            ApprovalType.ENABLE_DEPENDENCY_EGRESS,
            None,
            APP_HASH,
        )
        other = await svc.get_campaign(session, second["id"])
        shared = await svc.request_dependency_egress(session, other, app_spec_hash=APP_HASH, reason="offline build")
        assert shared.id == approval.id, "a pending egress approval of the same AppSpec is reused"
        with pytest.raises(ValidationFailedError):
            await svc.request_dependency_egress(session, other, app_spec_hash="not-a-digest", reason="x")
    for campaign_id in (first["id"], second["id"]):
        body = await _campaign_json(env, campaign_id)
        assert body["status"] == "WAITING_APPROVAL"
        assert (body["pending_approval_id"], body["pending_approval_type"]) == (approval.id, "ENABLE_DEPENDENCY_EGRESS")
    listed = (
        await env.client.get(
            f"/api/v1/projects/{project['id']}/approvals?approval_type=ENABLE_DEPENDENCY_EGRESS&status=PENDING",
            headers=env.owner.headers,
        )
    ).json()["items"]
    assert [a["id"] for a in listed] == [approval.id]

    await _decide(env, approval.id, "approve")
    async with env.tx() as session:  # the orchestrator's approval.decided hook
        changed, _ = await svc.reconcile_approval(session, approval.id)
    assert sorted(changed) == sorted([first["id"], second["id"]])
    for campaign_id in (first["id"], second["id"]):
        body = await _campaign_json(env, campaign_id)
        assert body["status"] == "QUEUED" and body["pending_approval_id"] is None
    assert len(await _outbox(env, svc.START_EVENT)) == starts_before + 2
    third = (await _campaign(env, project["id"], source_id, key="e-3")).json()
    async with env.tx() as session:
        assert (await svc.begin_campaign(session, first["id"])).status == CampaignStatus.PROVISIONING
        row = await svc.get_campaign(session, third["id"])
        reused = await svc.request_dependency_egress(session, row, app_spec_hash=APP_HASH, reason="offline build")
        assert reused.id == approval.id and row.status == CampaignStatus.QUEUED, "approved egress is reused as is"
    assert len(await _approvals(env, project["id"], ApprovalType.ENABLE_DEPENDENCY_EGRESS)) == 1


@pytest.mark.req("BD-24", "BD-19")
@pytest.mark.security
async def test_rejected_dependency_egress_denies_the_campaign_and_bad_states_conflict(env) -> None:
    project = await env.create_project("Egress denied")
    source_id = await _source(env, project["id"])
    campaign = (await _campaign(env, project["id"], source_id, key="d-1")).json()
    async with env.tx() as session:
        row = await svc.get_campaign(session, campaign["id"])
        approval = await svc.request_dependency_egress(session, row, app_spec_hash=OTHER_HASH, reason="offline build")
    await _decide(env, approval.id, "reject")
    denied = await _campaign_json(env, campaign["id"])  # lazy reconciliation on read
    assert denied["status"] == "POLICY_DENIED" and denied["pending_approval_id"] is None
    assert denied["stop_reason"].startswith("dependency egress approval rejected")
    assert "remediation" in denied["stop_reason"]
    async with env.tx() as session:
        row = await svc.get_campaign(session, campaign["id"])
        with pytest.raises(ConflictError):
            await svc.request_dependency_egress(session, row, app_spec_hash=OTHER_HASH, reason="again")
    bot = await env.user("egress-bot", kind=PrincipalKind.SERVICE)
    await env.add_member(project["id"], bot.id, Role.DEVELOPER)
    waiting = (await _campaign(env, project["id"], source_id, key="d-2", user=bot)).json()
    async with env.tx() as session:
        row = await svc.get_campaign(session, waiting["id"])
        with pytest.raises(ConflictError):  # it waits on its start approval
            await svc.request_dependency_egress(session, row, app_spec_hash=OTHER_HASH, reason="build")


@pytest.mark.req("BD-14", "DT-11")
async def test_coverage_lists_are_stored_in_their_columns(env, tmp_path) -> None:
    campaign, _ = await _completed_campaign(env, tmp_path)
    async with env.session() as session:
        rows = await svc.latest_coverage_rows(session, campaign["id"])
        summary = next(r for r in rows if r.metric_kind == svc.SUMMARY_METRIC)
        lists = (summary.unvisited, summary.unsupported, summary.notes)
        exclusions = list(summary.exclusions)
    assert all(value is not None for value in lists)
    assert not any(str(e).startswith(("unvisited:", "unsupported:", "note:")) for e in exclusions)
    coverage = (
        await env.client.get(f"/api/v1/discovery/campaigns/{campaign['id']}/coverage", headers=env.owner.headers)
    ).json()
    assert (coverage["unvisited"], coverage["unsupported"], coverage["notes"]) == lists
    # A summary row written before migration 0003 (lists encoded in exclusions) still reads the same way.
    legacy = CoverageSnapshot(
        id=new_id(), campaign_id=campaign["id"], revision="r", profile="p", metric_kind=svc.SUMMARY_METRIC,
        numerator=0, denominator=None, source="semantic_runner", universe_version="checkpoint",
        exclusions=["unvisited:GET /legacy", "unsupported:websocket", "note:legacy note", "cell:x"],
    )  # fmt: skip
    assert svc._summary_lists([legacy]) == {
        "unvisited": ["GET /legacy"],
        "unsupported": ["websocket"],
        "note": ["legacy note"],
        "cell": ["x"],
        "perm": [],
        "state": [],
    }
