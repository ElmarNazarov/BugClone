# SPDX-License-Identifier: Apache-2.0
"""Uploads (limits, validation, dedup, quarantine) and short-lived signed downloads (FR-03/04/05, NFR-25)."""

from __future__ import annotations

import hashlib
import time
from urllib.parse import parse_qs, urlparse

import pytest
from sqlalchemy import select

from bugclone_api.db.models import OutboxMessage
from bugclone_api.signing import sign_download
from bugclone_domain.enums import Role, Scope

from .conftest import PNG_BYTES, make_ports


async def _upload(env, project_id: str, content: bytes, *, role: str = "screenshot", user=None, name="shot.png"):
    return await env.client.post(
        f"/api/v1/projects/{project_id}/artifacts",
        files={"file": (name, content, "image/png")},
        data={"role": role},
        headers=(user or env.owner).headers,
    )


@pytest.mark.req("FR-03", "FR-04")
async def test_upload_records_provenance_and_deduplicates(env) -> None:
    project = await env.create_project()
    first = await _upload(env, project["id"], PNG_BYTES)
    assert first.status_code == 201, first.text
    body = first.json()
    assert body["sha256"] == hashlib.sha256(PNG_BYTES).hexdigest()
    assert body["bytes"] == len(PNG_BYTES)
    assert body["media_type"] == "image/png"
    assert body["status"] == "VALIDATED"
    assert body["classification"] == "PROJECT_RESTRICTED"
    assert body["role"] == "screenshot"
    assert first.headers["location"] == f"/api/v1/artifacts/{body['id']}"
    again = await _upload(env, project["id"], PNG_BYTES)
    assert again.status_code == 200
    assert again.json()["id"] == body["id"]
    other_project = await env.create_project("Other")
    separate = await _upload(env, other_project["id"], PNG_BYTES)
    assert separate.status_code == 201 and separate.json()["id"] != body["id"]


@pytest.mark.req("FR-03", "T-02")
@pytest.mark.security
async def test_invalid_uploads_are_rejected_with_typed_errors(env, code) -> None:
    project = await env.create_project()
    wrong_mime = await _upload(env, project["id"], b"%PDF-1.7 not an image", name="shot.png")
    assert wrong_mime.status_code == 415
    assert code(wrong_mime) == "UNSUPPORTED_MEDIA"
    bad_role = await _upload(env, project["id"], PNG_BYTES, role="not-a-role")
    assert bad_role.status_code == 422
    reserved = await _upload(env, project["id"], PNG_BYTES, role="capsule")
    assert reserved.status_code == 422
    empty = await _upload(env, project["id"], b"", role="log")
    assert empty.status_code == 422
    not_multipart = await env.client.post(
        f"/api/v1/projects/{project['id']}/artifacts", content=PNG_BYTES, headers=env.owner.headers
    )
    assert not_multipart.status_code == 415
    two_files = await env.client.post(
        f"/api/v1/projects/{project['id']}/artifacts",
        files=[("file", ("a.png", PNG_BYTES, "image/png")), ("file", ("b.png", PNG_BYTES, "image/png"))],
        data={"role": "screenshot"},
        headers=env.owner.headers,
    )
    assert two_files.status_code == 400
    assert code(two_files) == "INVALID_REQUEST"


@pytest.mark.req("FR-03", "NFR-08", "T-02")
@pytest.mark.security
async def test_upload_size_limit_is_enforced_while_streaming(make_env, code) -> None:
    async with make_env(max_upload_mib=1) as env:
        project = await env.create_project()
        oversized = PNG_BYTES + b"\x00" * (1024 * 1024)
        response = await _upload(env, project["id"], oversized)
        assert response.status_code == 413
        assert code(response) == "PAYLOAD_TOO_LARGE"
        assert list(env.settings.tmp_dir.glob("*")) == []
        assert env.store.objects == {}


@pytest.mark.req("FR-05", "T-10")
@pytest.mark.security
async def test_secret_canary_upload_is_blocked_for_external_use(env) -> None:
    project = await env.create_project()
    response = await _upload(env, project["id"], b"aws_key=AKIAABCDEFGHIJKLMNOP\n", role="log", name="app.log")
    assert response.status_code == 201
    scan = response.json()["scan"]
    assert scan["blocked_external"] is True
    assert scan["findings_count"] == 1
    assert "AKIAABCDEFGHIJKLMNOP" not in response.text


@pytest.mark.req("FR-03", "FR-46")
async def test_without_validator_uploads_stay_quarantined(make_env, code) -> None:
    async with make_env(ports=make_ports(validator=False)) as env:
        project = await env.create_project()
        response = await _upload(env, project["id"], PNG_BYTES)
        assert response.status_code == 202
        assert response.json()["status"] == "QUARANTINED"
        async with env.session() as session:
            jobs = (
                (
                    await session.execute(
                        select(OutboxMessage.event_type).where(OutboxMessage.aggregate_id == response.json()["id"])
                    )
                )
                .scalars()
                .all()
            )
        assert jobs == ["artifact.validate"]
        link = await env.client.post(
            f"/api/v1/artifacts/{response.json()['id']}/download-link", headers=env.owner.headers
        )
        assert link.status_code == 409
        assert code(link) == "CONFLICT"


@pytest.mark.req("FR-46")
async def test_without_artifact_store_uploads_are_unavailable(make_env, code) -> None:
    async with make_env(ports=make_ports(store=False)) as env:
        project = await env.create_project()
        response = await _upload(env, project["id"], PNG_BYTES)
        assert response.status_code == 503
        assert code(response) == "BACKEND_UNAVAILABLE"
        assert "remediation" in response.json()["error"]["details"]


@pytest.mark.req("NFR-25", "T-23")
@pytest.mark.security
async def test_restricted_content_needs_restricted_read(env, code) -> None:
    project = await env.create_project()
    artifact = (await _upload(env, project["id"], PNG_BYTES)).json()
    developer = await env.user("dev")
    await env.add_member(project["id"], developer.id, Role.DEVELOPER)
    metadata = await env.client.get(f"/api/v1/artifacts/{artifact['id']}", headers=developer.headers)
    assert metadata.status_code == 200
    denied = await env.client.post(f"/api/v1/artifacts/{artifact['id']}/download-link", headers=developer.headers)
    assert denied.status_code == 403
    assert code(denied) == "FORBIDDEN"


@pytest.mark.req("NFR-25", "T-25", "T-01")
@pytest.mark.security
async def test_signed_download_link_lifecycle(env, code) -> None:
    project = await env.create_project()
    artifact = (await _upload(env, project["id"], PNG_BYTES)).json()
    reviewer = await env.user("reviewer", scopes=frozenset(Scope))
    await env.add_member(project["id"], reviewer.id, Role.OWNER)

    link = await env.client.post(f"/api/v1/artifacts/{artifact['id']}/download-link", headers=reviewer.headers)
    assert link.status_code == 200
    assert link.json()["url"].startswith(f"/api/v1/artifacts/{artifact['id']}/download?token=")
    url = urlparse(link.json()["url"])
    token = parse_qs(url.query)["token"][0]
    download = await env.client.get(url.path, params={"token": token})
    assert download.status_code == 200
    assert download.content == PNG_BYTES
    assert download.headers["content-disposition"].startswith("attachment;")
    assert "sandbox" in download.headers["content-security-policy"]

    tampered = token[:-4] + ("AAAA" if not token.endswith("AAAA") else "BBBB")
    assert (await env.client.get(url.path, params={"token": tampered})).status_code == 403

    other = (await _upload(env, project["id"], PNG_BYTES + b"1")).json()
    wrong_artifact = await env.client.get(f"/api/v1/artifacts/{other['id']}/download", params={"token": token})
    assert wrong_artifact.status_code == 403

    expired, _ = sign_download(
        env.state.signing_key,
        artifact_id=artifact["id"],
        project_id=project["id"],
        principal_id=reviewer.id,
        credential_id=None,
        ttl_s=1,
        now=time.time() - 600,
    )
    expired_response = await env.client.get(url.path, params={"token": expired})
    assert expired_response.status_code == 403
    assert "expired" in expired_response.json()["error"]["message"]

    tokens = (await env.client.get("/api/v1/tokens", headers=reviewer.headers)).json()["items"]
    revoked = await env.client.delete(f"/api/v1/tokens/{tokens[0]['id']}", headers=reviewer.headers)
    assert revoked.status_code == 200
    after_revocation = await env.client.get(url.path, params={"token": token})
    assert after_revocation.status_code == 403
    assert code(after_revocation) == "FORBIDDEN"


@pytest.mark.req("NFR-25", "T-01")
@pytest.mark.security
async def test_download_link_is_dead_after_membership_removal(env) -> None:
    project = await env.create_project()
    artifact = (await _upload(env, project["id"], PNG_BYTES)).json()
    member = await env.user("member")
    await env.add_member(project["id"], member.id, Role.OWNER)
    link = (await env.client.post(f"/api/v1/artifacts/{artifact['id']}/download-link", headers=member.headers)).json()
    removed = await env.client.delete(
        f"/api/v1/projects/{project['id']}/members/{member.id}", headers=env.owner.headers
    )
    assert removed.status_code == 204
    url = urlparse(link["url"])
    response = await env.client.get(url.path, params=parse_qs(url.query))
    assert response.status_code in (403, 404)


@pytest.mark.req("FR-03", "FR-04")
async def test_concurrent_uploads_of_the_same_content_share_one_artifact(env) -> None:
    """Regression (BugCloneBench order-overshipment--base and --report-terse): cases of one app
    upload the same log at the same moment. Both requests found no duplicate, the second insert hit
    the (project, sha256, classification) constraint and the client got 409 CONFLICT."""
    import asyncio

    project = await env.create_project()
    content = b"2026-04-17T10:00:00Z ship order: shipped 18 of 15 (synthetic log line)\n"
    responses = await asyncio.gather(
        *(_upload(env, project["id"], content, role="log", name=f"app-{i}.log") for i in range(4))
    )
    assert all(r.status_code in (200, 201) for r in responses), [r.text for r in responses]
    assert len({r.json()["id"] for r in responses}) == 1
