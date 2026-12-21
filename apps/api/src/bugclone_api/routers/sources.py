# SPDX-License-Identifier: Apache-2.0
"""Source registrations (FR-07)."""

from __future__ import annotations

from fastapi import APIRouter, Depends
from sqlalchemy import select

from bugclone_api.auth import Ctx, client_host, get_ctx, is_loopback
from bugclone_api.db.models import Source
from bugclone_api.pagination import paginate
from bugclone_api.routers._common import CursorQuery, LimitQuery
from bugclone_api.services import access, sources
from bugclone_api.views import source_out
from bugclone_domain.enums import Scope, SourceKind
from bugclone_domain.errors import ValidationFailedError
from bugclone_domain.models.api import Page, SourceCreate, SourceOut

router = APIRouter(tags=["sources"])


@router.post("/projects/{project_id}/sources", response_model=SourceOut, status_code=201)
async def create_source(project_id: str, body: SourceCreate, ctx: Ctx = Depends(get_ctx)) -> SourceOut:
    project_access = await access.require_project(
        ctx.session, ctx.principal, project_id, Scope.CASE_WRITE, for_write=True
    )
    if body.kind in (SourceKind.GITHUB, SourceKind.GITLAB):
        raise ValidationFailedError(
            f"{body.kind.value} sources are registered by the integrations component; "
            "use kind git_revision (local path or repo_uri + commit) or workspace_snapshot"
        )
    allow_local = ctx.settings.allow_local_repo_paths and is_loopback(client_host(ctx.request))
    source = await sources.create(
        ctx.session,
        ports=ctx.state.ports,
        project=project_access.project,
        created_by=ctx.principal.id,
        request=body,
        allow_local_paths=allow_local,
        tmp_dir=ctx.settings.tmp_dir,
        max_snapshot_bytes=ctx.settings.max_snapshot_mib * 1024 * 1024,
    )
    await ctx.audit(
        "source.create",
        project_id=project_id,
        subject_ref=f"source:{source.id}",
        metadata={
            "kind": source.kind.value,
            "commit_sha": source.commit_sha,
            "snapshot_artifact_id": source.snapshot_artifact_id,
            "skipped_count": len(source.skipped_entries or []),
        },
    )
    await ctx.commit()
    return source_out(source)


@router.get("/projects/{project_id}/sources", response_model=Page[SourceOut])
async def list_sources(
    project_id: str, limit: int = LimitQuery, cursor: str | None = CursorQuery, ctx: Ctx = Depends(get_ctx)
) -> Page[SourceOut]:
    await access.require_project(ctx.session, ctx.principal, project_id, Scope.CASE_READ)
    stmt = select(Source).where(Source.project_id == project_id)
    rows, next_cursor = await paginate(ctx.session, stmt, Source.id, limit=limit, cursor=cursor)
    return Page[SourceOut](items=[source_out(s) for s in rows], next_cursor=next_cursor)


@router.get("/sources/{source_id}", response_model=SourceOut)
async def get_source(source_id: str, ctx: Ctx = Depends(get_ctx)) -> SourceOut:
    source, _ = await access.require_source(ctx.session, ctx.principal, source_id, Scope.CASE_READ)
    return source_out(source)
