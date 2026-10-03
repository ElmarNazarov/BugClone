"""Capsules: read, manifest, replay and verify-fix runs (FR-27..FR-31)."""

from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Depends

from bugclone_api.auth import Ctx, get_ctx
from bugclone_api.services import access, capsules
from bugclone_api.views import run_out
from bugclone_domain.enums import Scope
from bugclone_domain.errors import ConflictError
from bugclone_domain.models.api import CapsuleOut, ReplayRequest, RunOut, VerifyFixRequest

router = APIRouter(tags=["capsules"])


@router.get("/capsules/{capsule_id}", response_model=CapsuleOut)
async def get_capsule(capsule_id: str, ctx: Ctx = Depends(get_ctx)) -> CapsuleOut:
    capsule, _ = await access.require_capsule(ctx.session, ctx.principal, capsule_id, Scope.RUN_READ)
    return capsules.to_out(capsule)


@router.get("/capsules/{capsule_id}/manifest")
async def get_capsule_manifest(capsule_id: str, ctx: Ctx = Depends(get_ctx)) -> dict[str, Any]:
    """The manifest (paths, hashes, verdict, privacy gate) - never file contents."""
    capsule, _ = await access.require_capsule(ctx.session, ctx.principal, capsule_id, Scope.RUN_READ)
    if capsule.manifest is None:
        raise ConflictError("capsule has not been built yet", details={"capsule_id": capsule.id})
    return {"manifest_hash": capsule.manifest_hash, "manifest": capsule.manifest}


@router.post("/capsules/{capsule_id}/replays", response_model=RunOut, status_code=202)
async def replay_capsule(capsule_id: str, body: ReplayRequest, ctx: Ctx = Depends(get_ctx)) -> RunOut:
    capsule, project_access = await access.require_capsule(
        ctx.session, ctx.principal, capsule_id, Scope.RUN_WRITE, for_write=True
    )
    result = await capsules.replay(
        ctx.session, capsule=capsule, project=project_access.project, body=body, actor=ctx.principal.id
    )
    if result.created:
        await ctx.audit(
            "capsule.replay",
            project_id=capsule.project_id,
            subject_ref=f"run:{result.run.id}",
            metadata={"capsule_id": capsule.id},
        )
    await ctx.commit()
    return await run_out(ctx.session, result.run)


@router.post("/capsules/{capsule_id}/verify-fix", response_model=RunOut, status_code=202)
async def verify_fix(capsule_id: str, body: VerifyFixRequest, ctx: Ctx = Depends(get_ctx)) -> RunOut:
    capsule, project_access = await access.require_capsule(
        ctx.session, ctx.principal, capsule_id, Scope.RUN_WRITE, for_write=True
    )
    result = await capsules.verify_fix(
        ctx.session, capsule=capsule, project=project_access.project, body=body, actor=ctx.principal.id
    )
    if result.created:
        await ctx.audit(
            "capsule.verify_fix",
            project_id=capsule.project_id,
            subject_ref=f"run:{result.run.id}",
            metadata={"capsule_id": capsule.id, "source_id": body.source_id},
        )
    await ctx.commit()
    return await run_out(ctx.session, result.run)
