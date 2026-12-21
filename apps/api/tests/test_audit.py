# SPDX-License-Identifier: Apache-2.0
"""Append-only, hash-chained audit log and verified exports (FR-43, TH-11, TH-13)."""

from __future__ import annotations

import json

import pytest
from sqlalchemy import select, text
from sqlalchemy.exc import DBAPIError

from bugclone_api.db.models import AuditEvent
from bugclone_api.services import audit
from bugclone_domain.errors import BugCloneError


async def _project_with_history(env) -> dict:
    project = await env.create_project("Audited")
    for title in ("one", "two", "three"):
        await env.create_case(project["id"], title=title)
    return project


@pytest.mark.req("FR-43")
@pytest.mark.security
async def test_audit_log_lists_project_events_newest_first(env) -> None:
    project = await _project_with_history(env)
    response = await env.client.get(
        f"/api/v1/projects/{project['id']}/audit", params={"limit": 2}, headers=env.owner.headers
    )
    assert response.status_code == 200
    page = response.json()
    assert [e["operation"] for e in page["items"]] == ["case.create", "case.create"]
    assert page["next_cursor"]
    rest = await env.client.get(
        f"/api/v1/projects/{project['id']}/audit",
        params={"limit": 10, "cursor": page["next_cursor"]},
        headers=env.owner.headers,
    )
    operations = [e["operation"] for e in rest.json()["items"]]
    assert operations == ["case.create", "project.create"]
    assert rest.json()["next_cursor"] is None


@pytest.mark.req("FR-43", "TH-11")
@pytest.mark.security
async def test_audit_events_are_append_only(env) -> None:
    project = await _project_with_history(env)
    async with env.tx() as session:
        event = (
            await session.execute(select(AuditEvent).where(AuditEvent.project_id == project["id"]).limit(1))
        ).scalar_one()
        event.operation = "forged"
        with pytest.raises(BugCloneError):
            await session.flush()
        await session.rollback()
    with pytest.raises(DBAPIError):
        async with env.state.db.engine.begin() as conn:
            await conn.execute(text("UPDATE audit_events SET outcome = 'denied'"))
    with pytest.raises(DBAPIError):
        async with env.state.db.engine.begin() as conn:
            await conn.execute(text("DELETE FROM audit_events"))
    async with env.session() as session:
        assert (await audit.verify_chain(session, project["id"])).ok


@pytest.mark.req("FR-43", "TH-11")
@pytest.mark.security
async def test_hash_chain_detects_tampering_and_deletion(env) -> None:
    project = await _project_with_history(env)
    async with env.session() as session:
        intact = await audit.verify_chain(session, project["id"])
    assert intact.ok and intact.checked == 4

    async with env.state.db.engine.begin() as conn:
        await conn.execute(text("DROP TRIGGER trg_audit_events_no_update"))
        await conn.execute(text("DROP TRIGGER trg_audit_events_no_delete"))
        await conn.execute(
            text("UPDATE audit_events SET outcome = 'denied' WHERE chain_id = :c AND seq = 2"), {"c": project["id"]}
        )
    async with env.session() as session:
        edited = await audit.verify_chain(session, project["id"])
    assert not edited.ok
    assert edited.first_broken_seq == 2 and edited.reason == "hash mismatch"

    export = await env.client.post(
        f"/api/v1/projects/{project['id']}/audit-exports", json={}, headers=env.owner.headers
    )
    assert export.status_code == 201
    assert export.json()["chain_verified"] is False

    async with env.state.db.engine.begin() as conn:
        await conn.execute(
            text("UPDATE audit_events SET outcome = 'allowed' WHERE chain_id = :c AND seq = 2"), {"c": project["id"]}
        )
        await conn.execute(text("DELETE FROM audit_events WHERE chain_id = :c AND seq = 3"), {"c": project["id"]})
    async with env.session() as session:
        deleted = await audit.verify_chain(session, project["id"])
    assert not deleted.ok and deleted.reason == "sequence gap" and deleted.first_broken_seq == 3


@pytest.mark.req("FR-43", "TH-13", "T-10")
@pytest.mark.security
async def test_audit_metadata_never_stores_secrets(env) -> None:
    canary = "bct_CANARY0123456789abcdefghijklmnopqrstuvwxyz"
    async with env.tx() as session:
        event = await audit.record(
            session,
            operation="token.test",
            metadata={"token": canary, "authorization": f"Bearer {canary}", "artifact_id": "a1", "note": canary},
        )
        stored = dict(event.metadata_sanitized)
    assert canary not in json.dumps(stored)
    assert stored["artifact_id"] == "a1"


@pytest.mark.req("FR-43", "FR-44")
async def test_verified_audit_export_is_stored_as_artifact(env) -> None:
    project = await _project_with_history(env)
    response = await env.client.post(
        f"/api/v1/projects/{project['id']}/audit-exports", json={}, headers=env.owner.headers
    )
    assert response.status_code == 201, response.text
    body = response.json()
    assert body["chain_verified"] is True and body["event_count"] == 4 and body["status"] == "COMPLETED"
    artifact = await env.client.get(f"/api/v1/artifacts/{body['artifact_id']}", headers=env.owner.headers)
    assert artifact.status_code == 200
    assert artifact.json()["media_type"] == "application/x-ndjson"
    stored = next(data for ref, data in env.store.objects.values() if ref.media_type == "application/x-ndjson")
    lines = stored.decode("utf-8").splitlines()
    header = json.loads(lines[0])
    assert header["chain_verified"] is True and header["event_count"] == 4
    assert [json.loads(line)["seq"] for line in lines[1:]] == [1, 2, 3, 4]
