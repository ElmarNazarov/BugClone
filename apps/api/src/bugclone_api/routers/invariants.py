# SPDX-License-Identifier: Apache-2.0
"""Project invariant registry (BD-10/BD-11): versioned InvariantSpecs approved only through APPROVE_INVARIANT."""

from __future__ import annotations

from fastapi import APIRouter, Depends, Query
from fastapi.responses import JSONResponse
from sqlalchemy import select

from bugclone_api.auth import Ctx, get_ctx
from bugclone_api.db.models import InvariantSpecRecord
from bugclone_api.pagination import paginate
from bugclone_api.routers._common import CursorQuery, LimitQuery
from bugclone_api.services import access
from bugclone_api.services import discovery as svc
from bugclone_domain.enums import InvariantReviewStatus, Scope
from bugclone_domain.models.api import InvariantCreate, InvariantOut, Page

router = APIRouter(tags=["discovery"])


@router.get("/projects/{project_id}/invariants", response_model=Page[InvariantOut])
async def list_invariants(
    project_id: str,
    review_status: InvariantReviewStatus | None = Query(None),
    invariant_id: str | None = Query(None, max_length=64),
    limit: int = LimitQuery,
    cursor: str | None = CursorQuery,
    ctx: Ctx = Depends(get_ctx),
) -> Page[InvariantOut]:
    await access.require_project(ctx.session, ctx.principal, project_id, Scope.DISCOVERY_READ)
    stmt = select(InvariantSpecRecord).where(InvariantSpecRecord.project_id == project_id)
    if invariant_id is not None:
        stmt = stmt.where(InvariantSpecRecord.invariant_id == invariant_id)
    rows, next_cursor = await paginate(ctx.session, stmt, InvariantSpecRecord.id, limit=limit, cursor=cursor)
    changed = False
    for row in rows:
        changed = await svc.reconcile_invariant(ctx.session, row) or changed
    if changed:
        await ctx.commit()
    items = [svc.invariant_out(r) for r in rows if review_status is None or r.review_status == review_status]
    return Page[InvariantOut](items=items, next_cursor=next_cursor)


@router.post("/projects/{project_id}/invariants", response_model=InvariantOut, status_code=201)
async def create_invariant(project_id: str, body: InvariantCreate, ctx: Ctx = Depends(get_ctx)) -> JSONResponse:
    await access.require_project(ctx.session, ctx.principal, project_id, Scope.DISCOVERY_WRITE, for_write=True)
    record, created, approval = await svc.create_invariant(
        ctx.session,
        project_id=project_id,
        request=body,
        created_by=ctx.principal.id,
        approval_ttl_seconds=ctx.settings.approval_ttl_seconds,
    )
    if created:
        await ctx.audit(
            "discovery.invariant.create",
            project_id=project_id,
            subject_ref=f"invariant:{record.invariant_id}@v{record.version}",
            metadata={
                "provenance": record.provenance.value,
                "scope": record.scope,
                "approval_id": approval.id if approval is not None else None,
            },
        )
        await ctx.commit()
    elif await svc.reconcile_invariant(ctx.session, record):
        await ctx.commit()
    return JSONResponse(status_code=201 if created else 200, content=svc.invariant_out(record).model_dump(mode="json"))
