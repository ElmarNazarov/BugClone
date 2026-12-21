# SPDX-License-Identifier: Apache-2.0
"""Operator endpoints: workers and worker pools (FR-43, NFR-04). Require ``workers:admin``."""

from __future__ import annotations

from fastapi import APIRouter, Depends

from bugclone_api.auth import Ctx, get_ctx, require_scope
from bugclone_api.principal import AuthPrincipal
from bugclone_api.services import workers
from bugclone_domain.enums import Scope
from bugclone_domain.models.api import WorkerOut, WorkerPoolOut

router = APIRouter(tags=["admin"])

_operator = require_scope(Scope.WORKERS_ADMIN)


@router.get("/admin/workers", response_model=list[WorkerOut])
async def list_workers(_principal: AuthPrincipal = Depends(_operator), ctx: Ctx = Depends(get_ctx)) -> list[WorkerOut]:
    return await workers.list_workers(ctx.session, unhealthy_after_s=ctx.settings.worker_unhealthy_after_seconds)


@router.get("/worker-pools", response_model=list[WorkerPoolOut])
async def list_pools(
    _principal: AuthPrincipal = Depends(_operator), ctx: Ctx = Depends(get_ctx)
) -> list[WorkerPoolOut]:
    return await workers.list_pools(ctx.session, unhealthy_after_s=ctx.settings.worker_unhealthy_after_seconds)


@router.get("/worker-pools/{pool_id}/health", response_model=WorkerPoolOut)
async def pool_health(
    pool_id: str, _principal: AuthPrincipal = Depends(_operator), ctx: Ctx = Depends(get_ctx)
) -> WorkerPoolOut:
    return await workers.pool_health(
        ctx.session, pool_id, unhealthy_after_s=ctx.settings.worker_unhealthy_after_seconds
    )
