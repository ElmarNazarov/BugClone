# SPDX-License-Identifier: Apache-2.0
"""Adapter manifest validation and plugin trust (FP-24, TH-07)."""

from __future__ import annotations

from fastapi import APIRouter, Depends, Query
from fastapi.responses import JSONResponse

from bugclone_api.auth import Ctx, get_ctx
from bugclone_api.services import access, adapters
from bugclone_domain.enums import Scope
from bugclone_domain.errors import ForbiddenError
from bugclone_domain.models.api import AdapterValidateRequest, AdapterValidationOut

router = APIRouter(tags=["adapters"])


@router.post("/adapters/validate", response_model=AdapterValidationOut)
async def validate_adapter(
    body: AdapterValidateRequest,
    project_id: str | None = Query(None, max_length=64, description="Project that asks for INSTALL_ADAPTER"),
    ctx: Ctx = Depends(get_ctx),
) -> JSONResponse:
    """Project owners (``project:admin`` on ``project_id``) or operators (``workers:admin``).

    Plugin code is never imported here: trust is decided on distribution metadata. When an allow-listed but
    unpinned third-party adapter is installed, an ``INSTALL_ADAPTER`` approval is requested for the project
    and the answer is ``202`` with ``approval_id``.
    """
    if project_id is not None:
        await access.require_project(ctx.session, ctx.principal, project_id, Scope.PROJECT_ADMIN, for_write=True)
    elif not ctx.principal.has_global_scope(Scope.WORKERS_ADMIN):
        raise ForbiddenError(
            "adapter validation needs project_id (project owner) or the operator role",
            details={"scope": Scope.PROJECT_ADMIN.value},
        )
    policy = adapters.load_trust_policy(ctx.settings.adapter_trust_policy, ctx.settings.home)
    result = await adapters.validate(
        ctx.session,
        manifest=body.manifest,
        policy=policy,
        project_id=project_id,
        requested_by=ctx.principal.id,
        ttl_seconds=ctx.settings.approval_ttl_seconds,
        entry_point_source=ctx.state.adapter_entry_points,
    )
    await ctx.audit(
        "adapter.validate",
        project_id=project_id,
        subject_ref=f"adapter:{body.manifest.name}",
        metadata={
            "level": result.level.value,
            "installed": result.installed,
            "trust_verdict": result.trust_verdict,
            "approval_id": result.approval_id,
        },
    )
    await ctx.commit()
    status = 202 if result.approval_id else 200
    return JSONResponse(status_code=status, content=result.model_dump(mode="json"))
