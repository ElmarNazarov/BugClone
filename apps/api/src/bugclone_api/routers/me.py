# SPDX-License-Identifier: Apache-2.0
"""``GET /me``: the authenticated principal, its roles and effective token scopes."""

from __future__ import annotations

from fastapi import APIRouter, Depends

from bugclone_api.auth import Ctx, get_ctx, membership_roles
from bugclone_api.db.models import Principal, ServiceToken
from bugclone_domain.enums import Scope
from bugclone_domain.errors import NotFoundError
from bugclone_domain.models.api import MeOut

router = APIRouter(tags=["identity"])


async def _unknown_token_scopes(ctx: Ctx) -> list[str]:
    """Scopes stored on the presented token that this server does not know (for example a token issued by
    a newer version before a rollback). They grant nothing and never fail ``/me`` (contracts 0.11 §6)."""
    if ctx.principal.credential_id is None:
        return []
    token = await ctx.session.get(ServiceToken, ctx.principal.credential_id)
    if token is None:
        return []
    known = {scope.value for scope in Scope}
    return sorted({str(value)[:100] for value in token.scopes if str(value) not in known})


@router.get("/me", response_model=MeOut)
async def me(ctx: Ctx = Depends(get_ctx)) -> MeOut:
    """The calling principal. Unknown stored scopes are reported in ``unknown_scopes`` and grant nothing."""
    principal = await ctx.session.get(Principal, ctx.principal.id)
    if principal is None:
        raise NotFoundError("principal not found")
    roles = await membership_roles(ctx.session, principal.id)
    if ctx.principal.token_project_ids is not None:
        roles = {pid: role for pid, role in roles.items() if pid in ctx.principal.token_project_ids}
    return MeOut(
        id=principal.id,
        kind=principal.kind,
        subject=principal.subject,
        display_name=principal.display_name,
        disabled=principal.disabled_at is not None,
        system_roles=list(principal.system_roles),
        project_roles=roles,
        token_scopes=sorted(ctx.principal.token_scopes, key=lambda s: s.value),
        token_project_ids=sorted(ctx.principal.token_project_ids) if ctx.principal.token_project_ids else None,
        is_bootstrap_admin=ctx.principal.is_bootstrap_admin,
        auth_method=ctx.principal.auth_method,
        unknown_scopes=await _unknown_token_scopes(ctx),
    )
