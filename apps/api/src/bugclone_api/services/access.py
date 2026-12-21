# SPDX-License-Identifier: Apache-2.0
"""Project-scoped authorization (FR-01, TH-07, T-01).

Resources in projects the principal cannot see are reported as ``NOT_FOUND`` with exactly the same
message as a truly missing resource, so cross-project identifiers are never disclosed. A visible project
with a missing scope yields ``FORBIDDEN``. Denials carry ``audit_project_id`` (a Python attribute, never
serialized) so the API layer can append a ``denied`` audit event to the owning project's chain.
"""

from __future__ import annotations

from dataclasses import dataclass

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from bugclone_api.db.base import Base
from bugclone_api.db.models import (
    Approval,
    Artifact,
    Capsule,
    Case,
    Membership,
    Project,
    Run,
    Source,
)
from bugclone_api.principal import AuthPrincipal
from bugclone_api.rbac import effective_project_scopes
from bugclone_domain.enums import ArtifactStatus, CaseState, DataClassification, ProjectStatus, Role, Scope
from bugclone_domain.errors import ConflictError, ForbiddenError, NotFoundError


@dataclass(frozen=True)
class ProjectAccess:
    project: Project
    role: Role | None
    scopes: frozenset[Scope]

    def has(self, scope: Scope) -> bool:
        return scope in self.scopes


def not_found(what: str, *, audit_project_id: str | None = None) -> NotFoundError:
    error = NotFoundError(f"{what} not found")
    error.audit_project_id = audit_project_id  # type: ignore[attr-defined]
    return error


def forbidden(scope: Scope, *, audit_project_id: str) -> ForbiddenError:
    error = ForbiddenError(f"missing required scope '{scope.value}' in this project", details={"scope": scope.value})
    error.audit_project_id = audit_project_id  # type: ignore[attr-defined]
    return error


async def membership_of(session: AsyncSession, project_id: str, principal_id: str) -> Membership | None:
    return (
        await session.execute(
            select(Membership).where(Membership.project_id == project_id, Membership.principal_id == principal_id)
        )
    ).scalar_one_or_none()


async def project_access(session: AsyncSession, principal: AuthPrincipal, project: Project) -> ProjectAccess | None:
    if project.status == ProjectStatus.DELETED or not principal.can_see_project(project.id):
        return None
    membership = await membership_of(session, project.id, principal.id)
    if membership is None and not principal.is_bootstrap_admin:
        return None
    role = membership.role if membership is not None else Role.OWNER
    scopes = effective_project_scopes(
        kind=principal.kind,
        token_scopes=principal.token_scopes,
        is_bootstrap_admin=principal.is_bootstrap_admin,
        role=role,
        additional_scopes=membership.additional_scopes if membership is not None else (),
    )
    return ProjectAccess(project=project, role=role, scopes=scopes)


async def require_project(
    session: AsyncSession,
    principal: AuthPrincipal,
    project_id: str,
    scope: Scope | None = None,
    *,
    what: str = "project",
    for_write: bool = False,
) -> ProjectAccess:
    project = await session.get(Project, project_id)
    if project is None:
        raise not_found(what)
    access = await project_access(session, principal, project)
    if access is None:
        raise not_found(what, audit_project_id=project.id)
    if scope is not None and scope not in access.scopes:
        raise forbidden(scope, audit_project_id=project.id)
    if for_write and project.status != ProjectStatus.ACTIVE:
        raise ConflictError("project is being deleted; no changes are accepted", details={"status": project.status})
    return access


async def _scoped(
    session: AsyncSession,
    principal: AuthPrincipal,
    model: type[Base],
    ident: str,
    project_id_of: str,
    scope: Scope | None,
    what: str,
    for_write: bool,
) -> tuple[object, ProjectAccess]:
    obj = await session.get(model, ident)
    if obj is None:
        raise not_found(what)
    project_id = getattr(obj, project_id_of)
    try:
        access = await require_project(session, principal, project_id, scope, what=what, for_write=for_write)
    except NotFoundError as exc:
        raise not_found(what, audit_project_id=project_id) from exc
    return obj, access


async def require_case(
    session: AsyncSession, principal: AuthPrincipal, case_id: str, scope: Scope | None, *, for_write: bool = False
) -> tuple[Case, ProjectAccess]:
    case, access = await _scoped(session, principal, Case, case_id, "project_id", scope, "case", for_write)
    assert isinstance(case, Case)
    if case.state == CaseState.DELETED:
        raise not_found("case")
    return case, access


async def require_run(
    session: AsyncSession, principal: AuthPrincipal, run_id: str, scope: Scope | None, *, for_write: bool = False
) -> tuple[Run, ProjectAccess]:
    run, access = await _scoped(session, principal, Run, run_id, "project_id", scope, "run", for_write)
    assert isinstance(run, Run)
    return run, access


async def require_source(
    session: AsyncSession, principal: AuthPrincipal, source_id: str, scope: Scope | None
) -> tuple[Source, ProjectAccess]:
    source, access = await _scoped(session, principal, Source, source_id, "project_id", scope, "source", False)
    assert isinstance(source, Source)
    return source, access


async def require_approval(
    session: AsyncSession, principal: AuthPrincipal, approval_id: str, scope: Scope | None
) -> tuple[Approval, ProjectAccess]:
    approval, access = await _scoped(session, principal, Approval, approval_id, "project_id", scope, "approval", False)
    assert isinstance(approval, Approval)
    return approval, access


async def require_capsule(
    session: AsyncSession, principal: AuthPrincipal, capsule_id: str, scope: Scope | None, *, for_write: bool = False
) -> tuple[Capsule, ProjectAccess]:
    capsule, access = await _scoped(session, principal, Capsule, capsule_id, "project_id", scope, "capsule", for_write)
    assert isinstance(capsule, Capsule)
    return capsule, access


RESTRICTED_CLASSIFICATIONS = frozenset({DataClassification.PROJECT_RESTRICTED, DataClassification.SECRET_REF})


async def require_artifact(
    session: AsyncSession,
    principal: AuthPrincipal,
    artifact_id: str,
    *,
    content: bool = False,
    scope: Scope = Scope.ARTIFACT_READ,
) -> tuple[Artifact, ProjectAccess]:
    """Metadata needs ``artifact:read``; content of restricted artifacts also needs ``artifact:restricted-read``."""
    artifact, access = await _scoped(session, principal, Artifact, artifact_id, "project_id", scope, "artifact", False)
    assert isinstance(artifact, Artifact)
    if artifact.status == ArtifactStatus.DELETED and content:
        raise not_found("artifact")
    if (
        content
        and artifact.classification in RESTRICTED_CLASSIFICATIONS
        and not access.has(Scope.ARTIFACT_RESTRICTED_READ)
    ):
        raise forbidden(Scope.ARTIFACT_RESTRICTED_READ, audit_project_id=artifact.project_id)
    return artifact, access


async def visible_project_ids(session: AsyncSession, principal: AuthPrincipal) -> list[str] | None:
    """Project ids the principal may list (``None`` = all, bootstrap admin with an unrestricted token)."""
    if principal.is_bootstrap_admin and principal.token_project_ids is None:
        return None
    ids = list(
        (await session.execute(select(Membership.project_id).where(Membership.principal_id == principal.id)))
        .scalars()
        .all()
    )
    if principal.is_bootstrap_admin and principal.token_project_ids is not None:
        ids = list(principal.token_project_ids)
    if principal.token_project_ids is not None:
        ids = [pid for pid in ids if pid in principal.token_project_ids]
    return ids
