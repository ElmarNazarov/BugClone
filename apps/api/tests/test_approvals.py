# SPDX-License-Identifier: Apache-2.0
"""Typed approvals: scope binding, single use, expiry, humans-only decisions (TH-11, T-21, T-29)."""

from __future__ import annotations

from datetime import timedelta

import pytest
from sqlalchemy import select, update

from bugclone_api.db.models import Approval, Case, OutboxMessage
from bugclone_api.services import approvals as approval_service
from bugclone_api.services._common import utcnow
from bugclone_domain.enums import ApprovalType, PrincipalKind, Role, Scope
from bugclone_domain.errors import ApprovalRequiredError, BugCloneError, ConflictError, ForbiddenError
from bugclone_domain.models.approvals import ApprovalDecision, ApprovalScope

PLAN = {
    "plan_id": "plan-1",
    "case_id": None,
    "oracle": {
        "oracle_id": "order-total",
        "requests": {"get-order": {"method": "GET", "path": "/orders/1"}},
        "actions": [{"kind": "http", "request": "get-order"}],
        "expected": [{"kind": "http_status", "request": "get-order", "equals": 200}],
        "reference_failure": {"category": "http_error", "predicate": "GET /orders/1 returns 500", "http_status": 500},
    },
}


def _scope(project_id: str, case_id: str, spec_hash: str = "sha256:" + "a" * 64) -> ApprovalScope:
    return ApprovalScope(
        approval_type=ApprovalType.EXPORT_CAPSULE,
        project_id=project_id,
        case_id=case_id,
        spec_hash=spec_hash,
        action="export_capsule",
        materials=["artifact-1"],
        destinations=["download"],
    )


async def _setup(env):
    project = await env.create_project("Approvals")
    case = await env.create_case(project["id"])
    return project, case


@pytest.mark.req("TH-11", "T-29")
@pytest.mark.security
async def test_changed_spec_after_approval_is_rejected(env) -> None:
    project, case = await _setup(env)
    scope = _scope(project["id"], case["id"])
    async with env.tx() as session:
        approval = await approval_service.request(session, scope=scope, requested_by=env.owner.id)
        approval_id = approval.id
    decided = await env.client.post(
        f"/api/v1/approvals/{approval_id}/decide",
        json={"decision": "approve", "reviewed_scope_hash": scope.scope_hash()},
        headers=env.owner.headers,
    )
    assert decided.status_code == 200, decided.text
    assert decided.json()["status"] == "APPROVED"

    changed = scope.model_copy(update={"spec_hash": "sha256:" + "b" * 64})
    async with env.tx() as session:
        with pytest.raises(BugCloneError) as excinfo:
            await approval_service.validate_and_consume(session, approval_id=approval_id, scope=changed)
        assert excinfo.value.code.value == "APPROVAL_SCOPE_MISMATCH"
        consumed = await approval_service.validate_and_consume(session, approval_id=approval_id, scope=scope)
        assert consumed.status.value == "CONSUMED"


@pytest.mark.req("TH-11", "T-21", "G-07")
@pytest.mark.security
async def test_single_use_approval_cannot_be_reused(env) -> None:
    project, case = await _setup(env)
    scope = _scope(project["id"], case["id"])
    async with env.tx() as session:
        approval = await approval_service.request(session, scope=scope, requested_by=env.owner.id)
        await approval_service.decide(
            session,
            approval.id,
            decider_id=env.owner.id,
            decider_kind=PrincipalKind.USER,
            has_decide_scope=True,
            decision=ApprovalDecision(decision="approve", reviewed_scope_hash=scope.scope_hash()),
        )
        await approval_service.validate_and_consume(session, approval_id=approval.id, scope=scope)
        with pytest.raises(ConflictError):
            await approval_service.validate_and_consume(session, approval_id=approval.id, scope=scope)


@pytest.mark.req("TH-11", "T-21")
@pytest.mark.security
async def test_expired_approval_cannot_be_decided_or_used(env, code) -> None:
    project, case = await _setup(env)
    scope = _scope(project["id"], case["id"])
    async with env.tx() as session:
        approval = await approval_service.request(session, scope=scope, requested_by=env.owner.id, ttl_seconds=60)
        approval_id = approval.id
        await session.execute(
            update(Approval).where(Approval.id == approval_id).values(expires_at=utcnow() - timedelta(seconds=1))
        )
    response = await env.client.post(
        f"/api/v1/approvals/{approval_id}/decide",
        json={"decision": "approve", "reviewed_scope_hash": scope.scope_hash()},
        headers=env.owner.headers,
    )
    assert response.status_code == 403
    assert code(response) == "APPROVAL_EXPIRED"
    status = await env.client.get(f"/api/v1/approvals/{approval_id}", headers=env.owner.headers)
    assert status.json()["status"] == "EXPIRED"
    async with env.tx() as session:
        with pytest.raises(BugCloneError) as excinfo:
            await approval_service.validate_and_consume(session, approval_id=approval_id, scope=scope)
        assert excinfo.value.code.value == "APPROVAL_EXPIRED"


@pytest.mark.req("TH-11", "FR-47")
@pytest.mark.security
async def test_service_principals_can_never_decide(env, code) -> None:
    project, case = await _setup(env)
    agent = await env.user("agent", kind=PrincipalKind.SERVICE)
    await env.add_member(project["id"], agent.id, Role.AGENT)
    async with env.tx() as session:
        from bugclone_api.db.models import Membership

        membership = (await session.execute(select(Membership).where(Membership.principal_id == agent.id))).scalar_one()
        membership.additional_scopes = [Scope.APPROVAL_DECIDE.value]
        scope = _scope(project["id"], case["id"])
        approval = await approval_service.request(session, scope=scope, requested_by=agent.id)
        approval_id = approval.id
    response = await env.client.post(
        f"/api/v1/approvals/{approval_id}/decide",
        json={"decision": "approve", "reviewed_scope_hash": scope.scope_hash()},
        headers=agent.headers,
    )
    assert response.status_code == 403
    assert code(response) == "FORBIDDEN"
    async with env.tx() as session:
        with pytest.raises(ForbiddenError):
            await approval_service.decide(
                session,
                approval_id,
                decider_id=agent.id,
                decider_kind=PrincipalKind.SERVICE,
                has_decide_scope=True,
                decision=ApprovalDecision(decision="approve", reviewed_scope_hash=scope.scope_hash()),
            )

    reviewer = await env.user("reviewer")
    await env.add_member(project["id"], reviewer.id, Role.REVIEWER)
    wrong_hash = await env.client.post(
        f"/api/v1/approvals/{approval_id}/decide",
        json={"decision": "approve", "reviewed_scope_hash": "sha256:" + "0" * 64},
        headers=reviewer.headers,
    )
    assert code(wrong_hash) == "APPROVAL_SCOPE_MISMATCH"
    ok = await env.client.post(
        f"/api/v1/approvals/{approval_id}/decide",
        json={"decision": "reject", "reviewed_scope_hash": scope.scope_hash(), "comment": "not now"},
        headers=reviewer.headers,
    )
    assert ok.status_code == 200
    assert ok.json()["status"] == "REJECTED"
    again = await env.client.post(
        f"/api/v1/approvals/{approval_id}/decide",
        json={"decision": "approve", "reviewed_scope_hash": scope.scope_hash()},
        headers=reviewer.headers,
    )
    assert again.status_code == 409


@pytest.mark.req("TH-11", "T-21")
async def test_unapproved_or_superseded_approval_is_required(env) -> None:
    project, case = await _setup(env)
    first_scope = _scope(project["id"], case["id"])
    second_scope = _scope(project["id"], case["id"], spec_hash="sha256:" + "c" * 64)
    async with env.tx() as session:
        first = await approval_service.request(session, scope=first_scope, requested_by=env.owner.id)
        again = await approval_service.request(session, scope=first_scope, requested_by=env.owner.id)
        assert again.id == first.id
        second = await approval_service.request(session, scope=second_scope, requested_by=env.owner.id)
        await session.refresh(first)
        assert first.status.value == "SUPERSEDED"
        with pytest.raises(ApprovalRequiredError) as excinfo:
            await approval_service.validate_and_consume(session, approval_id=second.id, scope=second_scope)
        assert excinfo.value.details["approval_id"] == second.id


@pytest.mark.req("FR-43", "TH-11")
async def test_case_deletion_requires_an_approved_delete_case_approval(env) -> None:
    _project, case = await _setup(env)
    requested = await env.client.delete(f"/api/v1/cases/{case['id']}", headers=env.owner.headers)
    assert requested.status_code == 202
    approval = requested.json()
    assert approval["approval_type"] == "DELETE_CASE" and approval["status"] == "PENDING"
    still_there = await env.client.get(f"/api/v1/cases/{case['id']}", headers=env.owner.headers)
    assert still_there.json()["state"] == "DRAFT"
    decided = await env.client.post(
        f"/api/v1/approvals/{approval['id']}/decide",
        json={"decision": "approve", "reviewed_scope_hash": approval["scope_hash"]},
        headers=env.owner.headers,
    )
    assert decided.status_code == 200
    assert decided.json()["status"] == "CONSUMED"
    async with env.session() as session:
        state = (await session.execute(select(Case.state).where(Case.id == case["id"]))).scalar_one()
        jobs = (
            (await session.execute(select(OutboxMessage.event_type).where(OutboxMessage.aggregate_id == case["id"])))
            .scalars()
            .all()
        )
    assert state.value == "DELETING"
    assert "case.delete" in jobs


@pytest.mark.req("FR-19", "TH-11")
async def test_plan_submission_requests_launch_approval_bound_to_plan_hash(env, code) -> None:
    _project, case = await _setup(env)
    plan = {**PLAN, "case_id": case["id"]}
    response = await env.client.post(
        f"/api/v1/cases/{case['id']}/plans", json={"plan": plan}, headers=env.owner.headers
    )
    assert response.status_code == 201, response.text
    body = response.json()
    approval = (await env.client.get(f"/api/v1/approvals/{body['plan_approval_id']}", headers=env.owner.headers)).json()
    assert approval["approval_type"] == "LAUNCH_PLAN"
    assert approval["scope"]["materials"] == ["plan-1"]
    edited = {**plan, "oracle": {**plan["oracle"], "repetitions": 5}}
    conflict = await env.client.post(
        f"/api/v1/cases/{case['id']}/plans", json={"plan": edited}, headers=env.owner.headers
    )
    assert conflict.status_code == 409
    assert code(conflict) == "IDEMPOTENCY_CONFLICT"
    wrong_case = await env.client.post(
        f"/api/v1/cases/{case['id']}/plans", json={"plan": {**plan, "case_id": "other"}}, headers=env.owner.headers
    )
    assert wrong_case.status_code == 422
