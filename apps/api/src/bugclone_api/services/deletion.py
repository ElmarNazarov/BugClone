"""Approved deletions (FR-44, NFR-21): executed by workers from ``case.delete`` / ``project.delete`` jobs.

Deletion is staged: active runs are cancelled first (the job reports ``pending`` and is retried by the
outbox backoff until runs are terminal), then case-exclusive artifacts and capsule archives are removed
from the store, derived evidence rows are removed and free-text fields are scrubbed. Audit events are
append-only and are kept (they contain only sanitized metadata).
"""

from __future__ import annotations

from dataclasses import dataclass, field

from sqlalchemy import delete, func, select
from sqlalchemy.ext.asyncio import AsyncSession

from bugclone_api.db.models import (
    Artifact,
    Capsule,
    Case,
    CaseArtifact,
    Hypothesis,
    Membership,
    Observation,
    Project,
    Run,
    ServiceToken,
    Source,
)
from bugclone_api.ports import Ports
from bugclone_api.services import artifacts as artifact_service
from bugclone_api.services import audit, runs
from bugclone_api.services._common import utcnow
from bugclone_domain.enums import ArtifactStatus, CaseState, ProjectStatus
from bugclone_domain.errors import ConflictError, NotFoundError
from bugclone_domain.state import RUN_TERMINAL


@dataclass
class DeletionResult:
    done: bool
    cancelled_runs: list[str] = field(default_factory=list)
    deleted_artifacts: int = 0
    bytes_removed: int = 0
    pending_reason: str | None = None


async def _cancel_active_runs(session: AsyncSession, run_ids: list[str], actor: str) -> list[str]:
    cancelled: list[str] = []
    for run_id in run_ids:
        run = await runs.get_run(session, run_id)
        if run.status not in RUN_TERMINAL:
            await runs.request_cancel(session, run_id, actor=actor, reason="deletion requested")
            cancelled.append(run_id)
    return cancelled


async def _delete_artifact(session: AsyncSession, artifact: Artifact, ports: Ports, result: DeletionResult) -> None:
    if artifact.status == ArtifactStatus.DELETED:
        return
    if await artifact_service.mark_deleted(session, artifact, ports=ports):
        result.bytes_removed += artifact.bytes
    result.deleted_artifacts += 1


async def process_case_deletion(session: AsyncSession, *, case_id: str, ports: Ports, actor: str) -> DeletionResult:
    case = await session.get(Case, case_id, populate_existing=True)
    if case is None:
        raise NotFoundError("case not found")
    if case.state == CaseState.DELETED:
        return DeletionResult(done=True)
    if case.state != CaseState.DELETING:
        raise ConflictError("case deletion was not approved", details={"state": case.state.value})
    result = DeletionResult(done=False)
    run_ids = list((await session.execute(select(Run.id).where(Run.case_id == case.id))).scalars().all())
    result.cancelled_runs = await _cancel_active_runs(session, run_ids, actor)
    still_active = (
        await session.execute(
            select(func.count()).select_from(Run).where(Run.case_id == case.id, Run.status.not_in(list(RUN_TERMINAL)))
        )
    ).scalar_one()
    if still_active:
        result.pending_reason = f"{still_active} run(s) still cancelling"
        return result

    # capsules of this case: revoke and remove archives
    for capsule in (await session.execute(select(Capsule).where(Capsule.case_id == case.id))).scalars():
        capsule.revoked_at = capsule.revoked_at or utcnow()
        if capsule.capsule_artifact_id:
            artifact = await session.get(Artifact, capsule.capsule_artifact_id)
            if artifact is not None:
                await _delete_artifact(session, artifact, ports, result)

    # artifacts attached only to this case (shared ones and source snapshots stay with the project)
    linked = list(
        (await session.execute(select(CaseArtifact.artifact_id).where(CaseArtifact.case_id == case.id))).scalars().all()
    )
    snapshot_ids = set((await session.execute(select(Source.snapshot_artifact_id))).scalars().all())
    for artifact_id in sorted(set(linked)):
        other_links = (
            await session.execute(
                select(func.count())
                .select_from(CaseArtifact)
                .where(CaseArtifact.artifact_id == artifact_id, CaseArtifact.case_id != case.id)
            )
        ).scalar_one()
        if other_links or artifact_id in snapshot_ids:
            continue
        artifact = await session.get(Artifact, artifact_id)
        if artifact is not None:
            await _delete_artifact(session, artifact, ports, result)

    await session.execute(delete(Observation).where(Observation.case_id == case.id))
    await session.execute(delete(Hypothesis).where(Hypothesis.case_id == case.id))
    case.title = "[deleted]"
    case.description_sanitized = None
    case.expected = None
    case.observed = None
    case.state = CaseState.DELETED
    case.deleted_at = utcnow()
    await session.flush()
    await audit.record(
        session,
        operation="case.deleted",
        project_id=case.project_id,
        principal_id=actor,
        subject_ref=f"case:{case.id}",
        metadata={"deleted_artifacts": result.deleted_artifacts, "bytes_removed": result.bytes_removed},
    )
    result.done = True
    return result


async def process_project_deletion(
    session: AsyncSession, *, project_id: str, ports: Ports, actor: str
) -> DeletionResult:
    project = await session.get(Project, project_id, populate_existing=True)
    if project is None:
        raise NotFoundError("project not found")
    if project.status == ProjectStatus.DELETED:
        return DeletionResult(done=True)
    if project.status != ProjectStatus.DELETING:
        raise ConflictError("project deletion was not approved", details={"status": project.status.value})
    total = DeletionResult(done=False)
    for case in (await session.execute(select(Case).where(Case.project_id == project.id))).scalars().all():
        if case.state != CaseState.DELETED:
            case.state = CaseState.DELETING
            await session.flush()
            partial = await process_case_deletion(session, case_id=case.id, ports=ports, actor=actor)
            total.cancelled_runs.extend(partial.cancelled_runs)
            total.deleted_artifacts += partial.deleted_artifacts
            total.bytes_removed += partial.bytes_removed
            if not partial.done:
                total.pending_reason = partial.pending_reason
                return total
    for artifact in (await session.execute(select(Artifact).where(Artifact.project_id == project.id))).scalars():
        await _delete_artifact(session, artifact, ports, total)
    now = utcnow()
    for token in (await session.execute(select(ServiceToken).where(ServiceToken.revoked_at.is_(None)))).scalars():
        if token.project_ids and project.id in token.project_ids:
            remaining = [pid for pid in token.project_ids if pid != project.id]
            if remaining:
                token.project_ids = remaining
            else:
                token.revoked_at = now
    await session.execute(delete(Membership).where(Membership.project_id == project.id))
    project.status = ProjectStatus.DELETED
    project.deleted_at = now
    project.name = "[deleted]"
    project.slug = f"deleted-{project.id}"[:63]
    await session.flush()
    await audit.record(
        session,
        operation="project.deleted",
        project_id=project.id,
        principal_id=actor,
        subject_ref=f"project:{project.id}",
        metadata={"deleted_artifacts": total.deleted_artifacts, "bytes_removed": total.bytes_removed},
    )
    total.done = True
    return total
