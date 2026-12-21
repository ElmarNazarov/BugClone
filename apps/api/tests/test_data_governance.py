# SPDX-License-Identifier: Apache-2.0
"""Data governance (FP-32, FT-23, T-25): field classification and masked views per role, secret scanning of
uploads and internal evidence, download approval, structured deletion, retention, revocation of scoped
credentials and verified audit exports."""

from __future__ import annotations

import asyncio
import hashlib
import json
from datetime import timedelta
from pathlib import Path
from types import SimpleNamespace
from typing import Any
from urllib.parse import parse_qs, urlparse

import pytest
from sqlalchemy import func, select, update

from bugclone_api.__main__ import main as cli_main
from bugclone_api.bootstrap import bootstrap
from bugclone_api.db import Database
from bugclone_api.db.models import (
    Activity,
    Analysis,
    Artifact,
    AuditEvent,
    CampaignSchedule,
    CoverageSnapshot,
    DiscoveryCampaign,
    Experiment,
    Observation,
    OutboxMessage,
    Project,
    Run,
    RunEvent,
)
from bugclone_api.ports import SanitizedContent, ScanOutcome
from bugclone_api.services import activities, artifacts, audit, deletion, outbox, retention
from bugclone_api.services import runs as run_service
from bugclone_api.services._common import utcnow
from bugclone_api.settings import Settings
from bugclone_domain.enums import (
    ApprovalStatus,
    ArtifactRole,
    ArtifactStatus,
    CampaignStatus,
    ConfidenceClass,
    DataClassification,
    FactKind,
    ProjectStatus,
    Role,
    RunEventType,
    RunProfile,
    RunStatus,
)
from bugclone_domain.ids import new_id
from bugclone_domain.models.media import UploadValidation

from .conftest import make_ports

EMAIL = "ann@example.test"
API_TOKEN = "tok-synthetic-0001"
CARD = "4000-0000-0000-0002"
FIXTURE = {
    "schema_version": "bugclone.fixture.v1",
    "tables": {"customers": [{"id": 1, "email": EMAIL, "api_token": API_TOKEN, "tier": "gold"}]},
}
GOVERNANCE: dict[str, Any] = {
    "field_classifications": [
        {"table": "customers", "column": "id", "level": "public"},
        {"table": "customers", "column": "email", "level": "sensitive"},
        {"table": "customers", "column": "api_token", "level": "secret"},
        {"table": "*", "column": "card", "level": "secret"},
        {"table": "*", "column": "total", "level": "public"},
    ],
    "masked_views": [
        {"role": "reviewer", "max_visible_level": "public", "mask": "type_only"},
        {"role": "agent", "max_visible_level": "public", "mask": "drop"},
    ],
    "download_approval_classifications": ["PROJECT_SANITIZED"],
}


def _policy(**governance: Any) -> dict[str, Any]:
    return {"data_governance": {**GOVERNANCE, **governance}}


async def _member(env, project_id: str, name: str, role: Role):
    user = await env.user(name)
    await env.add_member(project_id, user.id, role)
    return user


async def _internal(env, project_id: str, data: bytes, classification: DataClassification, **extra: Any) -> str:
    async with env.tx() as session:
        artifact = await artifacts.store_internal(
            session,
            ports=env.ports,
            project_id=project_id,
            data=data,
            media_type=extra.pop("media_type", "application/json"),
            classification=classification,
            role=extra.pop("role", ArtifactRole.FIXTURE),
            created_by=env.owner.id,
            **extra,
        )
        return str(artifact.id)


async def _upload(env, project_id: str, data: bytes, name: str = "evidence.txt", user=None):
    return await env.client.post(
        f"/api/v1/projects/{project_id}/artifacts",
        files={"file": (name, data, "text/plain")},
        data={"role": "log"},
        headers=(user or env.owner).headers,
    )


async def _audit_ops(env, project_id: str) -> list[SimpleNamespace]:
    async with env.session() as session:
        rows = (
            await session.execute(
                select(AuditEvent).where(AuditEvent.project_id == project_id).order_by(AuditEvent.seq)
            )
        ).scalars()
        return [
            SimpleNamespace(
                id=e.id, operation=e.operation, outcome=e.outcome, metadata_sanitized=dict(e.metadata_sanitized)
            )
            for e in rows
        ]


# ============================================================================== masked views
@pytest.mark.req("FP-32", "FT-23")
async def test_masked_views_follow_field_classification_and_role(env, code) -> None:
    project = await env.create_project("Masked", policy=_policy())
    pid = project["id"]
    sanitized = await _internal(env, pid, json.dumps(FIXTURE).encode(), DataClassification.PROJECT_SANITIZED)
    url = f"/api/v1/artifacts/{sanitized}/masked-view"

    owner = await env.client.get(url, headers=env.owner.headers)
    assert owner.status_code == 200, owner.text
    body = owner.json()
    assert body["role"] == "owner" and body["max_visible_level"] == "sensitive"
    row = body["content"]["tables"]["customers"][0]
    assert row == {"id": 1, "email": EMAIL, "api_token": "[MASKED:secret]", "tier": "gold"}

    developer = await _member(env, pid, "dev", Role.DEVELOPER)
    dev = (await env.client.get(url, headers=developer.headers)).json()
    assert dev["content"]["tables"]["customers"][0] == {
        "id": 1,
        "email": "[MASKED:sensitive]",
        "api_token": "[MASKED:secret]",
        "tier": "gold",
    }
    assert {(f["table"], f["column"], f["level"]) for f in dev["masked_fields"]} == {
        ("customers", "email", "sensitive"),
        ("customers", "api_token", "secret"),
    }

    reviewer = await _member(env, pid, "rev", Role.REVIEWER)
    rev = (await env.client.get(url, headers=reviewer.headers)).json()
    assert rev["mask"] == "type_only"
    assert rev["content"]["tables"]["customers"][0] == {
        "id": 1,
        "email": "<str>",
        "api_token": "<str>",
        "tier": "<str>",
    }

    agent = await _member(env, pid, "bot", Role.AGENT)
    dropped = (await env.client.get(url, headers=agent.headers)).json()
    assert dropped["content"]["tables"]["customers"][0] == {"id": 1}

    for response in (dev, rev, dropped):
        text = json.dumps(response)
        assert API_TOKEN not in text
        assert hashlib.sha256(API_TOKEN.encode()).hexdigest() not in text, "a mask never carries a hash"
    assert EMAIL not in json.dumps(dev) and EMAIL not in json.dumps(rev)

    outsider = await env.user("outsider")
    hidden = await env.client.get(url, headers=outsider.headers)
    assert hidden.status_code == 404 and code(hidden) == "NOT_FOUND"
    missing = await env.client.get("/api/v1/artifacts/does-not-exist/masked-view", headers=env.owner.headers)
    assert missing.status_code == 404
    events = [e for e in await _audit_ops(env, pid) if e.operation == "artifact.masked_view"]
    assert len(events) == 4
    assert {e.metadata_sanitized["max_visible_level"] for e in events} == {"sensitive", "internal", "public"}


@pytest.mark.req("FP-32", "FT-23")
async def test_masked_views_of_restricted_secret_ref_generic_json_and_text(env, code) -> None:
    project = await env.create_project("Masked2", policy=_policy())
    pid = project["id"]
    developer = await _member(env, pid, "dev", Role.DEVELOPER)
    restricted = await _internal(env, pid, json.dumps(FIXTURE).encode(), DataClassification.PROJECT_RESTRICTED)
    url = f"/api/v1/artifacts/{restricted}/masked-view"
    owner = (await env.client.get(url, headers=env.owner.headers)).json()
    assert owner["content"]["tables"]["customers"][0]["email"] == EMAIL
    dev = (await env.client.get(url, headers=developer.headers)).json()
    assert dev["max_visible_level"] == "public"
    assert dev["content"]["tables"]["customers"][0] == {
        "id": 1,
        "email": "[MASKED:sensitive]",
        "api_token": "[MASKED:secret]",
        "tier": "[MASKED:internal]",
    }
    assert any("restricted-read" in note for note in dev["notes"])

    secret_ref = await _internal(env, pid, b'{"ref":"vault:x"}', DataClassification.SECRET_REF)
    denied = await env.client.get(f"/api/v1/artifacts/{secret_ref}/masked-view", headers=env.owner.headers)
    assert denied.status_code == 403 and code(denied) == "FORBIDDEN"

    order = {"order": {"card": CARD, "total": "10.00", "items": [{"card": CARD, "sku": "A-1"}]}}
    generic = await _internal(env, pid, json.dumps(order).encode(), DataClassification.PROJECT_SANITIZED)
    shown = (await env.client.get(f"/api/v1/artifacts/{generic}/masked-view", headers=developer.headers)).json()
    assert shown["content"] == {
        "order": {"card": "[MASKED:secret]", "total": "10.00", "items": [{"card": "[MASKED:secret]", "sku": "A-1"}]}
    }
    assert shown["masked_fields"] == [{"table": "*", "column": "card", "level": "secret", "values_masked": 2}]

    log = b"login ok for user 7\npassword=hunter2-synthetic\n"
    text_id = await _internal(
        env, pid, log, DataClassification.PROJECT_SANITIZED, media_type="text/plain", role=ArtifactRole.LOG
    )
    text_url = f"/api/v1/artifacts/{text_id}/masked-view"
    text_view = (await env.client.get(text_url, headers=developer.headers)).json()
    assert "login ok" in text_view["content"] and "hunter2" not in text_view["content"]
    reviewer = await _member(env, pid, "rev", Role.REVIEWER)
    masked_text = (await env.client.get(text_url, headers=reviewer.headers)).json()
    assert masked_text["content"] == "<str>"

    binary = await _internal(
        env, pid, b"\x89PNG\r\n\x1a\n\xff\xfe", DataClassification.PROJECT_SANITIZED, media_type="image/png"
    )
    unsupported = await env.client.get(f"/api/v1/artifacts/{binary}/masked-view", headers=env.owner.headers)
    assert unsupported.status_code == 415


# ============================================================================== secret scanning
@pytest.mark.req("FP-32", "TH-05")
async def test_uploads_with_credentials_are_restricted_or_rejected_per_policy(env, code) -> None:
    lenient = await env.create_project("Lenient")
    kept = await _upload(env, lenient["id"], b"debug AKIA0000SYNTHETIC0000 trace")
    assert kept.status_code == 201, kept.text
    artifact = kept.json()
    assert artifact["classification"] == "PROJECT_RESTRICTED"
    assert artifact["scan"]["blocked_external"] is True
    assert any("credentials detected (api_key)" in note for note in artifact["scan"]["notes"])

    strict = await env.create_project("Strict", policy=_policy(secret_upload_action="reject"))
    before = set(env.store.objects)
    rejected = await _upload(env, strict["id"], b"debug AKIA0000SYNTHETIC0000 trace")
    assert rejected.status_code == 422 and code(rejected) == "VALIDATION_FAILED"
    details = rejected.json()["error"]["details"]
    assert details["code"] == "secret_detected" and details["finding_kinds"] == ["api_key"]
    assert "AKIA" not in rejected.text
    assert set(env.store.objects) == before, "quarantined bytes are removed"
    async with env.session() as session:
        rows = (
            await session.execute(select(func.count()).select_from(Artifact).where(Artifact.project_id == strict["id"]))
        ).scalar_one()
    assert rows == 0
    denied = [e for e in await _audit_ops(env, strict["id"]) if e.operation == "artifact.upload"]
    assert [e.outcome for e in denied] == ["denied"]
    assert denied[0].metadata_sanitized["finding_kinds"] == ["api_key"]
    clean = await _upload(env, strict["id"], b"nothing secret here")
    assert clean.status_code == 201


@pytest.mark.req("FP-32", "TH-05")
async def test_worker_validation_rejects_credentials_under_a_reject_policy(make_env) -> None:
    async with make_env(ports=make_ports(validator=False)) as env:
        project = await env.create_project("Deferred", policy=_policy(secret_upload_action="reject"))
        pending = await _upload(env, project["id"], b"AKIA0000SYNTHETIC0000")
        assert pending.status_code == 202
        artifact_id = pending.json()["id"]
        async with env.tx() as session:
            done = await artifacts.complete_validation(
                session,
                ports=env.ports,
                artifact_id=artifact_id,
                outcome=UploadValidation(ok=True, media_type="text/plain"),
                scan=ScanOutcome(scanned=True, findings_count=1, finding_kinds=["api_key"], blocked=True),
            )
            assert done.status == ArtifactStatus.REJECTED
        assert artifact_id in env.store.deleted or all(
            ref.project_id != project["id"] for ref, _ in env.store.objects.values()
        )


async def _fake_scan_bytes(data: bytes, media_type: str) -> ScanOutcome:
    if b"AKIA" in data:
        return ScanOutcome(scanned=True, findings_count=1, finding_kinds=["api_key"], blocked=True, gate="BLOCKED")
    return ScanOutcome(scanned=True, gate="PASSED")


@pytest.mark.req("FP-32", "TH-05")
async def test_internal_evidence_is_secret_scanned_and_escalated(env) -> None:
    env.ports.scan_bytes = _fake_scan_bytes
    project = await env.create_project("Evidence")
    leaked = await _internal(
        env, project["id"], b'{"log":"AKIA0000SYNTHETIC0000"}', DataClassification.PROJECT_SANITIZED
    )
    clean = await _internal(env, project["id"], b'{"log":"fine"}', DataClassification.PROJECT_SANITIZED)
    capsule = await _internal(
        env,
        project["id"],
        b"PK archive AKIA0000SYNTHETIC0000",
        DataClassification.PROJECT_SANITIZED,
        role=ArtifactRole.CAPSULE,
        media_type="application/zip",
    )
    async with env.session() as session:
        rows = {
            a.id: SimpleNamespace(classification=a.classification, scan=dict(a.scan))
            for a in (await session.execute(select(Artifact).where(Artifact.project_id == project["id"]))).scalars()
        }
    assert rows[leaked].classification == DataClassification.PROJECT_RESTRICTED
    assert rows[leaked].scan["scanned"] is True and rows[leaked].scan["finding_kinds"] == ["api_key"]
    assert rows[leaked].scan["gate"] == "BLOCKED"
    assert rows[clean].classification == DataClassification.PROJECT_SANITIZED
    assert rows[clean].scan["scanned"] is True and rows[clean].scan["findings_count"] == 0
    assert rows[capsule].classification == DataClassification.PROJECT_SANITIZED, "capsules keep their own gate"
    assert rows[capsule].scan["finding_kinds"] == ["api_key"] and rows[capsule].scan["blocked_external"] is True


# ============================================================================== download approval
@pytest.mark.req("FP-32", "FT-23", "T-25")
async def test_download_of_policy_listed_classification_needs_single_use_approval(env, code) -> None:
    project = await env.create_project("Approved downloads", policy=_policy())
    pid = project["id"]
    developer = await _member(env, pid, "dev", Role.DEVELOPER)
    artifact_id = await _internal(env, pid, json.dumps(FIXTURE).encode(), DataClassification.PROJECT_SANITIZED)
    link_url = f"/api/v1/artifacts/{artifact_id}/download-link"

    first = await env.client.post(link_url, headers=developer.headers)
    assert first.status_code == 403 and code(first) == "APPROVAL_REQUIRED"
    approval_id = first.json()["error"]["details"]["approval_id"]
    again = await env.client.post(link_url, headers=developer.headers)
    assert again.json()["error"]["details"]["approval_id"] == approval_id, "one pending request per download"
    approval = (await env.client.get(f"/api/v1/approvals/{approval_id}", headers=env.owner.headers)).json()
    assert approval["approval_type"] == "DOWNLOAD_ARTIFACT" and approval["status"] == "PENDING"
    assert approval["scope"]["materials"] == [artifact_id]
    assert approval["scope"]["destinations"] == [f"principal:{developer.id}"]

    self_decide = await env.client.post(
        f"/api/v1/approvals/{approval_id}/decide",
        json={"decision": "approve", "reviewed_scope_hash": approval["scope_hash"]},
        headers=developer.headers,
    )
    assert self_decide.status_code == 403, "developers cannot decide approvals"
    decided = await env.client.post(
        f"/api/v1/approvals/{approval_id}/decide",
        json={"decision": "approve", "reviewed_scope_hash": approval["scope_hash"]},
        headers=env.owner.headers,
    )
    assert decided.status_code == 200, decided.text

    other = await _member(env, pid, "dev2", Role.DEVELOPER)
    not_shared = await env.client.post(link_url, headers=other.headers)
    assert not_shared.status_code == 403 and code(not_shared) == "APPROVAL_REQUIRED"
    assert not_shared.json()["error"]["details"]["approval_id"] != approval_id, "approvals are per principal"

    link = await env.client.post(link_url, headers=developer.headers)
    assert link.status_code == 200, link.text
    url = link.json()["url"]
    downloaded = await env.client.get(url)
    assert downloaded.status_code == 200 and json.loads(downloaded.content) == FIXTURE
    replay = await env.client.get(url)
    assert replay.status_code == 403, "the approval was consumed by the first download"
    async with env.session() as session:
        status = (
            await session.execute(select(AuditEvent).where(AuditEvent.operation == "artifact.download"))
        ).scalar_one()
        assert status.metadata_sanitized["approval_id"] == approval_id
    consumed = (await env.client.get(f"/api/v1/approvals/{approval_id}", headers=env.owner.headers)).json()
    assert consumed["status"] == ApprovalStatus.CONSUMED.value
    renewed = await env.client.post(link_url, headers=developer.headers)
    assert renewed.status_code == 403 and renewed.json()["error"]["details"]["approval_id"] != approval_id

    restricted = await _internal(env, pid, b'{"a":1}', DataClassification.PROJECT_RESTRICTED)
    unlisted = await env.client.post(f"/api/v1/artifacts/{restricted}/download-link", headers=env.owner.headers)
    assert unlisted.status_code == 200, "classifications outside the policy list need no download approval"


# ============================================================================== revocation
@pytest.mark.req("FT-23", "T-25", "NFR-25")
@pytest.mark.security
async def test_revoked_scoped_token_loses_api_sse_and_download_access_immediately(env, code) -> None:
    project = await env.create_project("Revocation")
    case = await env.create_case(project["id"])
    run = await env.create_run(case["id"])
    artifact_id = await _internal(env, project["id"], b'{"ok":true}', DataClassification.PUBLIC_FIXTURE)
    created = await env.client.post(
        "/api/v1/tokens",
        json={
            "name": "ci-reader",
            "kind": "service",
            "scopes": ["case:read", "run:read", "artifact:read"],
            "project_ids": [project["id"]],
        },
        headers=env.owner.headers,
    )
    assert created.status_code == 201, created.text
    token = created.json()
    headers = {"Authorization": f"Bearer {token['token']}"}
    assert (await env.client.get(f"/api/v1/cases/{case['id']}", headers=headers)).status_code == 200
    link = await env.client.post(f"/api/v1/artifacts/{artifact_id}/download-link", headers=headers)
    assert link.status_code == 200, link.text
    signed = link.json()["url"]
    assert parse_qs(urlparse(signed).query)["token"]

    revoked = await env.client.delete(f"/api/v1/tokens/{token['id']}", headers=env.owner.headers)
    assert revoked.status_code == 200
    api = await env.client.get(f"/api/v1/cases/{case['id']}", headers=headers)
    assert api.status_code == 401 and code(api) == "UNAUTHENTICATED"
    sse = await env.client.get(f"/api/v1/runs/{run['id']}/events", headers=headers)
    assert sse.status_code == 401
    download = await env.client.get(signed)
    assert download.status_code == 403 and code(download) == "FORBIDDEN"
    new_link = await env.client.post(f"/api/v1/artifacts/{artifact_id}/download-link", headers=headers)
    assert new_link.status_code == 401


# ============================================================================== audit export
@pytest.mark.req("FT-23", "FR-43")
async def test_audit_export_verifies_offline_and_detects_tampering(env, tmp_path: Path, capsys) -> None:
    project = await env.create_project("Audited")
    await env.create_case(project["id"])
    exported = await env.client.post(
        f"/api/v1/projects/{project['id']}/audit-exports", json={}, headers=env.owner.headers
    )
    assert exported.status_code == 201, exported.text
    export = exported.json()
    assert export["chain_verified"] is True
    data = next(blob for ref, blob in env.store.objects.values() if ref.artifact_id == export["artifact_id"])
    result = audit.verify_export(data)
    assert result.ok and result.complete and result.checked == export["event_count"] >= 2
    assert result.head_hash == export["head_hash"]

    lines = data.decode().splitlines()
    record = json.loads(lines[1])
    record["metadata"] = {**record["metadata"], "name": "edited"}
    tampered = "\n".join([lines[0], json.dumps(record), *lines[2:]]).encode()
    broken = audit.verify_export(tampered)
    assert not broken.ok and broken.reason == "hash mismatch" and broken.first_broken_seq == record["seq"]
    dropped = audit.verify_export("\n".join([lines[0], *lines[2:]]).encode())
    assert not dropped.ok
    assert not audit.verify_export(b"not an export").ok

    good = tmp_path / "audit.jsonl"
    good.write_bytes(data)
    bad = tmp_path / "tampered.jsonl"
    bad.write_bytes(tampered)
    assert await asyncio.to_thread(cli_main, ["verify-audit-export", str(good)]) == 0
    assert json.loads(capsys.readouterr().out)["ok"] is True
    assert await asyncio.to_thread(cli_main, ["verify-audit-export", str(bad)]) == 1
    assert json.loads(capsys.readouterr().out)["reason"] == "hash mismatch"

    window = await env.client.post(
        f"/api/v1/projects/{project['id']}/audit-exports",
        json={"since": json.loads(lines[2])["occurred_at"]},
        headers=env.owner.headers,
    )
    window_data = next(
        blob for ref, blob in env.store.objects.values() if ref.artifact_id == window.json()["artifact_id"]
    )
    partial = audit.verify_export(window_data)
    assert partial.ok and not partial.complete


# ============================================================================== retention
async def _age(env, artifact_ids: list[str], days: int) -> None:
    async with env.tx() as session:
        await session.execute(
            update(Artifact).where(Artifact.id.in_(artifact_ids)).values(created_at=utcnow() - timedelta(days=days))
        )


@pytest.mark.req("FP-32", "FT-23", "T-25")
async def test_retention_run_deletes_due_artifacts_and_prunes_metadata(env, code) -> None:
    project = await env.create_project("Retention")
    pid = project["id"]
    case = await env.create_case(pid)
    active_run = await env.create_run(case["id"], key="active")
    old_restricted = await _internal(env, pid, b'{"r":1}', DataClassification.PROJECT_RESTRICTED)
    in_use = await _internal(env, pid, b'{"r":2}', DataClassification.PROJECT_RESTRICTED)
    young = await _internal(env, pid, b'{"r":3}', DataClassification.PROJECT_RESTRICTED)
    old_sanitized = await _internal(env, pid, b'{"s":1}', DataClassification.PROJECT_SANITIZED)
    mid_sanitized = await _internal(env, pid, b'{"s":2}', DataClassification.PROJECT_SANITIZED)
    public = await _internal(env, pid, b'{"p":1}', DataClassification.PUBLIC_FIXTURE)
    attached = await env.client.post(
        f"/api/v1/cases/{case['id']}/artifacts",
        json={"artifact_id": in_use, "role": "fixture"},
        headers=env.owner.headers,
    )
    assert attached.status_code == 201, attached.text
    link = await env.client.post(f"/api/v1/artifacts/{old_restricted}/download-link", headers=env.owner.headers)
    assert link.status_code == 200
    await _age(env, [old_restricted, in_use], 8)
    await _age(env, [old_sanitized], 31)
    await _age(env, [mid_sanitized], 10)
    await _age(env, [public], 400)

    other_case = await env.create_case(pid, title="finished")
    finished = await env.create_run(other_case["id"], key="finished")
    async with env.tx() as session:
        await run_service.transition(session, finished["id"], RunStatus.CANCELLED)
        await session.execute(
            update(RunEvent).where(RunEvent.run_id == finished["id"]).values(occurred_at=utcnow() - timedelta(days=91))
        )
        done = await outbox.add(
            session, event_type="test.done", aggregate_type="test", aggregate_id="x", payload={}, project_id=pid
        )
        await session.execute(
            update(OutboxMessage)
            .where(OutboxMessage.id == done.id)
            .values(status=outbox.DONE, created_at=utcnow() - timedelta(days=91))
        )

    url = f"/api/v1/projects/{pid}/retention-runs"
    developer = await _member(env, pid, "dev", Role.DEVELOPER)
    forbidden = await env.client.post(url, json={}, headers=developer.headers)
    assert forbidden.status_code == 403
    outsider = await env.user("outsider")
    assert (await env.client.post(url, json={}, headers=outsider.headers)).status_code == 404

    dry = await env.client.post(url, json={"dry_run": True}, headers=env.owner.headers)
    assert dry.status_code == 200, dry.text
    preview = dry.json()
    assert preview["dry_run"] is True and preview["artifacts_deleted"] == 2 and preview["artifacts_kept_in_use"] == 1
    assert preview["metadata_rows_pruned"]["outbox_messages"] == 1
    assert preview["metadata_rows_pruned"]["run_events"] >= 1
    async with env.session() as session:
        assert (await session.get(Artifact, old_restricted)).status != ArtifactStatus.DELETED

    applied = (await env.client.post(url, json={}, headers=env.owner.headers)).json()
    assert applied["artifacts_deleted"] == 2 and applied["artifacts_kept_in_use"] == 1
    assert applied["remaining_due"] == 0 and applied["bytes_removed"] == len(b'{"r":1}') + len(b'{"s":1}')
    async with env.session() as session:
        states = {a.id: a.status for a in (await session.execute(select(Artifact))).scalars() if a.project_id == pid}
        assert states[old_restricted] == ArtifactStatus.DELETED and states[old_sanitized] == ArtifactStatus.DELETED
        assert {states[in_use], states[young], states[mid_sanitized], states[public]} == {ArtifactStatus.PUBLISHED}
        assert (await session.get(OutboxMessage, done.id)) is None
        left = (
            await session.execute(select(func.count()).select_from(RunEvent).where(RunEvent.run_id == finished["id"]))
        ).scalar_one()
        assert left == 0
        active_events = (
            await session.execute(select(func.count()).select_from(RunEvent).where(RunEvent.run_id == active_run["id"]))
        ).scalar_one()
        assert active_events >= 1, "events of non-terminal runs are kept"
    stale = await env.client.get(link.json()["url"])
    assert stale.status_code == 404, "signed links of deleted artifacts stop working"
    runs_audited = [e for e in await _audit_ops(env, pid) if e.operation == "retention.run"]
    assert [e.metadata_sanitized["dry_run"] for e in runs_audited] == [True, False]
    assert runs_audited[-1].id == applied["audit_event_id"]

    batch_ids = [
        await _internal(env, pid, f'{{"b":{n}}}'.encode(), DataClassification.PROJECT_RESTRICTED) for n in range(3)
    ]
    await _age(env, batch_ids, 30)
    async with env.tx() as session:
        limited = await retention.run_retention(session, project_id=pid, ports=env.ports, actor=None, batch=2)
    assert limited.artifacts_deleted == 2 and limited.remaining_due == 1


@pytest.mark.req("FT-23", "T-25")
def test_retention_cli_runs_for_every_active_project(tmp_path: Path, capsys) -> None:
    home = tmp_path / "h"
    settings = Settings(home=home)
    asyncio.run(bootstrap(settings))

    async def seed() -> str:
        db = Database(settings.resolved_database_url())
        try:
            async with db.transaction() as session:
                owner = (await session.execute(select(Project.owner_id))).scalars().first()
                from bugclone_api.db.models import Principal

                principal = owner or (await session.execute(select(Principal.id))).scalars().first()
                project = Project(
                    id=new_id(),
                    slug="cli-retention",
                    name="CLI retention",
                    owner_id=principal,
                    profile=RunProfile.LOCAL_TRUSTED,
                    policy={},
                    status=ProjectStatus.ACTIVE,
                )
                session.add(project)
                await session.flush()
                return project.id
        finally:
            await db.dispose()

    project_id = asyncio.run(seed())
    assert cli_main(["retention", "--home", str(home), "--dry-run"]) == 0
    report = json.loads(capsys.readouterr().out)
    assert [r["project_id"] for r in report["projects"]] == [project_id]
    assert report["projects"][0]["dry_run"] is True and report["global"] == {}
    assert cli_main(["retention", "--home", str(home), "--project", project_id]) == 0
    applied = json.loads(capsys.readouterr().out)
    assert applied["projects"][0]["dry_run"] is False and "idempotency_records" in applied["global"]
    assert cli_main(["retention", "--home", str(home), "--project", "missing"]) == 2


# ============================================================================== structured deletion
async def _sanitizer(path: Path, media_type: str, role: ArtifactRole) -> SanitizedContent | None:
    data = await asyncio.to_thread(path.read_bytes)
    return SanitizedContent(data=data.replace(b"Ann", b"[REDACTED:name]"), media_type="text/plain", redaction_count=1)


@pytest.mark.req("FR-43", "FP-32", "T-25", "G-07")
async def test_case_deletion_removes_derived_data_and_records_a_manifest(env) -> None:
    env.ports.sanitize_content = _sanitizer
    project = await env.create_project("Structured")
    pid = project["id"]
    case = await env.create_case(pid)
    run = await env.create_run(case["id"])
    upload = await _upload(env, pid, b"Ann paid twice")
    assert upload.status_code == 201, upload.text
    raw = upload.json()
    assert raw["sanitized_artifact_id"]
    attached = await env.client.post(
        f"/api/v1/cases/{case['id']}/artifacts",
        json={"artifact_id": raw["id"], "role": "log"},
        headers=env.owner.headers,
    )
    assert attached.status_code == 201
    link = await env.client.post(
        f"/api/v1/artifacts/{raw['sanitized_artifact_id']}/download-link", headers=env.owner.headers
    )
    assert link.status_code == 200
    analyzed = await env.client.post(f"/api/v1/cases/{case['id']}/analyze", headers=env.owner.headers)
    assert analyzed.status_code == 202
    experiment = await env.client.post(
        f"/api/v1/cases/{case['id']}/experiments",
        json={"kind": "flaky_repeat", "attempts": 2, "idempotency_key": "exp"},
        headers=env.owner.headers,
    )
    assert experiment.status_code == 202
    async with env.tx() as session:
        session.add(
            Observation(
                id=new_id(),
                case_id=case["id"],
                fact_kind=FactKind.OBSERVED,
                text_sanitized="total doubled",
                confidence_class=ConfidenceClass.LIKELY,
                extractor="test",
            )
        )
        scoped = await activities.begin(
            session, scope=f"case:{case['id']}", type="analysis", logical_key="extract", worker_id="w"
        )
        await activities.complete(session, scoped.activity.id, receipt={"n": 1})
        await run_service.append_event(session, run["id"], RunEventType.STAGE_PROGRESS, payload={"p": 1})
    requested = await env.client.delete(f"/api/v1/cases/{case['id']}", headers=env.owner.headers)
    approval = requested.json()
    decided = await env.client.post(
        f"/api/v1/approvals/{approval['id']}/decide",
        json={"decision": "approve", "reviewed_scope_hash": approval["scope_hash"]},
        headers=env.owner.headers,
    )
    assert decided.status_code == 200
    async with env.tx() as session:
        result = await deletion.process_case_deletion(session, case_id=case["id"], ports=env.ports, actor=env.owner.id)
    assert result.done and result.cancelled_runs == [run["id"]]
    manifest = result.manifest("case", case["id"])
    assert manifest.stores["artifact_objects"] == 2, "raw upload and its sanitized copy"
    for store in ("observations", "experiments", "analyses", "activities", "activity_receipts", "run_events"):
        assert manifest.stores.get(store, 0) >= 1, store
    assert raw["id"] in env.store.deleted and raw["sanitized_artifact_id"] in env.store.deleted
    async with env.session() as session:
        for model, column in ((Observation, Observation.case_id), (Analysis, Analysis.case_id)):
            count = (
                await session.execute(select(func.count()).select_from(model).where(column == case["id"]))
            ).scalar_one()
            assert count == 0
        assert (
            await session.execute(select(func.count()).select_from(Experiment).where(Experiment.case_id == case["id"]))
        ).scalar_one() == 0
        assert (
            await session.execute(
                select(func.count()).select_from(Activity).where(Activity.scope == f"case:{case['id']}")
            )
        ).scalar_one() == 0
        event = (
            await session.execute(select(AuditEvent.metadata_sanitized).where(AuditEvent.operation == "case.deleted"))
        ).scalar_one()
    assert event["stores"]["observations"] == 1
    assert event["deleted_artifacts"] == 2
    assert any("search index" in note for note in event["notes"])
    stale = await env.client.get(link.json()["url"])
    assert stale.status_code == 404


@pytest.mark.req("FR-43", "FP-32", "T-25")
async def test_project_deletion_cancels_campaigns_and_removes_discovery_data(env) -> None:
    project = await env.create_project("Discovery owner")
    pid = project["id"]

    def campaign(status: CampaignStatus, key: str) -> DiscoveryCampaign:
        return DiscoveryCampaign(
            id=new_id(),
            project_id=pid,
            immutable_revision="rev-1",
            spec={},
            spec_hash="sha256:" + "0" * 64,
            profile="local",
            policy_id="default",
            status=status,
            budget={},
            seed=1,
            idempotency_key=key,
            request_hash="h",
            created_by=env.owner.id,
        )

    finished = campaign(CampaignStatus.COMPLETED, "done")
    exploring = campaign(CampaignStatus.EXPLORING, "busy")
    async with env.tx() as session:
        session.add_all([finished, exploring])
        await session.flush()
        session.add(
            CoverageSnapshot(
                id=new_id(),
                campaign_id=finished.id,
                revision="rev-1",
                profile="local",
                metric_kind="route",
                numerator=1,
                denominator=2,
                source="static",
                universe_version="1",
                unvisited=["/admin"],
                unsupported=["websocket"],
                notes=["synthetic"],
            )
        )
        session.add(
            CampaignSchedule(
                id=new_id(),
                project_id=pid,
                cron="0 3 * * *",
                spec={},
                severity_threshold="high",
                owner_id=env.owner.id,
                approval_status=ApprovalStatus.APPROVED,
            )
        )
    requested = await env.client.delete(f"/api/v1/projects/{pid}", headers=env.owner.headers)
    approval = requested.json()
    decided = await env.client.post(
        f"/api/v1/approvals/{approval['id']}/decide",
        json={"decision": "approve", "reviewed_scope_hash": approval["scope_hash"]},
        headers=env.owner.headers,
    )
    assert decided.status_code == 200
    async with env.tx() as session:
        pending = await deletion.process_project_deletion(session, project_id=pid, ports=env.ports, actor=env.owner.id)
    assert pending.done is False and "discovery campaign" in (pending.pending_reason or "")
    async with env.tx() as session:
        busy = await session.get(DiscoveryCampaign, exploring.id)
        assert busy is not None and busy.status == CampaignStatus.CANCELLING
        busy.status = CampaignStatus.CANCELLED
    async with env.tx() as session:
        result = await deletion.process_project_deletion(session, project_id=pid, ports=env.ports, actor=env.owner.id)
    assert result.done
    manifest = result.manifest("project", pid)
    assert manifest.stores["discovery_campaigns"] == 2 and manifest.stores["coverage_snapshots"] == 1
    assert manifest.stores["campaign_schedules"] == 1 and manifest.stores["memberships"] >= 1
    async with env.session() as session:
        left = (
            await session.execute(
                select(func.count()).select_from(DiscoveryCampaign).where(DiscoveryCampaign.project_id == pid)
            )
        ).scalar_one()
        status = (await session.execute(select(Project.status).where(Project.id == pid))).scalar_one()
        runs_left = (
            await session.execute(select(func.count()).select_from(Run).where(Run.project_id == pid))
        ).scalar_one()
    assert left == 0 and status == ProjectStatus.DELETED and runs_left == 0
