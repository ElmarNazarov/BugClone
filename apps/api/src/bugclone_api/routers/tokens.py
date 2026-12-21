# SPDX-License-Identifier: Apache-2.0
"""Service and personal tokens (FR-47): create (plaintext shown once), list, revoke."""

from __future__ import annotations

from fastapi import APIRouter, Depends
from sqlalchemy import select

from bugclone_api.auth import Ctx, get_ctx
from bugclone_api.db.models import ServiceToken
from bugclone_api.pagination import paginate
from bugclone_api.routers._common import CursorQuery, LimitQuery
from bugclone_api.services import tokens as token_service
from bugclone_api.views import token_out
from bugclone_domain.models.api import Page, TokenCreate, TokenOut

router = APIRouter(tags=["tokens"])


@router.post("/tokens", response_model=TokenOut, status_code=201)
async def create_token(body: TokenCreate, ctx: Ctx = Depends(get_ctx)) -> TokenOut:
    issued = await token_service.create_for_request(ctx.session, actor=ctx.principal, request=body)
    for project_id in issued.token.project_ids or [None]:
        await ctx.audit(
            "token.create",
            project_id=project_id,
            subject_ref=f"token:{issued.token.id}",
            metadata={"kind": body.kind.value, "scope_count": len(issued.token.scopes), "token_id": issued.token.id},
        )
    await ctx.commit()
    return token_out(issued.token, issued.plaintext)


@router.get("/tokens", response_model=Page[TokenOut])
async def list_tokens(
    limit: int = LimitQuery, cursor: str | None = CursorQuery, ctx: Ctx = Depends(get_ctx)
) -> Page[TokenOut]:
    stmt = select(ServiceToken)
    if not ctx.principal.is_bootstrap_admin:
        stmt = stmt.where(
            (ServiceToken.principal_id == ctx.principal.id) | (ServiceToken.created_by == ctx.principal.id)
        )
    rows, next_cursor = await paginate(ctx.session, stmt, ServiceToken.id, limit=limit, cursor=cursor)
    return Page[TokenOut](items=[token_out(t) for t in rows], next_cursor=next_cursor)


@router.delete("/tokens/{token_id}", response_model=TokenOut)
async def revoke_token(token_id: str, ctx: Ctx = Depends(get_ctx)) -> TokenOut:
    token = await token_service.revoke(ctx.session, ctx.principal, token_id)
    for project_id in token.project_ids or [None]:
        await ctx.audit("token.revoke", project_id=project_id, subject_ref=f"token:{token.id}")
    await ctx.commit()
    return token_out(token)
