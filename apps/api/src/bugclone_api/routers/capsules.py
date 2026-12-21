# SPDX-License-Identifier: Apache-2.0
"""Capsules: read, manifest, replay and verify-fix runs (FR-27..FR-31)."""

from __future__ import annotations

from fastapi import APIRouter, Depends

from bugclone_api.auth import Ctx, get_ctx
from bugclone_api.services import access, capsules, signing_key
from bugclone_api.views import run_out
from bugclone_domain.enums import Scope
from bugclone_domain.models.api import (
    CapsuleManifestOut,
    CapsuleOut,
    ReplayRequest,
    RunOut,
    SigningKeyOut,
    VerifyFixRequest,
)

router = APIRouter(tags=["capsules"])


# Declared before ``/capsules/{capsule_id}`` so "signing-key" is never taken for a capsule id.
@router.get("/capsules/signing-key", response_model=SigningKeyOut)
async def get_signing_key(ctx: Ctx = Depends(get_ctx)) -> SigningKeyOut:
    """Public half of the deployment's capsule signing key (any authenticated principal); 503 with remediation
    when the API cannot read it."""
    return await signing_key.load(ctx.settings.resolved_capsule_public_key_file())


@router.get("/capsules/{capsule_id}", response_model=CapsuleOut)
async def get_capsule(capsule_id: str, ctx: Ctx = Depends(get_ctx)) -> CapsuleOut:
    capsule, _ = await access.require_capsule(ctx.session, ctx.principal, capsule_id, Scope.RUN_READ)
    return await capsules.capsule_out(ctx.session, capsule)


@router.get("/capsules/{capsule_id}/manifest", response_model=CapsuleManifestOut)
async def get_capsule_manifest(capsule_id: str, ctx: Ctx = Depends(get_ctx)) -> CapsuleManifestOut:
    """The manifest (paths, hashes, verdict, privacy gate) - never file contents."""
    capsule, _ = await access.require_capsule(ctx.session, ctx.principal, capsule_id, Scope.RUN_READ)
    return capsules.manifest_out(capsule)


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
