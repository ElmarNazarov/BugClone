# SPDX-License-Identifier: Apache-2.0
"""Cases and case evidence links (FR-02, FR-03, FR-04, §6.1)."""

from __future__ import annotations

from collections.abc import Sequence

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from bugclone_api.db.models import Artifact, Case, CaseArtifact, Project, Source
from bugclone_api.errors import IdempotencyConflictError, PayloadTooLargeError, VersionConflictError
from bugclone_api.ports import TextRedactor
from bugclone_api.services import audit, outbox
from bugclone_api.services._common import utcnow
from bugclone_domain.canonical import content_hash
from bugclone_domain.enums import ApprovalType, ArtifactStatus, CaseState, ProjectStatus
from bugclone_domain.errors import ConflictError, NotFoundError, PolicyDeniedError
from bugclone_domain.ids import new_id
from bugclone_domain.models.api import CaseAttach, CaseCreate, CasePatch
from bugclone_domain.models.approvals import ApprovalScope
from bugclone_domain.models.policy import ProjectPolicy

ATTACHABLE = frozenset({ArtifactStatus.QUARANTINED, ArtifactStatus.VALIDATED, ArtifactStatus.PUBLISHED})
CLOSED_STATES = frozenset({CaseState.DELETING, CaseState.DELETED})


def _sanitize_description(text: str | None, redactor: TextRedactor) -> tuple[str | None, int]:
    if text is None:
        return None, 0
    return redactor(text)


async def _check_source(session: AsyncSession, project_id: str, source_id: str | None) -> None:
    if source_id is None:
        return
    source = await session.get(Source, source_id)
    if source is None or source.project_id != project_id:
        raise NotFoundError("source not found")


async def create(
    session: AsyncSession,
    *,
    project: Project,
    created_by: str,
    request: CaseCreate,
    redactor: TextRedactor,
) -> tuple[Case, bool]:
    """Create a case (idempotent on project + ``idempotency_key``); returns ``(case, created)``."""
    req_hash = content_hash(request.model_dump(mode="json", exclude={"idempotency_key"}))
    if request.idempotency_key:
        existing = (
            await session.execute(
                select(Case).where(Case.project_id == project.id, Case.idempotency_key == request.idempotency_key)
            )
        ).scalar_one_or_none()
        if existing is not None:
            if existing.request_hash == req_hash:
                return existing, False
            raise IdempotencyConflictError(
                "idempotency key was already used for a different case", details={"case_id": existing.id}
            )
    if project.status != ProjectStatus.ACTIVE:
        raise ConflictError("project is being deleted")
    policy = ProjectPolicy.model_validate(project.policy)
    if request.run_profile not in policy.allowed_profiles:
        raise PolicyDeniedError(f"run profile {request.run_profile.value} is not allowed by the project policy")
    if request.external_provider_allowed and not policy.external_provider_allowed:
        raise PolicyDeniedError("the project policy does not allow external model providers")
    await _check_source(session, project.id, request.source_id)
    description, redactions = _sanitize_description(request.description, redactor)
    case = Case(
        id=new_id(),
        project_id=project.id,
        title=redactor(request.title)[0][:300],
        description_sanitized=description,
        redaction_count=redactions,
        category=request.category,
        expected=request.expected.model_dump(mode="json") if request.expected else None,
        observed=request.observed.model_dump(mode="json") if request.observed else None,
        source_id=request.source_id,
        run_profile=request.run_profile,
        data_mode=request.data_mode,
        budgets=(request.budgets or policy.budgets).model_dump(mode="json"),
        external_provider_allowed=request.external_provider_allowed,
        state=CaseState.DRAFT,
        idempotency_key=request.idempotency_key,
        request_hash=req_hash,
        created_by=created_by,
    )
    session.add(case)
    await session.flush()
    return case, True


async def patch(session: AsyncSession, case: Case, request: CasePatch, *, redactor: TextRedactor) -> Case:
    if case.version != request.expected_version:
        raise VersionConflictError(
            "case was modified; reload and retry",
            details={"expected": request.expected_version, "actual": case.version},
        )
    if case.state in CLOSED_STATES:
        raise ConflictError(f"case is {case.state.value}")
    fields = request.model_dump(exclude_unset=True, exclude={"expected_version"})
    if "title" in fields and request.title is not None:
        case.title = redactor(request.title)[0][:300]
    if "description" in fields:
        case.description_sanitized, case.redaction_count = _sanitize_description(request.description, redactor)
    if "category" in fields and request.category is not None:
        case.category = request.category
    if "expected" in fields:
        case.expected = request.expected.model_dump(mode="json") if request.expected else None
    if "observed" in fields:
        case.observed = request.observed.model_dump(mode="json") if request.observed else None
    if "source_id" in fields:
        await _check_source(session, case.project_id, request.source_id)
        case.source_id = request.source_id
    if "data_mode" in fields and request.data_mode is not None:
        case.data_mode = request.data_mode
    if "budgets" in fields and request.budgets is not None:
        case.budgets = request.budgets.model_dump(mode="json")
    if case.state == CaseState.NEEDS_INPUT:
        case.state = CaseState.DRAFT
    await session.flush()
    return case


async def attached_bytes(session: AsyncSession, case_id: str) -> int:
    total = (
        await session.execute(
            select(func.coalesce(func.sum(Artifact.bytes), 0))
            .select_from(CaseArtifact)
            .join(Artifact, Artifact.id == CaseArtifact.artifact_id)
            .where(CaseArtifact.case_id == case_id)
        )
    ).scalar_one()
    return int(total or 0)


async def attach(
    session: AsyncSession,
    *,
    case: Case,
    request: CaseAttach,
    attached_by: str,
    policy: ProjectPolicy,
) -> tuple[CaseArtifact, Artifact, bool]:
    """Append-only link; artifact and case must be in the same project (else 404, no disclosure)."""
    if case.state in CLOSED_STATES:
        raise ConflictError(f"case is {case.state.value}")
    artifact = await session.get(Artifact, request.artifact_id)
    if artifact is None or artifact.project_id != case.project_id:
        raise NotFoundError("artifact not found")
    if artifact.status not in ATTACHABLE:
        raise ConflictError(
            f"artifact is {artifact.status.value} and cannot be attached", details={"status": artifact.status.value}
        )
    existing = (
        await session.execute(
            select(CaseArtifact).where(
                CaseArtifact.case_id == case.id,
                CaseArtifact.artifact_id == artifact.id,
                CaseArtifact.role == request.role,
            )
        )
    ).scalar_one_or_none()
    if existing is not None:
        return existing, artifact, False
    already_linked = (
        await session.execute(
            select(CaseArtifact.id).where(CaseArtifact.case_id == case.id, CaseArtifact.artifact_id == artifact.id)
        )
    ).first()
    limit = policy.uploads.max_case_mib * 1024 * 1024
    if already_linked is None and await attached_bytes(session, case.id) + artifact.bytes > limit:
        raise PayloadTooLargeError(
            "case raw input limit exceeded", details={"limit_bytes": limit, "artifact_bytes": artifact.bytes}
        )
    link = CaseArtifact(
        id=new_id(),
        case_id=case.id,
        artifact_id=artifact.id,
        role=request.role,
        locator=request.locator,
        attached_by=attached_by,
    )
    session.add(link)
    await session.flush()
    return link, artifact, True


async def artifact_count(session: AsyncSession, case_id: str) -> int:
    return (await artifact_counts(session, [case_id]))[case_id]


async def artifact_counts(session: AsyncSession, case_ids: Sequence[str]) -> dict[str, int]:
    """Distinct attached artifacts of several cases in one query (list pages must not query per case)."""
    counts = dict.fromkeys(case_ids, 0)
    if not counts:
        return counts
    rows = await session.execute(
        select(CaseArtifact.case_id, func.count(func.distinct(CaseArtifact.artifact_id)))
        .where(CaseArtifact.case_id.in_(list(counts)))
        .group_by(CaseArtifact.case_id)
    )
    for case_id, count in rows.all():
        counts[case_id] = int(count)
    return counts


async def start_deletion(session: AsyncSession, case: Case, *, actor_id: str, approval_id: str) -> Case:
    """Case deletion after an approved DELETE_CASE: state DELETING + ``case.delete`` job (same transaction)."""
    if case.state == CaseState.DELETED:
        raise NotFoundError("case not found")
    case.state = CaseState.DELETING
    await session.flush()
    await outbox.add(
        session,
        event_type="case.delete",
        aggregate_type="case",
        aggregate_id=case.id,
        dedup_key=f"case.delete:{case.id}",
        project_id=case.project_id,
        payload={"case_id": case.id, "approval_id": approval_id, "requested_by": actor_id},
    )
    await audit.record(
        session,
        operation="case.delete.started",
        project_id=case.project_id,
        principal_id=actor_id,
        subject_ref=f"case:{case.id}",
        metadata={"approval_id": approval_id, "at": utcnow().isoformat()},
    )
    return case


def delete_scope(case: Case) -> ApprovalScope:
    return ApprovalScope(
        approval_type=ApprovalType.DELETE_CASE,
        project_id=case.project_id,
        case_id=case.id,
        spec_hash=content_hash({"action": "delete_case", "case_id": case.id}),
        action="delete_case",
        materials=[case.id],
        expected_effect="delete the case, its derived evidence, case-only artifacts and capsules",
    )
