# SPDX-License-Identifier: Apache-2.0
"""Projects and memberships (FR-01, §3.1)."""

from __future__ import annotations

import re

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from bugclone_api.db.models import Membership, Principal, Project, ServiceToken
from bugclone_api.errors import VersionConflictError
from bugclone_api.services import audit, outbox
from bugclone_api.services._common import utcnow
from bugclone_domain.canonical import content_hash
from bugclone_domain.enums import ApprovalType, PrincipalKind, ProjectStatus, Role, RunProfile, Scope
from bugclone_domain.errors import ConflictError, NotFoundError, PolicyDeniedError, ValidationFailedError
from bugclone_domain.ids import new_id
from bugclone_domain.models.api import MemberSet, ProjectCreate, ProjectPatch
from bugclone_domain.models.approvals import ApprovalScope
from bugclone_domain.models.policy import ProjectPolicy

_SLUG_STRIP = re.compile(r"[^a-z0-9\-]+")


def slugify(name: str) -> str:
    slug = _SLUG_STRIP.sub("-", name.lower()).strip("-")
    slug = re.sub(r"-{2,}", "-", slug)[:50] or "project"
    if not slug[0].isalnum():
        slug = "p" + slug
    return slug


def validate_policy(policy: ProjectPolicy, profile: RunProfile | None = None) -> None:
    if policy.default_profile not in policy.allowed_profiles:
        raise ValidationFailedError("policy.default_profile must be one of policy.allowed_profiles")
    if policy.require_hardened and policy.default_profile == RunProfile.LOCAL_TRUSTED:
        raise ValidationFailedError("policy.require_hardened forbids the local_trusted default profile")
    if profile is not None and profile not in policy.allowed_profiles:
        raise PolicyDeniedError(f"profile {profile.value} is not allowed by the project policy")


async def _unique_slug(session: AsyncSession, base: str) -> str:
    candidate = base
    for _ in range(50):
        taken = (await session.execute(select(Project.id).where(Project.slug == candidate))).scalar_one_or_none()
        if taken is None:
            return candidate
        candidate = f"{base[:50]}-{new_id()[-6:]}"
    raise ConflictError("could not allocate a unique project slug")


async def create(session: AsyncSession, *, owner_id: str, request: ProjectCreate) -> Project:
    if request.policy is not None:
        policy = request.policy
    else:
        policy = ProjectPolicy(default_profile=request.profile)
        if request.profile not in policy.allowed_profiles:
            policy = policy.model_copy(update={"allowed_profiles": [*policy.allowed_profiles, request.profile]})
    validate_policy(policy, request.profile)
    if request.slug:
        exists = (await session.execute(select(Project.id).where(Project.slug == request.slug))).scalar_one_or_none()
        if exists is not None:
            raise ConflictError("project slug already in use", details={"slug": request.slug})
        slug = request.slug
    else:
        slug = await _unique_slug(session, slugify(request.name))
    project = Project(
        id=new_id(),
        slug=slug,
        name=request.name,
        profile=request.profile,
        policy_version=policy.policy_version,
        policy=policy.model_dump(mode="json"),
        owner_id=owner_id,
        status=ProjectStatus.ACTIVE,
    )
    session.add(project)
    await session.flush()
    session.add(
        Membership(id=new_id(), project_id=project.id, principal_id=owner_id, role=Role.OWNER, created_by=owner_id)
    )
    await session.flush()
    return project


async def patch(session: AsyncSession, project: Project, request: ProjectPatch, *, expected_version: int) -> Project:
    if project.version != expected_version:
        raise VersionConflictError(
            "project was modified; reload and retry", details={"expected": expected_version, "actual": project.version}
        )
    if project.status != ProjectStatus.ACTIVE:
        raise ConflictError("project is being deleted")
    if request.name is not None:
        project.name = request.name
    if request.policy is not None:
        validate_policy(request.policy)
        new_version = project.policy_version + 1
        project.policy = request.policy.model_copy(update={"policy_version": new_version}).model_dump(mode="json")
        project.policy_version = new_version
    await session.flush()
    return project


async def owner_count(session: AsyncSession, project_id: str) -> int:
    return int(
        (
            await session.execute(
                select(func.count())
                .select_from(Membership)
                .where(Membership.project_id == project_id, Membership.role == Role.OWNER)
            )
        ).scalar_one()
    )


async def set_member(session: AsyncSession, project: Project, request: MemberSet, *, actor_id: str) -> Membership:
    principal = await session.get(Principal, request.principal_id)
    if principal is None or principal.disabled_at is not None:
        raise NotFoundError("principal not found")
    if principal.kind == PrincipalKind.SERVICE and request.role == Role.OWNER:
        raise PolicyDeniedError("service principals cannot be project owners")
    extra = [s.value for s in request.additional_scopes if s != Scope.WORKERS_ADMIN]
    if principal.kind == PrincipalKind.SERVICE:
        extra = [s for s in extra if s != Scope.APPROVAL_DECIDE.value]
    membership = (
        await session.execute(
            select(Membership).where(Membership.project_id == project.id, Membership.principal_id == principal.id)
        )
    ).scalar_one_or_none()
    if membership is None:
        membership = Membership(
            id=new_id(),
            project_id=project.id,
            principal_id=principal.id,
            role=request.role,
            additional_scopes=extra,
            created_by=actor_id,
        )
        session.add(membership)
    else:
        if membership.role == Role.OWNER and request.role != Role.OWNER and await owner_count(session, project.id) <= 1:
            raise ConflictError("a project must keep at least one owner")
        membership.role = request.role
        membership.additional_scopes = extra
    await session.flush()
    return membership


async def remove_member(session: AsyncSession, project: Project, principal_id: str) -> list[str]:
    """Remove a membership; revokes service tokens that were restricted to this project only."""
    membership = (
        await session.execute(
            select(Membership).where(Membership.project_id == project.id, Membership.principal_id == principal_id)
        )
    ).scalar_one_or_none()
    if membership is None:
        raise NotFoundError("member not found")
    if membership.role == Role.OWNER and await owner_count(session, project.id) <= 1:
        raise ConflictError("a project must keep at least one owner")
    await session.delete(membership)
    revoked: list[str] = []
    tokens = (
        await session.execute(
            select(ServiceToken).where(ServiceToken.principal_id == principal_id, ServiceToken.revoked_at.is_(None))
        )
    ).scalars()
    now = utcnow()
    for token in tokens:
        if token.project_ids and set(token.project_ids) == {project.id}:
            token.revoked_at = now
            revoked.append(token.id)
    await session.flush()
    return revoked


async def start_deletion(session: AsyncSession, project: Project, *, actor_id: str, approval_id: str) -> Project:
    """Project deletion after an approved DELETE_PROJECT: status DELETING, links/tokens revoked, job queued."""
    if project.status == ProjectStatus.DELETED:
        raise NotFoundError("project not found")
    project.status = ProjectStatus.DELETING
    now = utcnow()
    tokens = (await session.execute(select(ServiceToken).where(ServiceToken.revoked_at.is_(None)))).scalars()
    for token in tokens:
        if token.project_ids and set(token.project_ids) == {project.id}:
            token.revoked_at = now
    await session.flush()
    await outbox.add(
        session,
        event_type="project.delete",
        aggregate_type="project",
        aggregate_id=project.id,
        dedup_key=f"project.delete:{project.id}",
        project_id=project.id,
        payload={"project_id": project.id, "approval_id": approval_id, "requested_by": actor_id},
    )
    await audit.record(
        session,
        operation="project.delete.started",
        project_id=project.id,
        principal_id=actor_id,
        subject_ref=f"project:{project.id}",
        metadata={"approval_id": approval_id},
    )
    return project


def delete_scope(project: Project) -> ApprovalScope:
    return ApprovalScope(
        approval_type=ApprovalType.DELETE_PROJECT,
        project_id=project.id,
        spec_hash=content_hash({"action": "delete_project", "project_id": project.id}),
        action="delete_project",
        materials=[project.id],
        expected_effect="delete the project, its cases, runs, artifacts and capsules (audit log is retained)",
    )
