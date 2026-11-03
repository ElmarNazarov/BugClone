"""Artifact upload, metadata and short-lived signed downloads (FR-03, FR-05, NFR-25, TH-05/06/07)."""

from __future__ import annotations

import inspect
from collections.abc import AsyncIterator
from typing import Any
from urllib.parse import quote

from fastapi import APIRouter, Depends, Query, Request
from fastapi.responses import JSONResponse, StreamingResponse
from sqlalchemy import select

from bugclone_api.auth import (
    Ctx,
    client_host,
    get_ctx,
    get_state,
    load_principal_for_credential,
)
from bugclone_api.db.models import Artifact
from bugclone_api.errors import QuotaExceededError
from bugclone_api.pagination import paginate
from bugclone_api.routers._common import CursorQuery, LimitQuery
from bugclone_api.services import access, artifacts, audit, capsules
from bugclone_api.signing import sign_download, verify_download
from bugclone_api.state import AppState
from bugclone_api.uploads import spool_multipart
from bugclone_api.views import artifact_out
from bugclone_domain.enums import ArtifactRole, ArtifactStatus, DataClassification, Scope
from bugclone_domain.errors import ForbiddenError, ValidationFailedError
from bugclone_domain.models.api import ArtifactOut, DownloadLinkOut, Page
from bugclone_domain.models.policy import ProjectPolicy

router = APIRouter(tags=["artifacts"])

_INLINE_UNSAFE = (
    "text/html",
    "image/svg",
    "application/xhtml",
    "text/xml",
    "application/xml",
    "application/javascript",
)


@router.post(
    "/projects/{project_id}/artifacts",
    response_model=ArtifactOut,
    status_code=201,
    responses={202: {"model": ArtifactOut, "description": "Accepted; validation pending (QUARANTINED)"}},
)
async def upload_artifact(project_id: str, request: Request, ctx: Ctx = Depends(get_ctx)) -> JSONResponse:
    """Multipart fields: ``file`` (required), ``role`` (ArtifactRole, required), ``media_type`` (optional)."""
    project_access = await access.require_project(
        ctx.session, ctx.principal, project_id, Scope.ARTIFACT_WRITE, for_write=True
    )
    artifacts.require_store(ctx.state.ports)
    policy = ProjectPolicy.model_validate(project_access.project.policy)
    limits = artifacts.effective_upload_limits(policy, ctx.settings.max_upload_mib)
    upload = await spool_multipart(
        request, tmp_dir=ctx.settings.tmp_dir, max_file_bytes=limits.max_file_mib * 1024 * 1024
    )
    try:
        try:
            role = ArtifactRole(upload.fields.get("role", ""))
        except ValueError as exc:
            raise ValidationFailedError(
                "form field 'role' must be a valid artifact role", details={"allowed": [r.value for r in ArtifactRole]}
            ) from exc
        if role in (ArtifactRole.CAPSULE, ArtifactRole.RECEIPT, ArtifactRole.REPORT):
            raise ValidationFailedError(f"role '{role.value}' is reserved for internal outputs")
        declared = upload.fields.get("media_type") or upload.content_type
        result = await artifacts.ingest_upload(
            ctx.session,
            ports=ctx.state.ports,
            project=project_access.project,
            uploader_id=ctx.principal.id,
            upload=artifacts.SpooledUpload(
                path=upload.path, sha256=upload.sha256, size=upload.size, filename=upload.filename
            ),
            declared_media_type=declared,
            role=role,
            limits=limits,
        )
    finally:
        upload.cleanup()
    artifact = result.artifact
    await ctx.audit(
        "artifact.upload",
        project_id=project_id,
        subject_ref=f"artifact:{artifact.id}",
        metadata={
            "role": role.value,
            "bytes": artifact.bytes,
            "status": artifact.status.value,
            "deduplicated": not result.created,
            "findings_count": int((artifact.scan or {}).get("findings_count", 0)),
        },
    )
    await ctx.commit()
    status = 202 if result.pending_validation else (201 if result.created else 200)
    return JSONResponse(
        status_code=status,
        content=artifact_out(artifact).model_dump(mode="json"),
        headers={"Location": f"/api/v1/artifacts/{artifact.id}"},
    )


@router.get("/projects/{project_id}/artifacts", response_model=Page[ArtifactOut])
async def list_artifacts(
    project_id: str,
    role: ArtifactRole | None = Query(None),
    status: ArtifactStatus | None = Query(None, description="Default: every status except DELETED"),
    classification: DataClassification | None = Query(None),
    limit: int = LimitQuery,
    cursor: str | None = CursorQuery,
    ctx: Ctx = Depends(get_ctx),
) -> Page[ArtifactOut]:
    """Artifact metadata of a project, newest first (content still needs a signed download link)."""
    await access.require_project(ctx.session, ctx.principal, project_id, Scope.ARTIFACT_READ)
    stmt = select(Artifact).where(Artifact.project_id == project_id)
    stmt = (
        stmt.where(Artifact.status == status)
        if status is not None
        else stmt.where(Artifact.status != ArtifactStatus.DELETED)
    )
    if role is not None:
        stmt = stmt.where(Artifact.role == role)
    if classification is not None:
        stmt = stmt.where(Artifact.classification == classification)
    rows, next_cursor = await paginate(ctx.session, stmt, Artifact.id, limit=limit, cursor=cursor)
    return Page[ArtifactOut](items=[artifact_out(a) for a in rows], next_cursor=next_cursor)


@router.get("/artifacts/{artifact_id}", response_model=ArtifactOut)
async def get_artifact(artifact_id: str, ctx: Ctx = Depends(get_ctx)) -> ArtifactOut:
    artifact, _ = await access.require_artifact(ctx.session, ctx.principal, artifact_id)
    return artifact_out(artifact)


@router.post("/artifacts/{artifact_id}/download-link", response_model=DownloadLinkOut)
async def create_download_link(artifact_id: str, ctx: Ctx = Depends(get_ctx)) -> DownloadLinkOut:
    artifact = await artifacts.get_for_principal(ctx.session, artifact_id, ctx.principal, content=True)
    artifacts.require_store(ctx.state.ports)
    if artifact.role == ArtifactRole.CAPSULE:
        capsule = await capsules.capsule_for_artifact(ctx.session, artifact.id)
        if capsule is not None:
            await capsules.check_export_allowed(ctx.session, capsule, consume=False)
    assert ctx.state.signing_key is not None
    token, expires_at = sign_download(
        ctx.state.signing_key,
        artifact_id=artifact.id,
        project_id=artifact.project_id,
        principal_id=ctx.principal.id,
        credential_id=ctx.principal.credential_id,
        ttl_s=ctx.settings.download_link_ttl_seconds,
    )
    await ctx.audit("artifact.download_link", project_id=artifact.project_id, subject_ref=f"artifact:{artifact.id}")
    await ctx.commit()
    # Relative to the API origin (always under /api/v1) so the link works behind any proxy / web origin.
    url = f"/api/v1/artifacts/{quote(artifact.id, safe='')}/download?token={quote(token, safe='')}"
    return DownloadLinkOut(url=url, expires_at=expires_at)


async def _iterate(stream: Any) -> AsyncIterator[bytes]:
    if inspect.isawaitable(stream):
        stream = await stream
    async for chunk in stream:
        yield chunk


@router.get("/artifacts/{artifact_id}/download", response_class=StreamingResponse)
async def download_artifact(
    artifact_id: str,
    request: Request,
    token: str = Query(..., min_length=10, max_length=4096),
    state: AppState = Depends(get_state),
) -> StreamingResponse:
    """Authenticated by the signed link only; access is re-checked at use time (revocation, membership)."""
    host = client_host(request)
    assert state.auth_failures is not None
    wait = state.auth_failures.blocked_for(host)
    if wait > 0:
        raise QuotaExceededError("too many failed download attempts", retry_after_seconds=wait)
    assert state.signing_key is not None
    try:
        claims = verify_download(state.signing_key, token)
        if claims.artifact_id != artifact_id:
            raise ForbiddenError("invalid download token")
    except ForbiddenError:
        state.auth_failures.consume(host)
        raise
    store = artifacts.require_store(state.ports)
    async with state.db.session() as session:
        principal = await load_principal_for_credential(session, claims.principal_id, claims.credential_id)
        if principal is None:
            raise ForbiddenError("download link is no longer valid")
        request.state.principal = principal
        artifact = await artifacts.get_for_principal(session, artifact_id, principal, content=True)
        if artifact.project_id != claims.project_id:
            raise ForbiddenError("invalid download token")
        if artifact.role == ArtifactRole.CAPSULE:
            capsule = await capsules.capsule_for_artifact(session, artifact.id)
            if capsule is not None:
                await capsules.check_export_allowed(session, capsule, consume=True)
        project_access = await access.require_project(session, principal, artifact.project_id)
        await audit.record(
            session,
            operation="artifact.download",
            project_id=artifact.project_id,
            principal_id=principal.id,
            subject_ref=f"artifact:{artifact.id}",
            metadata={"bytes": artifact.bytes, "role": artifact.role.value},
        )
        await session.commit()
        roles = {artifact.project_id: project_access.role.value} if project_access.role else {}
        stream = store.get_stream(artifact.project_id, artifact.store_artifact_id, principal.to_domain(roles))
    media_type = artifact.media_type
    if media_type.startswith(_INLINE_UNSAFE):
        media_type = "application/octet-stream"
    filename = (artifact.original_name or f"{artifact.id}").replace('"', "")
    headers = {
        "Content-Disposition": f"attachment; filename*=UTF-8''{quote(filename)}",
        "Content-Length": str(artifact.bytes),
        "Content-Security-Policy": "default-src 'none'; sandbox",
        "X-Content-Type-Options": "nosniff",
    }
    return StreamingResponse(_iterate(stream), media_type=media_type, headers=headers)
