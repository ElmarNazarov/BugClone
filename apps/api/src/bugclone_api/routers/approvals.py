"""Approvals: read and human decisions (TH-11, T-21, T-29)."""

from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Depends, Query
from sqlalchemy import and_, or_, select

from bugclone_api.auth import Ctx, get_ctx
from bugclone_api.db.models import Approval
from bugclone_api.pagination import paginate
from bugclone_api.routers._common import CursorQuery, LimitQuery
from bugclone_api.services import access, approvals, effects
from bugclone_api.services._common import utcnow
from bugclone_api.views import approval_out
from bugclone_domain.enums import ApprovalStatus, ApprovalType, Scope
from bugclone_domain.errors import BugCloneError
from bugclone_domain.models.api import ApprovalOut, Page
from bugclone_domain.models.approvals import ApprovalDecision

router = APIRouter(tags=["approvals"])

_LIVE = (ApprovalStatus.PENDING, ApprovalStatus.APPROVED)


def _status_filter(status: ApprovalStatus) -> Any:
    """Filter on the *effective* status: PENDING/APPROVED past ``expires_at`` read as EXPIRED."""
    now = utcnow()
    if status in _LIVE:
        return and_(Approval.status == status, Approval.expires_at > now)
    if status == ApprovalStatus.EXPIRED:
        return or_(
            Approval.status == ApprovalStatus.EXPIRED,
            and_(Approval.status.in_(_LIVE), Approval.expires_at <= now),
        )
    return Approval.status == status


@router.get("/projects/{project_id}/approvals", response_model=Page[ApprovalOut])
async def list_project_approvals(
    project_id: str,
    status: ApprovalStatus | None = Query(None, description="Effective status (expiry applied)"),
    approval_type: ApprovalType | None = Query(None),
    limit: int = LimitQuery,
    cursor: str | None = CursorQuery,
    ctx: Ctx = Depends(get_ctx),
) -> Page[ApprovalOut]:
    """All approvals of a project, newest first (the review inbox of the web UI)."""
    await access.require_project(ctx.session, ctx.principal, project_id)
    stmt = select(Approval).where(Approval.project_id == project_id)
    if status is not None:
        stmt = stmt.where(_status_filter(status))
    if approval_type is not None:
        stmt = stmt.where(Approval.approval_type == approval_type)
    rows, next_cursor = await paginate(ctx.session, stmt, Approval.id, limit=limit, cursor=cursor)
    return Page[ApprovalOut](items=[approval_out(a, ctx.settings.web_url) for a in rows], next_cursor=next_cursor)


@router.get("/approvals/{approval_id}", response_model=ApprovalOut)
async def get_approval(approval_id: str, ctx: Ctx = Depends(get_ctx)) -> ApprovalOut:
    approval, _ = await access.require_approval(ctx.session, ctx.principal, approval_id, None)
    return approval_out(approval, ctx.settings.web_url)


@router.post("/approvals/{approval_id}/decide", response_model=ApprovalOut)
async def decide_approval(approval_id: str, body: ApprovalDecision, ctx: Ctx = Depends(get_ctx)) -> ApprovalOut:
    """Humans with ``approval:decide`` only; service principals are always refused (403)."""
    approval, project_access = await access.require_approval(ctx.session, ctx.principal, approval_id, None)
    try:
        approval = await approvals.decide(
            ctx.session,
            approval.id,
            decider_id=ctx.principal.id,
            decider_kind=ctx.principal.kind,
            has_decide_scope=project_access.has(Scope.APPROVAL_DECIDE),
            decision=body,
        )
    except BugCloneError as exc:
        exc.audit_project_id = approval.project_id  # type: ignore[attr-defined]
        raise
    await effects.apply_decision(ctx.session, approval, actor_id=ctx.principal.id)
    await ctx.audit(
        "approval.decide",
        project_id=approval.project_id,
        subject_ref=f"approval:{approval.id}",
        metadata={
            "decision": approval.status.value,
            "approval_type": approval.approval_type.value,
            "scope_hash": approval.scope_hash,
        },
    )
    await ctx.commit()
    return approval_out(approval, ctx.settings.web_url)
