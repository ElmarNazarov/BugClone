# SPDX-License-Identifier: Apache-2.0
"""Projects (pagination, If-Match), memberships, tokens (expiry, revocation) and cases (FR-01, FR-02, FR-47)."""

from __future__ import annotations

from datetime import timedelta

import pytest
from sqlalchemy import select

from bugclone_api.db.models import ServiceToken
from bugclone_domain.enums import PrincipalKind, Role


@pytest.mark.req("FR-01", "NFR-02")
async def test_project_listing_uses_cursor_pagination(env, code) -> None:
    created = [await env.create_project(f"P{i}") for i in range(5)]
    seen: list[str] = []
    cursor = None
    while True:
        params = {"limit": 2, **({"cursor": cursor} if cursor else {})}
        page = (await env.client.get("/api/v1/projects", params=params, headers=env.owner.headers)).json()
        assert len(page["items"]) <= 2
        seen.extend(p["id"] for p in page["items"])
        cursor = page["next_cursor"]
        if not cursor:
            break
    assert sorted(seen) == sorted(p["id"] for p in created)
    assert len(seen) == len(set(seen))
    bad_cursor = await env.client.get("/api/v1/projects", params={"cursor": "%%%"}, headers=env.owner.headers)
    assert bad_cursor.status_code == 400
    assert code(bad_cursor) == "INVALID_REQUEST"
    too_big = await env.client.get("/api/v1/projects", params={"limit": 1000}, headers=env.owner.headers)
    assert too_big.status_code == 422


@pytest.mark.req("FR-01", "NFR-21")
async def test_project_patch_requires_matching_if_match(env, code) -> None:
    project = await env.create_project("Versioned")
    current = await env.client.get(f"/api/v1/projects/{project['id']}", headers=env.owner.headers)
    etag = current.headers["etag"]
    missing = await env.client.patch(
        f"/api/v1/projects/{project['id']}", json={"name": "New"}, headers=env.owner.headers
    )
    assert missing.status_code == 400
    updated = await env.client.patch(
        f"/api/v1/projects/{project['id']}", json={"name": "New"}, headers={**env.owner.headers, "If-Match": etag}
    )
    assert updated.status_code == 200
    assert updated.json()["name"] == "New"
    assert updated.headers["etag"] != etag
    stale = await env.client.patch(
        f"/api/v1/projects/{project['id']}", json={"name": "Old"}, headers={**env.owner.headers, "If-Match": etag}
    )
    assert stale.status_code == 409
    assert code(stale) == "VERSION_CONFLICT"
    policy = updated.json()["policy"]
    policy["max_concurrent_runs"] = 1
    with_policy = await env.client.patch(
        f"/api/v1/projects/{project['id']}",
        json={"policy": policy},
        headers={**env.owner.headers, "If-Match": updated.headers["etag"]},
    )
    assert with_policy.status_code == 200
    assert with_policy.json()["policy_version"] == project["policy_version"] + 1


@pytest.mark.req("FR-01")
async def test_membership_management_keeps_an_owner(env, code) -> None:
    project = await env.create_project("Team")
    dev = await env.user("dev")
    added = await env.client.post(
        f"/api/v1/projects/{project['id']}/members",
        json={"principal_id": dev.id, "role": "developer"},
        headers=env.owner.headers,
    )
    assert added.status_code == 201
    assert added.json()["role"] == "developer"
    members = await env.client.get(f"/api/v1/projects/{project['id']}/members", headers=dev.headers)
    assert {m["principal_id"] for m in members.json()["items"]} == {env.owner.id, dev.id}
    last_owner = await env.client.delete(
        f"/api/v1/projects/{project['id']}/members/{env.owner.id}", headers=env.owner.headers
    )
    assert last_owner.status_code == 409
    unknown = await env.client.post(
        f"/api/v1/projects/{project['id']}/members",
        json={"principal_id": "01900000-0000-7000-8000-00000000dead", "role": "developer"},
        headers=env.owner.headers,
    )
    assert unknown.status_code == 404


@pytest.mark.req("FR-47", "NFR-25")
@pytest.mark.security
async def test_service_token_lifecycle(env, code) -> None:
    project = await env.create_project("Tokens")
    created = await env.client.post(
        "/api/v1/tokens",
        json={"name": "ci", "kind": "service", "scopes": ["case:read", "run:read"], "project_ids": [project["id"]]},
        headers=env.owner.headers,
    )
    assert created.status_code == 201, created.text
    body = created.json()
    plaintext = body["token"]
    assert plaintext.startswith("bct_")
    headers = {"Authorization": f"Bearer {plaintext}"}
    me = await env.client.get("/api/v1/me", headers=headers)
    assert me.status_code == 200
    assert me.json()["kind"] == "service"
    assert sorted(me.json()["token_scopes"]) == ["case:read", "run:read"]

    listed = (await env.client.get("/api/v1/tokens", headers=env.owner.headers)).json()["items"]
    assert all(t.get("token") in (None, "") for t in listed)
    async with env.session() as session:
        stored = (
            await session.execute(select(ServiceToken.token_digest).where(ServiceToken.id == body["id"]))
        ).scalar_one()
    assert plaintext not in stored and len(stored) == 64

    revoked = await env.client.delete(f"/api/v1/tokens/{body['id']}", headers=env.owner.headers)
    assert revoked.status_code == 200
    after = await env.client.get("/api/v1/me", headers=headers)
    assert after.status_code == 401
    assert code(after) == "UNAUTHENTICATED"

    team_lead = await env.user("lead")
    await env.add_member(project["id"], team_lead.id, Role.OWNER)
    unrestricted = await env.client.post(
        "/api/v1/tokens", json={"name": "wide", "kind": "service"}, headers=team_lead.headers
    )
    assert unrestricted.status_code == 422
    stranger = await env.user("stranger")
    foreign = await env.client.post(
        "/api/v1/tokens",
        json={"name": "steal", "kind": "service", "project_ids": [project["id"]]},
        headers=stranger.headers,
    )
    assert foreign.status_code == 404
    owner_service = await env.client.post(
        "/api/v1/tokens",
        json={"name": "own", "kind": "service", "role": "owner", "project_ids": [project["id"]]},
        headers=env.owner.headers,
    )
    assert owner_service.status_code == 403


@pytest.mark.req("FR-47", "NFR-25")
@pytest.mark.security
async def test_expired_and_unknown_tokens_are_rejected(env, code) -> None:
    expired = await env.user("expired", expires_in=timedelta(seconds=-1))
    response = await env.client.get("/api/v1/me", headers=expired.headers)
    assert response.status_code == 401
    unknown = await env.client.get("/api/v1/me", headers={"Authorization": "Bearer bct_" + "x" * 43})
    assert unknown.status_code == 401
    malformed = await env.client.get("/api/v1/me", headers={"Authorization": "Basic Zm9vOmJhcg=="})
    assert malformed.status_code == 401
    assert code(malformed) == "UNAUTHENTICATED"


@pytest.mark.req("FR-47", "TH-15")
@pytest.mark.security
async def test_bootstrap_token_is_loopback_only(env) -> None:
    import httpx

    remote = httpx.ASGITransport(app=env.app, client=("203.0.113.7", 40000))
    async with httpx.AsyncClient(transport=remote, base_url="http://testserver") as client:
        response = await client.get("/api/v1/me", headers=env.owner.headers)
    assert response.status_code == 401
    local = await env.client.get("/api/v1/me", headers=env.owner.headers)
    assert local.status_code == 200
    assert local.json()["is_bootstrap_admin"] is True


@pytest.mark.req("FR-02", "FR-05")
async def test_case_create_patch_and_idempotency(env, code) -> None:
    project = await env.create_project("Cases")
    body = {"title": "Total is wrong", "description": "key AKIAABCDEFGHIJKLMNOP leaked", "idempotency_key": "c-1"}
    first = await env.client.post(f"/api/v1/projects/{project['id']}/cases", json=body, headers=env.owner.headers)
    assert first.status_code == 201, first.text
    case = first.json()
    assert "AKIAABCDEFGHIJKLMNOP" not in (case.get("description") or "")
    again = await env.client.post(f"/api/v1/projects/{project['id']}/cases", json=body, headers=env.owner.headers)
    assert again.status_code == 200 and again.json()["id"] == case["id"]
    conflict = await env.client.post(
        f"/api/v1/projects/{project['id']}/cases", json={**body, "title": "Other"}, headers=env.owner.headers
    )
    assert conflict.status_code == 409
    assert code(conflict) == "IDEMPOTENCY_CONFLICT"

    patched = await env.client.patch(
        f"/api/v1/cases/{case['id']}",
        json={"expected_version": case["version"], "title": "Totals differ"},
        headers=env.owner.headers,
    )
    assert patched.status_code == 200
    assert patched.json()["title"] == "Totals differ"
    stale = await env.client.patch(
        f"/api/v1/cases/{case['id']}",
        json={"expected_version": case["version"], "title": "x"},
        headers=env.owner.headers,
    )
    assert stale.status_code == 409
    assert code(stale) == "VERSION_CONFLICT"

    listing = await env.client.get(
        f"/api/v1/projects/{project['id']}/cases", params={"state": "DRAFT"}, headers=env.owner.headers
    )
    assert [c["id"] for c in listing.json()["items"]] == [case["id"]]


@pytest.mark.req("FR-03", "FR-04")
async def test_attach_artifact_to_case(env, code) -> None:
    from .conftest import PNG_BYTES

    project = await env.create_project("Attach")
    case = await env.create_case(project["id"])
    artifact = (
        await env.client.post(
            f"/api/v1/projects/{project['id']}/artifacts",
            files={"file": ("s.png", PNG_BYTES, "image/png")},
            data={"role": "screenshot"},
            headers=env.owner.headers,
        )
    ).json()
    attached = await env.client.post(
        f"/api/v1/cases/{case['id']}/artifacts",
        json={"artifact_id": artifact["id"], "role": "screenshot"},
        headers=env.owner.headers,
    )
    assert attached.status_code in (200, 201), attached.text
    listed = await env.client.get(f"/api/v1/cases/{case['id']}/artifacts", headers=env.owner.headers)
    assert [a["artifact"]["id"] for a in listed.json()["items"]] == [artifact["id"]]
    other = await env.create_project("Other")
    foreign = (
        await env.client.post(
            f"/api/v1/projects/{other['id']}/artifacts",
            files={"file": ("s.png", PNG_BYTES + b"x", "image/png")},
            data={"role": "screenshot"},
            headers=env.owner.headers,
        )
    ).json()
    cross = await env.client.post(
        f"/api/v1/cases/{case['id']}/artifacts",
        json={"artifact_id": foreign["id"], "role": "screenshot"},
        headers=env.owner.headers,
    )
    assert cross.status_code == 404


@pytest.mark.req("FR-01", "FR-47")
async def test_service_principal_kind_is_reported(env) -> None:
    agent = await env.user("agent", kind=PrincipalKind.SERVICE)
    project = await env.create_project("Agents")
    await env.add_member(project["id"], agent.id, Role.AGENT)
    me = (await env.client.get("/api/v1/me", headers=agent.headers)).json()
    assert me["kind"] == "service"
    assert me["project_roles"] == {project["id"]: "agent"}
