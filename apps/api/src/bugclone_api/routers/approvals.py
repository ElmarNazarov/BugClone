"""Approvals: read and human decisions (TH-11, T-21, T-29)."""

from __future__ import annotations

from fastapi import APIRouter, Depends

from bugclone_api.auth import Ctx, get_ctx
from bugclone_api.services import access, approvals, effects
from bugclone_api.views import approval_out
from bugclone_domain.enums import Scope
from bugclone_domain.errors import BugCloneError
from bugclone_domain.models.api import ApprovalOut
from bugclone_domain.models.approvals import ApprovalDecision

router = APIRouter(tags=["approvals"])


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
