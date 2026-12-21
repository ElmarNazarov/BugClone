# SPDX-License-Identifier: Apache-2.0
"""Server-side ``status`` / ``approval_type`` filters on the case and project approval lists: pages stay
full under a filter, cursors resume exactly after the last item, RBAC matches the other approval reads
(contracts 0.11 route table). Synthetic data only."""

from __future__ import annotations

from datetime import timedelta
from typing import Any

import pytest
from sqlalchemy import update

from bugclone_api.db.models import Approval
from bugclone_api.services import approvals as approval_service
from bugclone_api.services._common import utcnow
from bugclone_domain.enums import ApprovalStatus, ApprovalType, Role, Scope
from bugclone_domain.models.approvals import ApprovalScope


def _scope(
    project_id: str, case_id: str | None, kind: ApprovalType, n: int, run_id: str | None = None
) -> ApprovalScope:
    return ApprovalScope(
        approval_type=kind,
        project_id=project_id,
        case_id=case_id,
        run_id=run_id,
        spec_hash=f"sha256:{n:064x}",
        action=f"{kind.value.lower()}-{n}",
        materials=[f"material-{n}"],
        destinations=[f"destination-{n}"],
    )


async def _seed(env: Any) -> dict[str, Any]:
    """A case with 9 approvals of 3 types and 4 effective statuses, one on a run of the case, plus a
    second case and a project-level approval that the case list must not show."""
    project = await env.create_project("Approval filters")
    case = await env.create_case(project["id"])
    other = await env.create_case(project["id"], title="Other case")
    run = await env.create_run(case["id"], "filters-run")
    plan = [
        (ApprovalType.EXPORT_CAPSULE, ApprovalStatus.PENDING),
        (ApprovalType.EXPORT_CAPSULE, ApprovalStatus.PENDING),
        (ApprovalType.EXPORT_CAPSULE, ApprovalStatus.APPROVED),
        (ApprovalType.EXPORT_CAPSULE, ApprovalStatus.EXPIRED),
        (ApprovalType.PUBLISH_ISSUE, ApprovalStatus.PENDING),
        (ApprovalType.PUBLISH_ISSUE, ApprovalStatus.REJECTED),
        (ApprovalType.PUBLISH_ISSUE, ApprovalStatus.EXPIRED),
        (ApprovalType.LAUNCH_PLAN, ApprovalStatus.PENDING),
        (ApprovalType.LAUNCH_PLAN, ApprovalStatus.APPROVED),
    ]
    rows: list[tuple[str, ApprovalType, ApprovalStatus]] = []
    async with env.tx() as session:
        for n, (kind, status) in enumerate(plan):
            on_run = kind == ApprovalType.LAUNCH_PLAN
            approval = await approval_service.request(
                session,
                scope=_scope(project["id"], None if on_run else case["id"], kind, n, run["id"] if on_run else None),
                requested_by=env.owner.id,
            )
            values: dict[str, Any] = {}
            if status == ApprovalStatus.EXPIRED:
                values["expires_at"] = utcnow() - timedelta(seconds=5)  # stored PENDING, effectively EXPIRED
            elif status != ApprovalStatus.PENDING:
                values["status"] = status
            if values:
                await session.execute(update(Approval).where(Approval.id == approval.id).values(**values))
            rows.append((approval.id, kind, status))
        foreign = await approval_service.request(
            session,
            scope=_scope(project["id"], other["id"], ApprovalType.EXPORT_CAPSULE, 90),
            requested_by=env.owner.id,
        )
        project_level = await approval_service.request(
            session, scope=_scope(project["id"], None, ApprovalType.EXPORT_CAPSULE, 91), requested_by=env.owner.id
        )
    return {
        "project": project,
        "case": case,
        "rows": rows,
        "foreign": foreign.id,
        "project_level": project_level.id,
    }


async def _walk(env: Any, url: str, params: dict[str, Any], *, limit: int, user: Any = None) -> list[list[dict]]:
    pages: list[list[dict]] = []
    cursor: str | None = None
    while True:
        query = {**params, "limit": limit, **({"cursor": cursor} if cursor else {})}
        response = await env.client.get(url, params=query, headers=(user or env.owner).headers)
        assert response.status_code == 200, response.text
        body = response.json()
        pages.append(body["items"])
        cursor = body["next_cursor"]
        if not cursor:
            return pages


FILTERS = [
    {},
    {"status": "PENDING"},
    {"status": "EXPIRED"},
    {"status": "APPROVED"},
    {"approval_type": "EXPORT_CAPSULE"},
    {"approval_type": "PUBLISH_ISSUE", "status": "EXPIRED"},
    {"approval_type": "LAUNCH_PLAN", "status": "PENDING"},
]


def _expected(rows: list[tuple[str, ApprovalType, ApprovalStatus]], params: dict[str, Any]) -> list[str]:
    selected = [
        approval_id
        for approval_id, kind, status in rows
        if params.get("status") in (None, status.value) and params.get("approval_type") in (None, kind.value)
    ]
    return sorted(selected, reverse=True)  # newest first (time-ordered ids)


@pytest.mark.req("FR-39", "FR-31")
@pytest.mark.parametrize("scope", ["case", "project"])
async def test_filtered_pages_are_full_and_cursors_resume_exactly(env, scope: str) -> None:
    seeded = await _seed(env)
    rows = seeded["rows"]
    if scope == "case":
        url = f"/api/v1/cases/{seeded['case']['id']}/approvals"
    else:
        url = f"/api/v1/projects/{seeded['project']['id']}/approvals"
        rows = [*rows, (seeded["foreign"], ApprovalType.EXPORT_CAPSULE, ApprovalStatus.PENDING),
                (seeded["project_level"], ApprovalType.EXPORT_CAPSULE, ApprovalStatus.PENDING)]  # fmt: skip
    for params in FILTERS:
        expected = _expected(rows, params)
        pages = await _walk(env, url, params, limit=2)
        ids = [item["id"] for page in pages for item in page]
        assert ids == expected, params
        assert all(len(page) == 2 for page in pages[:-1]), f"short page under filter {params}"
        assert len(pages[-1]) == (len(expected) % 2 or min(2, len(expected))), params
        for page in pages:
            for item in page:
                if "status" in params:
                    assert item["status"] == params["status"]
                if "approval_type" in params:
                    assert item["approval_type"] == params["approval_type"]
    if scope == "case":
        listed = {item["id"] for page in await _walk(env, url, {}, limit=50) for item in page}
        assert seeded["foreign"] not in listed and seeded["project_level"] not in listed
        assert any(kind == ApprovalType.LAUNCH_PLAN for approval_id, kind, _ in rows if approval_id in listed)


@pytest.mark.req("FR-39", "NFR-15")
@pytest.mark.security
async def test_case_approval_list_rbac_matches_other_reads(env, code) -> None:
    seeded = await _seed(env)
    case_url = f"/api/v1/cases/{seeded['case']['id']}/approvals"
    project_url = f"/api/v1/projects/{seeded['project']['id']}/approvals"
    outsider = await env.user("filters-outsider")
    for url in (case_url, project_url):
        hidden = await env.client.get(url, params={"status": "PENDING"}, headers=outsider.headers)
        assert hidden.status_code == 404 and code(hidden) == "NOT_FOUND"
    reader = await env.user("filters-reader", scopes=frozenset({Scope.CASE_READ}))
    await env.add_member(seeded["project"]["id"], reader.id, Role.REVIEWER)
    pages = await _walk(env, case_url, {"approval_type": "EXPORT_CAPSULE"}, limit=3, user=reader)
    assert [i["id"] for p in pages for i in p] == _expected(seeded["rows"], {"approval_type": "EXPORT_CAPSULE"})
    one = (await env.client.get(f"/api/v1/approvals/{pages[0][0]['id']}", headers=reader.headers)).json()
    assert one["id"] == pages[0][0]["id"]
    blind = await env.user("filters-blind", scopes=frozenset({Scope.RUN_READ}))
    await env.add_member(seeded["project"]["id"], blind.id, Role.REVIEWER)
    denied = await env.client.get(case_url, params={"status": "PENDING"}, headers=blind.headers)
    assert denied.status_code == 403 and code(denied) == "FORBIDDEN"
    bad = await env.client.get(case_url, params={"approval_type": "NOT_A_TYPE"}, headers=env.owner.headers)
    assert bad.status_code == 422 and code(bad) == "VALIDATION_FAILED"
    bad_cursor = await env.client.get(case_url, params={"cursor": "%%%"}, headers=env.owner.headers)
    assert bad_cursor.status_code == 400 and code(bad_cursor) == "INVALID_REQUEST"
