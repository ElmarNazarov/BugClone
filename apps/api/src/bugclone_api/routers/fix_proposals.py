"""Fix proposals (FP-17): queued, review-only patch suggestions; a draft pull request only via approval."""

from __future__ import annotations

from fastapi import APIRouter, Depends, Query
from fastapi.responses import JSONResponse
from sqlalchemy import select

from bugclone_api.auth import Ctx, get_ctx
from bugclone_api.db.models import FixProposal
from bugclone_api.pagination import paginate
from bugclone_api.routers._common import CursorQuery, LimitQuery
from bugclone_api.services import access, fix_proposals
from bugclone_api.services.fix_proposals import FixProposalRecordOut, PullRequestCreate
from bugclone_api.views import approval_out
from bugclone_domain.enums import Scope
from bugclone_domain.models.api import ApprovalOut, FixProposalCreate, Page

router = APIRouter(tags=["fix-proposals"])


async def _require(ctx: Ctx, proposal_id: str, scope: Scope, *, for_write: bool = False) -> FixProposal:
    row = await ctx.session.get(FixProposal, proposal_id)
    if row is None:
        raise access.not_found("fix proposal")
    await access.require_case(ctx.session, ctx.principal, row.case_id, scope, for_write=for_write)
    return row


@router.post("/cases/{case_id}/fix-proposals", response_model=FixProposalRecordOut, status_code=202)
async def create_fix_proposal(case_id: str, body: FixProposalCreate, ctx: Ctx = Depends(get_ctx)) -> JSONResponse:
    """Developer+ (``run:write``). Queues generation; the result is a diff for review, never applied."""
    case, project_access = await access.require_case(
        ctx.session, ctx.principal, case_id, Scope.RUN_WRITE, for_write=True
    )
    row, created = await fix_proposals.create(
        ctx.session, project=project_access.project, case=case, created_by=ctx.principal.id, request=body
    )
    if created:
        await ctx.audit(
            "fix_proposal.create",
            project_id=case.project_id,
            subject_ref=f"fix_proposal:{row.id}",
            metadata={"case_id": case.id, "run_id": row.run_id, "max_context_files": body.max_context_files},
        )
        await ctx.commit()
    return JSONResponse(
        status_code=202 if created else 200,
        content=fix_proposals.record_out(row).model_dump(mode="json"),
        headers={"Location": f"/api/v1/fix-proposals/{row.id}"},
    )


@router.get("/cases/{case_id}/fix-proposals", response_model=Page[FixProposalRecordOut])
async def list_fix_proposals(
    case_id: str,
    status: str | None = Query(None, max_length=16),
    limit: int = LimitQuery,
    cursor: str | None = CursorQuery,
    ctx: Ctx = Depends(get_ctx),
) -> Page[FixProposalRecordOut]:
    case, _ = await access.require_case(ctx.session, ctx.principal, case_id, Scope.RUN_READ)
    stmt = select(FixProposal).where(FixProposal.case_id == case.id)
    if status is not None:
        stmt = stmt.where(FixProposal.status == status.upper())
    rows, next_cursor = await paginate(ctx.session, stmt, FixProposal.id, limit=limit, cursor=cursor)
    return Page[FixProposalRecordOut](items=[fix_proposals.record_out(r) for r in rows], next_cursor=next_cursor)


@router.get("/fix-proposals/{proposal_id}", response_model=FixProposalRecordOut)
async def get_fix_proposal(proposal_id: str, ctx: Ctx = Depends(get_ctx)) -> FixProposalRecordOut:
    return fix_proposals.record_out(await _require(ctx, proposal_id, Scope.RUN_READ))


@router.post("/fix-proposals/{proposal_id}/reject", response_model=FixProposalRecordOut)
async def reject_fix_proposal(proposal_id: str, ctx: Ctx = Depends(get_ctx)) -> FixProposalRecordOut:
    row = await _require(ctx, proposal_id, Scope.RUN_WRITE, for_write=True)
    row = await fix_proposals.reject(ctx.session, row)
    await ctx.audit("fix_proposal.reject", project_id=row.project_id, subject_ref=f"fix_proposal:{row.id}")
    await ctx.commit()
    return fix_proposals.record_out(row)


@router.post("/fix-proposals/{proposal_id}/pull-request", response_model=ApprovalOut, status_code=202)
async def request_pull_request(proposal_id: str, body: PullRequestCreate, ctx: Ctx = Depends(get_ctx)) -> ApprovalOut:
    """``integration:request``: asks for a CREATE_PULL_REQUEST approval bound to the exact files (draft PR)."""
    row = await _require(ctx, proposal_id, Scope.INTEGRATION_REQUEST, for_write=True)
    result = await fix_proposals.request_pull_request(
        ctx.session,
        ports=ctx.state.ports,
        row=row,
        body=body,
        requested_by=ctx.principal.id,
        ttl_seconds=ctx.settings.approval_ttl_seconds,
    )
    await ctx.audit(
        "fix_proposal.pull_request.requested",
        project_id=row.project_id,
        subject_ref=f"fix_proposal:{row.id}",
        metadata={
            "approval_id": result.approval.id,
            "publication_id": result.publication.id,
            "spec_hash": result.publication.spec_hash,
        },
    )
    await ctx.commit()
    return approval_out(result.approval, ctx.settings.web_url)
