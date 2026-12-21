# SPDX-License-Identifier: Apache-2.0
"""Projects, memberships, audit log and project deletion (FR-01, FR-44, NFR-15)."""

from __future__ import annotations

import json

from fastapi import APIRouter, Depends, Header, Response
from sqlalchemy import select

from bugclone_api.auth import Ctx, get_ctx, membership_roles, require_project_role
from bugclone_api.db.models import AuditEvent, AuditExport, Membership, Principal, Project
from bugclone_api.pagination import paginate
from bugclone_api.routers._common import CursorQuery, LimitQuery, parse_if_match
from bugclone_api.services import access, approvals, artifacts, audit, projects, retention
from bugclone_api.services.access import ProjectAccess
from bugclone_api.views import (
    approval_out,
    audit_export_out,
    audit_out,
    etag,
    member_out,
    project_out,
)
from bugclone_domain.enums import ArtifactRole, DataClassification, PrincipalKind, ProjectStatus, Role, Scope
from bugclone_domain.errors import ConflictError, ForbiddenError, NotFoundError
from bugclone_domain.ids import new_id
from bugclone_domain.models.api import (
    ApprovalOut,
    AuditEventOut,
    AuditExportCreate,
    AuditExportOut,
    MemberOut,
    MemberSet,
    Page,
    ProjectCreate,
    ProjectOut,
    ProjectPatch,
    RetentionRunCreate,
    RetentionRunOut,
)

router = APIRouter(tags=["projects"])

MAX_AUDIT_EXPORT_EVENTS = 200_000


@router.post("/projects", response_model=ProjectOut, status_code=201)
async def create_project(body: ProjectCreate, response: Response, ctx: Ctx = Depends(get_ctx)) -> ProjectOut:
    if ctx.principal.kind != PrincipalKind.USER:
        raise ForbiddenError("service principals cannot create projects")
    if ctx.principal.token_project_ids is not None:
        raise ForbiddenError("project-restricted tokens cannot create projects")
    project = await projects.create(ctx.session, owner_id=ctx.principal.id, request=body)
    await ctx.audit("project.create", project_id=project.id, subject_ref=f"project:{project.id}")
    await ctx.commit()
    response.headers["ETag"] = etag(project.version)
    response.headers["Location"] = f"/api/v1/projects/{project.id}"
    return project_out(project, Role.OWNER)


@router.get("/projects", response_model=Page[ProjectOut])
async def list_projects(
    limit: int = LimitQuery, cursor: str | None = CursorQuery, ctx: Ctx = Depends(get_ctx)
) -> Page[ProjectOut]:
    visible = await access.visible_project_ids(ctx.session, ctx.principal)
    stmt = select(Project).where(Project.status != ProjectStatus.DELETED)
    if visible is not None:
        stmt = stmt.where(Project.id.in_(visible))
    rows, next_cursor = await paginate(ctx.session, stmt, Project.id, limit=limit, cursor=cursor)
    roles = await membership_roles(ctx.session, ctx.principal.id)
    return Page[ProjectOut](
        items=[project_out(p, roles.get(p.id, Role.OWNER if ctx.principal.is_bootstrap_admin else None)) for p in rows],
        next_cursor=next_cursor,
    )


@router.get("/projects/{project_id}", response_model=ProjectOut)
async def get_project(
    response: Response, project_access: ProjectAccess = Depends(require_project_role())
) -> ProjectOut:
    response.headers["ETag"] = etag(project_access.project.version)
    return project_out(project_access.project, project_access.role)


@router.patch("/projects/{project_id}", response_model=ProjectOut)
async def patch_project(
    body: ProjectPatch,
    response: Response,
    if_match: str | None = Header(None, alias="If-Match"),
    project_access: ProjectAccess = Depends(require_project_role(Role.OWNER, scope=Scope.PROJECT_ADMIN)),
    ctx: Ctx = Depends(get_ctx),
) -> ProjectOut:
    expected = parse_if_match(if_match)
    project = await projects.patch(ctx.session, project_access.project, body, expected_version=expected)
    await ctx.audit(
        "project.update",
        project_id=project.id,
        subject_ref=f"project:{project.id}",
        metadata={"policy_version": project.policy_version, "fields": sorted(body.model_fields_set)},
    )
    await ctx.commit()
    response.headers["ETag"] = etag(project.version)
    return project_out(project, project_access.role)


@router.delete("/projects/{project_id}", response_model=ApprovalOut, status_code=202)
async def delete_project(
    project_access: ProjectAccess = Depends(require_project_role(Role.OWNER, scope=Scope.PROJECT_ADMIN)),
    ctx: Ctx = Depends(get_ctx),
) -> ApprovalOut:
    project = project_access.project
    if project.status != ProjectStatus.ACTIVE:
        raise NotFoundError("project not found")
    approval = await approvals.request(
        ctx.session,
        scope=projects.delete_scope(project),
        requested_by=ctx.principal.id,
        ttl_seconds=ctx.settings.approval_ttl_seconds,
        reason="delete project",
    )
    await ctx.audit(
        "project.delete.requested",
        project_id=project.id,
        subject_ref=f"project:{project.id}",
        metadata={"approval_id": approval.id},
    )
    await ctx.commit()
    return approval_out(approval, ctx.settings.web_url)


# ------------------------------------------------------------------------------------------ members
@router.post("/projects/{project_id}/members", response_model=MemberOut, status_code=201)
async def set_member(
    body: MemberSet,
    project_access: ProjectAccess = Depends(require_project_role(Role.OWNER, scope=Scope.PROJECT_ADMIN)),
    ctx: Ctx = Depends(get_ctx),
) -> MemberOut:
    membership = await projects.set_member(ctx.session, project_access.project, body, actor_id=ctx.principal.id)
    await ctx.audit(
        "project.member.set",
        project_id=project_access.project.id,
        subject_ref=f"principal:{membership.principal_id}",
        metadata={"role": membership.role.value, "additional_scopes": list(membership.additional_scopes)},
    )
    await ctx.commit()
    principal = await ctx.session.get(Principal, membership.principal_id)
    return member_out(membership, principal.display_name if principal else None)


@router.get("/projects/{project_id}/members", response_model=Page[MemberOut])
async def list_members(
    limit: int = LimitQuery,
    cursor: str | None = CursorQuery,
    project_access: ProjectAccess = Depends(require_project_role()),
    ctx: Ctx = Depends(get_ctx),
) -> Page[MemberOut]:
    stmt = select(Membership).where(Membership.project_id == project_access.project.id)
    rows, next_cursor = await paginate(ctx.session, stmt, Membership.id, limit=limit, cursor=cursor, descending=False)
    names = dict(
        (
            await ctx.session.execute(
                select(Principal.id, Principal.display_name).where(Principal.id.in_([m.principal_id for m in rows]))
            )
        ).all()
    )
    return Page[MemberOut](items=[member_out(m, names.get(m.principal_id)) for m in rows], next_cursor=next_cursor)


@router.delete("/projects/{project_id}/members/{principal_id}", status_code=204)
async def remove_member(
    principal_id: str,
    project_access: ProjectAccess = Depends(require_project_role(Role.OWNER, scope=Scope.PROJECT_ADMIN)),
    ctx: Ctx = Depends(get_ctx),
) -> Response:
    revoked = await projects.remove_member(ctx.session, project_access.project, principal_id)
    await ctx.audit(
        "project.member.remove",
        project_id=project_access.project.id,
        subject_ref=f"principal:{principal_id}",
        metadata={"revoked_token_count": len(revoked)},
    )
    await ctx.commit()
    return Response(status_code=204)


# ------------------------------------------------------------------------------------------ audit
@router.get("/projects/{project_id}/audit", response_model=Page[AuditEventOut])
async def list_audit(
    limit: int = LimitQuery,
    cursor: str | None = CursorQuery,
    project_access: ProjectAccess = Depends(require_project_role(scope=Scope.AUDIT_READ)),
    ctx: Ctx = Depends(get_ctx),
) -> Page[AuditEventOut]:
    stmt = select(AuditEvent).where(AuditEvent.chain_id == audit.chain_for(project_access.project.id))
    rows, next_cursor = await paginate(ctx.session, stmt, AuditEvent.seq, limit=limit, cursor=cursor)
    return Page[AuditEventOut](items=[audit_out(e) for e in rows], next_cursor=next_cursor)


@router.post("/projects/{project_id}/audit-exports", response_model=AuditExportOut, status_code=201)
async def export_audit(
    body: AuditExportCreate,
    project_access: ProjectAccess = Depends(require_project_role(scope=Scope.AUDIT_READ)),
    ctx: Ctx = Depends(get_ctx),
) -> AuditExportOut:
    """Verify the project's hash chain and store a JSONL export (sanitized metadata only) as an artifact."""
    project = project_access.project
    chain_id = audit.chain_for(project.id)
    verification = await audit.verify_chain(ctx.session, chain_id)
    stmt = select(AuditEvent).where(AuditEvent.chain_id == chain_id)
    if body.since is not None:
        stmt = stmt.where(AuditEvent.occurred_at >= body.since)
    if body.until is not None:
        stmt = stmt.where(AuditEvent.occurred_at < body.until)
    stmt = stmt.order_by(AuditEvent.seq).limit(MAX_AUDIT_EXPORT_EVENTS)
    lines: list[str] = []
    count = 0
    for event in (await ctx.session.execute(stmt)).scalars():
        record = {
            "chain_id": event.chain_id,
            "seq": event.seq,
            "prev_hash": event.prev_hash,
            "hash": event.hash,
            **audit_out(event).model_dump(mode="json"),
        }
        lines.append(json.dumps(record, sort_keys=True, separators=(",", ":")))
        count += 1
    header = {
        "export": audit.AUDIT_EXPORT_FORMAT,
        "project_id": project.id,
        "chain_verified": verification.ok,
        "head_hash": verification.head_hash,
        "event_count": count,
    }
    data = ("\n".join([json.dumps(header, sort_keys=True, separators=(",", ":")), *lines]) + "\n").encode("utf-8")
    artifact = await artifacts.store_internal(
        ctx.session,
        ports=ctx.state.ports,
        project_id=project.id,
        data=data,
        media_type="application/x-ndjson",
        classification=DataClassification.PROJECT_SANITIZED,
        role=ArtifactRole.REPORT,
        created_by=ctx.principal.id,
        original_name=f"audit-{project.slug}.jsonl",
    )
    export = AuditExport(
        id=new_id(),
        project_id=project.id,
        requested_by=ctx.principal.id,
        since=body.since,
        until=body.until,
        status="COMPLETED",
        artifact_id=artifact.id,
        event_count=count,
        head_hash=verification.head_hash,
        chain_verified=verification.ok,
    )
    ctx.session.add(export)
    await ctx.session.flush()
    await ctx.audit(
        "audit.export",
        project_id=project.id,
        subject_ref=f"audit_export:{export.id}",
        metadata={"event_count": count, "chain_verified": verification.ok},
    )
    await ctx.commit()
    return audit_export_out(export)


# ------------------------------------------------------------------------------------------ retention
@router.post("/projects/{project_id}/retention-runs", response_model=RetentionRunOut)
async def run_retention(
    body: RetentionRunCreate,
    project_access: ProjectAccess = Depends(require_project_role(Role.OWNER, scope=Scope.PROJECT_ADMIN)),
    ctx: Ctx = Depends(get_ctx),
) -> RetentionRunOut:
    """Apply the project's retention policy now (``dry_run`` reports without deleting); audited."""
    project = project_access.project
    if project.status != ProjectStatus.ACTIVE:
        raise ConflictError("project is being deleted; retention is part of the deletion job")
    result = await retention.run_retention(
        ctx.session, project_id=project.id, ports=ctx.state.ports, actor=ctx.principal.id, dry_run=body.dry_run
    )
    await ctx.commit()
    return result
