# SPDX-License-Identifier: Apache-2.0
"""Project-wide listings for the web UI: approvals (effective status), artifacts and runs (paged)."""

from __future__ import annotations

from datetime import timedelta

import pytest
from sqlalchemy import update

from bugclone_api.db.models import Approval
from bugclone_api.services._common import utcnow
from bugclone_domain.enums import Role, Scope

from .conftest import PNG_BYTES


async def _upload(env, project_id: str, content: bytes, role: str = "screenshot"):
    response = await env.client.post(
        f"/api/v1/projects/{project_id}/artifacts",
        files={"file": ("a.png", content, "image/png")},
        data={"role": role},
        headers=env.owner.headers,
    )
    assert response.status_code in (200, 201), response.text
    return response.json()


@pytest.mark.req("FR-39", "FR-31")
async def test_project_approvals_filter_by_effective_status(env, code) -> None:
    project = await env.create_project()
    case_a = await env.create_case(project["id"])
    case_b = await env.create_case(project["id"], title="Second")
    first = await env.client.delete(f"/api/v1/cases/{case_a['id']}", headers=env.owner.headers)
    second = await env.client.delete(f"/api/v1/cases/{case_b['id']}", headers=env.owner.headers)
    assert first.status_code == second.status_code == 202
    async with env.tx() as session:
        await session.execute(
            update(Approval).where(Approval.id == first.json()["id"]).values(expires_at=utcnow() - timedelta(seconds=1))
        )
    base = f"/api/v1/projects/{project['id']}/approvals"
    everything = await env.client.get(base, headers=env.owner.headers)
    assert everything.status_code == 200
    assert {a["id"] for a in everything.json()["items"]} == {first.json()["id"], second.json()["id"]}
    pending = (await env.client.get(base, params={"status": "PENDING"}, headers=env.owner.headers)).json()
    assert [a["id"] for a in pending["items"]] == [second.json()["id"]]
    expired = (await env.client.get(base, params={"status": "EXPIRED"}, headers=env.owner.headers)).json()
    assert [a["id"] for a in expired["items"]] == [first.json()["id"]]
    assert expired["items"][0]["status"] == "EXPIRED"
    typed = await env.client.get(base, params={"approval_type": "DELETE_PROJECT"}, headers=env.owner.headers)
    assert typed.json()["items"] == []
    paged = (await env.client.get(base, params={"limit": 1}, headers=env.owner.headers)).json()
    assert len(paged["items"]) == 1 and paged["next_cursor"]
    rest = await env.client.get(base, params={"limit": 1, "cursor": paged["next_cursor"]}, headers=env.owner.headers)
    assert len(rest.json()["items"]) == 1 and rest.json()["items"][0]["id"] != paged["items"][0]["id"]
    invalid = await env.client.get(base, params={"status": "MAYBE"}, headers=env.owner.headers)
    assert invalid.status_code == 422 and code(invalid) == "VALIDATION_FAILED"


@pytest.mark.req("FR-04", "NFR-25")
async def test_project_artifacts_are_paged_and_filtered(env) -> None:
    project = await env.create_project()
    shot = await _upload(env, project["id"], PNG_BYTES)
    log = await _upload(env, project["id"], b"line one\n", role="log")
    base = f"/api/v1/projects/{project['id']}/artifacts"
    listed = (await env.client.get(base, headers=env.owner.headers)).json()
    assert [a["id"] for a in listed["items"]] == [log["id"], shot["id"]]
    only_logs = (await env.client.get(base, params={"role": "log"}, headers=env.owner.headers)).json()
    assert [a["id"] for a in only_logs["items"]] == [log["id"]]
    restricted = await env.client.get(base, params={"classification": "PROJECT_SANITIZED"}, headers=env.owner.headers)
    assert restricted.json()["items"] == []
    page = (await env.client.get(base, params={"limit": 1}, headers=env.owner.headers)).json()
    assert len(page["items"]) == 1 and page["next_cursor"]


@pytest.mark.req("FR-12", "FR-31")
async def test_project_runs_filter_by_status(env) -> None:
    project = await env.create_project()
    case = await env.create_case(project["id"])
    run = await env.create_run(case["id"], "k-1")
    cancelled = await env.create_run(case["id"], "k-2")
    response = await env.client.post(f"/api/v1/runs/{cancelled['id']}/cancel", headers=env.owner.headers)
    assert response.status_code == 200
    base = f"/api/v1/projects/{project['id']}/runs"
    listed = (await env.client.get(base, headers=env.owner.headers)).json()
    assert {r["id"] for r in listed["items"]} == {run["id"], cancelled["id"]}
    queued = (await env.client.get(base, params={"status": "QUEUED"}, headers=env.owner.headers)).json()
    assert [r["id"] for r in queued["items"]] == [run["id"]]
    by_kind = (await env.client.get(base, params={"kind": "replay"}, headers=env.owner.headers)).json()
    assert by_kind["items"] == []


@pytest.mark.req("NFR-15", "T-01")
@pytest.mark.security
async def test_project_lists_enforce_membership_and_scopes(env, code) -> None:
    project = await env.create_project()
    outsider = await env.user("outsider")
    for path in ("approvals", "artifacts", "runs"):
        response = await env.client.get(f"/api/v1/projects/{project['id']}/{path}", headers=outsider.headers)
        assert response.status_code == 404, path
        assert code(response) == "NOT_FOUND"
    narrow = await env.user("narrow", scopes=frozenset({Scope.CASE_READ}))
    await env.add_member(project["id"], narrow.id, Role.DEVELOPER)
    denied = await env.client.get(f"/api/v1/projects/{project['id']}/artifacts", headers=narrow.headers)
    assert denied.status_code == 403 and code(denied) == "FORBIDDEN"
    denied_runs = await env.client.get(f"/api/v1/projects/{project['id']}/runs", headers=narrow.headers)
    assert denied_runs.status_code == 403
    allowed = await env.client.get(f"/api/v1/projects/{project['id']}/approvals", headers=narrow.headers)
    assert allowed.status_code == 200
