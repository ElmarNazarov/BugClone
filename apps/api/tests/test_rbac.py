# SPDX-License-Identifier: Apache-2.0
"""RBAC matrix, project isolation (404 non-disclosure) and denial auditing (FR-01, FR-47, T-01, TH-07)."""

from __future__ import annotations

import pytest
from sqlalchemy import select

from bugclone_api.db.models import AuditEvent
from bugclone_api.services import runs as run_service
from bugclone_domain.enums import PrincipalKind, Role, RunStatus, Scope

ROLES = [Role.OWNER, Role.DEVELOPER, Role.REVIEWER, Role.OPERATOR, Role.AGENT]

# operation -> roles that must be allowed (others must get 403; a non-member gets 404)
MATRIX: dict[str, set[Role]] = {
    "read_case": {Role.OWNER, Role.DEVELOPER, Role.REVIEWER, Role.AGENT},
    "create_case": {Role.OWNER, Role.DEVELOPER, Role.AGENT},
    "patch_case": {Role.OWNER, Role.DEVELOPER, Role.AGENT},
    "start_run": {Role.OWNER, Role.DEVELOPER, Role.AGENT},
    "read_run": {Role.OWNER, Role.DEVELOPER, Role.REVIEWER, Role.AGENT},
    "read_audit": {Role.OWNER, Role.REVIEWER},
    "patch_project": {Role.OWNER},
    "list_members": {Role.OWNER, Role.DEVELOPER, Role.REVIEWER, Role.OPERATOR, Role.AGENT},
    "delete_case": {Role.OWNER},
}


async def _perform(env, operation: str, user, project_id: str, case: dict, run: dict):
    client = env.client
    headers = user.headers
    if operation == "read_case":
        return await client.get(f"/api/v1/cases/{case['id']}", headers=headers)
    if operation == "create_case":
        return await client.post(f"/api/v1/projects/{project_id}/cases", json={"title": "t"}, headers=headers)
    if operation == "patch_case":
        return await client.patch(
            f"/api/v1/cases/{case['id']}", json={"expected_version": 999, "title": "x"}, headers=headers
        )
    if operation == "start_run":
        return await client.post(
            f"/api/v1/cases/{case['id']}/runs", json={"idempotency_key": f"k-{user.id}"}, headers=headers
        )
    if operation == "read_run":
        return await client.get(f"/api/v1/runs/{run['id']}", headers=headers)
    if operation == "read_audit":
        return await client.get(f"/api/v1/projects/{project_id}/audit", headers=headers)
    if operation == "patch_project":
        return await client.patch(
            f"/api/v1/projects/{project_id}", json={"name": "renamed"}, headers={**headers, "If-Match": '"999"'}
        )
    if operation == "list_members":
        return await client.get(f"/api/v1/projects/{project_id}/members", headers=headers)
    if operation == "delete_case":
        return await client.delete(f"/api/v1/cases/{case['id']}", headers=headers)
    raise AssertionError(operation)


@pytest.mark.req("FR-01", "T-01")
@pytest.mark.security
@pytest.mark.parametrize("operation", sorted(MATRIX))
async def test_rbac_matrix(env, code, operation: str) -> None:
    project = await env.create_project("Matrix")
    case = await env.create_case(project["id"])
    run = await env.create_run(case["id"])
    for role in ROLES:
        kind = PrincipalKind.SERVICE if role == Role.AGENT else PrincipalKind.USER
        user = await env.user(f"{role.value}-{operation}", kind=kind)
        await env.add_member(project["id"], user.id, role)
        response = await _perform(env, operation, user, project["id"], case, run)
        if role in MATRIX[operation]:
            assert response.status_code not in (401, 403, 404), (role, operation, response.text)
        else:
            assert response.status_code == 403, (role, operation, response.text)
            assert code(response) == "FORBIDDEN"


@pytest.mark.req("FR-01", "T-01", "TH-07", "FT-20")
@pytest.mark.security
async def test_cross_project_access_is_indistinguishable_from_missing(env, code) -> None:
    project_a = await env.create_project("A")
    case = await env.create_case(project_a["id"])
    run = await env.create_run(case["id"])
    outsider = await env.user("outsider")
    project_b = await env.create_project("B", user=outsider)
    assert project_b["my_role"] == "owner"

    probes = [
        ("GET", f"/api/v1/projects/{project_a['id']}"),
        ("GET", f"/api/v1/cases/{case['id']}"),
        ("GET", f"/api/v1/runs/{run['id']}"),
        ("GET", f"/api/v1/runs/{run['id']}/events"),
        ("GET", f"/api/v1/cases/{case['id']}/analysis"),
        ("POST", f"/api/v1/runs/{run['id']}/cancel"),
        ("GET", f"/api/v1/projects/{project_a['id']}/audit"),
    ]
    for method, path in probes:
        real = await env.client.request(method, path, headers=outsider.headers)
        fake_path = path.replace(project_a["id"], "01900000-0000-7000-8000-000000000000")
        fake_path = fake_path.replace(case["id"], "01900000-0000-7000-8000-000000000001")
        fake_path = fake_path.replace(run["id"], "01900000-0000-7000-8000-000000000002")
        fake = await env.client.request(method, fake_path, headers=outsider.headers)
        assert real.status_code == 404, (path, real.text)
        assert fake.status_code == 404
        assert code(real) == code(fake) == "NOT_FOUND"
        assert real.json()["error"]["message"] == fake.json()["error"]["message"]

    listing = await env.client.get("/api/v1/projects", headers=outsider.headers)
    assert [p["id"] for p in listing.json()["items"]] == [project_b["id"]]

    async with env.session() as session:
        denied = (
            (
                await session.execute(
                    select(AuditEvent.principal_id).where(
                        AuditEvent.project_id == project_a["id"], AuditEvent.outcome == "denied"
                    )
                )
            )
            .scalars()
            .all()
        )
    assert len(denied) >= len(probes)
    assert set(denied) == {outsider.id}


@pytest.mark.req("FR-47", "NFR-25")
@pytest.mark.security
async def test_token_scope_and_project_restrictions(env, code) -> None:
    project_a = await env.create_project("A")
    project_b = await env.create_project("B")
    case_a = await env.create_case(project_a["id"])
    case_b = await env.create_case(project_b["id"])
    developer = await env.user("dev-restricted", scopes=frozenset({Scope.CASE_READ}), project_ids=[project_a["id"]])
    await env.add_member(project_a["id"], developer.id, Role.DEVELOPER)
    await env.add_member(project_b["id"], developer.id, Role.DEVELOPER)

    assert (await env.client.get(f"/api/v1/cases/{case_a['id']}", headers=developer.headers)).status_code == 200
    hidden = await env.client.get(f"/api/v1/cases/{case_b['id']}", headers=developer.headers)
    assert hidden.status_code == 404
    capped = await env.client.post(
        f"/api/v1/cases/{case_a['id']}/runs", json={"idempotency_key": "x"}, headers=developer.headers
    )
    assert capped.status_code == 403
    assert code(capped) == "FORBIDDEN"
    no_projects = await env.client.post("/api/v1/projects", json={"name": "C"}, headers=developer.headers)
    assert no_projects.status_code == 403


@pytest.mark.req("FR-01", "FR-47")
@pytest.mark.security
async def test_service_principals_cannot_create_projects_or_own_them(env, code) -> None:
    service = await env.user("agent", kind=PrincipalKind.SERVICE)
    response = await env.client.post("/api/v1/projects", json={"name": "Agent project"}, headers=service.headers)
    assert response.status_code == 403
    project = await env.create_project("P")
    promote = await env.client.post(
        f"/api/v1/projects/{project['id']}/members",
        json={"principal_id": service.id, "role": "owner"},
        headers=env.owner.headers,
    )
    assert promote.status_code == 403
    assert code(promote) == "POLICY_DENIED"


@pytest.mark.req("FR-01", "T-01", "FT-20")
@pytest.mark.security
async def test_operator_system_role_only_grants_worker_admin(env) -> None:
    operator = await env.user("ops", system_roles=["operator"])
    assert (await env.client.get("/api/v1/admin/workers", headers=operator.headers)).status_code == 200
    project = await env.create_project("P")
    assert (await env.client.get(f"/api/v1/projects/{project['id']}", headers=operator.headers)).status_code == 404
    plain = await env.user("plain")
    assert (await env.client.get("/api/v1/admin/workers", headers=plain.headers)).status_code == 403


@pytest.mark.req("FR-39", "T-01")
async def test_terminal_run_cannot_be_cancelled_via_api(env, code) -> None:
    project = await env.create_project("P")
    case = await env.create_case(project["id"])
    run = await env.create_run(case["id"])
    async with env.tx() as session:
        await run_service.transition(session, run["id"], RunStatus.FAILED, reason="test")
    response = await env.client.post(f"/api/v1/runs/{run['id']}/cancel", headers=env.owner.headers)
    assert response.status_code == 409
    assert code(response) == "CONFLICT"

    other = await env.create_run(case["id"], key="run-2")
    first = await env.client.post(f"/api/v1/runs/{other['id']}/cancel", headers=env.owner.headers)
    again = await env.client.post(f"/api/v1/runs/{other['id']}/cancel", headers=env.owner.headers)
    assert first.status_code == again.status_code == 200
    assert again.json()["status"] == "CANCELLED"
