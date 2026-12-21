# SPDX-License-Identifier: Apache-2.0
"""Retention job (§9.3, FP-32, FT-23): applies a project's ``RetentionPolicy`` to artifacts and metadata.

* Artifacts: ``PROJECT_RESTRICTED``/``SECRET_REF`` older than ``restricted_days`` and ``PROJECT_SANITIZED``
  older than ``sanitized_days`` (by ``created_at``, under the *current* policy) lose their bytes and are marked
  ``DELETED``; outstanding signed links stop working because downloads re-check the artifact status.
  ``PUBLIC_FIXTURE`` artifacts have no retention limit. Artifacts still used by a non-terminal run (linked
  to its case, referenced by its run spec or source snapshot, or the sanitized copy of such an artifact) are
  kept and counted in ``artifacts_kept_in_use``. One run handles at most ``batch`` artifacts;
  ``remaining_due`` reports the rest for the next run.
* Metadata older than ``metadata_days``: finished outbox messages (``DONE``/``DEAD``), webhook receipts and
  the run events of terminal runs. Run, case and approval rows stay (they carry no raw data) and audit
  events are never pruned: the audit log is an append-only hash chain.
* Every run (dry runs included) is recorded as a ``retention.run`` audit event.

Entry points: ``POST /projects/{id}/retention-runs`` (owner / ``project:admin``) and the operator job
``python -m bugclone_api retention`` (all active projects, e.g. from cron); ``prune_global`` also removes
expired idempotency records and project-less webhook receipts.
"""

from __future__ import annotations

from datetime import datetime, timedelta
from typing import Any

from sqlalchemy import and_, delete, func, or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from bugclone_api.db.models import (
    Artifact,
    CaseArtifact,
    IdempotencyRecord,
    OutboxMessage,
    Project,
    Run,
    RunEvent,
    RunSpec,
    Source,
    WebhookReceipt,
)
from bugclone_api.ports import Ports
from bugclone_api.services import artifacts as artifact_service
from bugclone_api.services import audit, outbox
from bugclone_api.services._common import utcnow
from bugclone_domain.enums import ArtifactStatus, DataClassification, ProjectStatus
from bugclone_domain.errors import NotFoundError
from bugclone_domain.models.api import RetentionRunOut
from bugclone_domain.models.policy import ProjectPolicy
from bugclone_domain.state import RUN_TERMINAL

#: Artifacts handled per run; the rest is reported as ``remaining_due``.
RETENTION_BATCH = 500
_RESTRICTED = (DataClassification.PROJECT_RESTRICTED, DataClassification.SECRET_REF)


def cutoffs_for(policy: ProjectPolicy, now: datetime) -> dict[str, datetime]:
    retention = policy.retention
    return {
        "restricted": now - timedelta(days=retention.restricted_days),
        "sanitized": now - timedelta(days=retention.sanitized_days),
        "metadata": now - timedelta(days=retention.metadata_days),
    }


async def artifacts_in_use(session: AsyncSession, project_id: str) -> set[str]:
    """Artifact ids a non-terminal run of the project may still read."""
    active = (
        await session.execute(
            select(Run.case_id, Run.run_spec_id).where(
                Run.project_id == project_id, Run.status.not_in(list(RUN_TERMINAL))
            )
        )
    ).all()
    if not active:
        return set()
    case_ids = sorted({row.case_id for row in active})
    spec_ids = sorted({row.run_spec_id for row in active})
    used: set[str] = set(
        (await session.execute(select(CaseArtifact.artifact_id).where(CaseArtifact.case_id.in_(case_ids))))
        .scalars()
        .all()
    )
    specs = (await session.execute(select(RunSpec).where(RunSpec.id.in_(spec_ids)))).scalars().all()
    source_ids = sorted({spec.source_id for spec in specs if spec.source_id})
    for spec in specs:
        used.update(
            ref
            for ref in (spec.app_spec_artifact_id, spec.oracle_spec_artifact_id, spec.policy_artifact_id)
            if ref is not None
        )
    if source_ids:
        used.update(
            ref
            for ref in (
                await session.execute(select(Source.snapshot_artifact_id).where(Source.id.in_(source_ids)))
            ).scalars()
            if ref is not None
        )
    if used:
        used.update(
            ref
            for ref in (
                await session.execute(select(Artifact.sanitized_artifact_id).where(Artifact.id.in_(sorted(used))))
            ).scalars()
            if ref is not None
        )
    return used


def _due_clause(project_id: str, cutoffs: dict[str, datetime]) -> Any:
    return and_(
        Artifact.project_id == project_id,
        Artifact.status != ArtifactStatus.DELETED,
        or_(
            and_(Artifact.classification.in_(_RESTRICTED), Artifact.created_at <= cutoffs["restricted"]),
            and_(
                Artifact.classification == DataClassification.PROJECT_SANITIZED,
                Artifact.created_at <= cutoffs["sanitized"],
            ),
        ),
    )


async def _count(session: AsyncSession, stmt: Any) -> int:
    return int((await session.execute(select(func.count()).select_from(stmt.subquery()))).scalar_one())


async def _prune(session: AsyncSession, project_id: str, cutoff: datetime, *, dry_run: bool) -> dict[str, int]:
    finished_outbox = select(OutboxMessage.id).where(
        OutboxMessage.project_id == project_id,
        OutboxMessage.status.in_([outbox.DONE, outbox.DEAD]),
        OutboxMessage.created_at <= cutoff,
    )
    receipts = select(WebhookReceipt.id).where(
        WebhookReceipt.project_id == project_id, WebhookReceipt.received_at <= cutoff
    )
    terminal_runs = select(Run.id).where(Run.project_id == project_id, Run.status.in_(list(RUN_TERMINAL)))
    events = select(RunEvent.run_id, RunEvent.seq).where(
        RunEvent.run_id.in_(terminal_runs), RunEvent.occurred_at <= cutoff
    )
    counts = {
        "outbox_messages": await _count(session, finished_outbox),
        "webhook_receipts": await _count(session, receipts),
        "run_events": await _count(session, events),
    }
    if not dry_run:
        await session.execute(
            delete(OutboxMessage)
            .where(OutboxMessage.id.in_(finished_outbox))
            .execution_options(synchronize_session=False)
        )
        await session.execute(
            delete(WebhookReceipt).where(WebhookReceipt.id.in_(receipts)).execution_options(synchronize_session=False)
        )
        await session.execute(
            delete(RunEvent)
            .where(RunEvent.run_id.in_(terminal_runs), RunEvent.occurred_at <= cutoff)
            .execution_options(synchronize_session=False)
        )
    return counts


async def run_retention(
    session: AsyncSession,
    *,
    project_id: str,
    ports: Ports,
    actor: str | None,
    dry_run: bool = False,
    now: datetime | None = None,
    batch: int = RETENTION_BATCH,
) -> RetentionRunOut:
    """Apply the project's retention policy once (in the caller's transaction) and audit the result."""
    started = utcnow()
    project = await session.get(Project, project_id)
    if project is None or project.status == ProjectStatus.DELETED:
        raise NotFoundError("project not found")
    reference = now or started
    cutoffs = cutoffs_for(ProjectPolicy.model_validate(project.policy), reference)
    due_clause = _due_clause(project_id, cutoffs)
    in_use = await artifacts_in_use(session, project_id)
    due_ids = list(
        (await session.execute(select(Artifact.id).where(due_clause).order_by(Artifact.created_at, Artifact.id)))
        .scalars()
        .all()
    )
    kept = sum(1 for artifact_id in due_ids if artifact_id in in_use)
    todo = [artifact_id for artifact_id in due_ids if artifact_id not in in_use]
    selected, remaining = todo[:batch], max(0, len(todo) - batch)
    deleted = removed_bytes = 0
    for artifact_id in selected:
        artifact = await session.get(Artifact, artifact_id)
        if artifact is None:
            continue
        deleted += 1
        if not dry_run:
            if await artifact_service.mark_deleted(session, artifact, ports=ports):
                removed_bytes += artifact.bytes
        elif artifact.status != ArtifactStatus.REJECTED:
            removed_bytes += artifact.bytes
    pruned = await _prune(session, project_id, cutoffs["metadata"], dry_run=dry_run)
    finished = utcnow()
    event = await audit.record(
        session,
        operation="retention.run",
        project_id=project_id,
        principal_id=actor,
        subject_ref=f"project:{project_id}",
        metadata={
            "dry_run": dry_run,
            "artifacts_deleted": deleted,
            "artifacts_kept_in_use": kept,
            "bytes_removed": removed_bytes,
            "remaining_due": remaining,
            "metadata_rows_pruned": pruned,
        },
    )
    return RetentionRunOut(
        project_id=project_id,
        dry_run=dry_run,
        started_at=started,
        finished_at=finished,
        artifacts_deleted=deleted,
        artifacts_kept_in_use=kept,
        bytes_removed=removed_bytes,
        metadata_rows_pruned=pruned,
        cutoffs=cutoffs,
        remaining_due=remaining,
        audit_event_id=event.id,
    )


async def prune_global(
    session: AsyncSession, *, idempotency_ttl: timedelta, metadata_days: int, now: datetime | None = None
) -> dict[str, int]:
    """Project-less metadata: expired idempotency records and webhook receipts without a project."""
    reference = now or utcnow()
    expired = select(IdempotencyRecord.id).where(IdempotencyRecord.created_at <= reference - idempotency_ttl)
    orphan = select(WebhookReceipt.id).where(
        WebhookReceipt.project_id.is_(None), WebhookReceipt.received_at <= reference - timedelta(days=metadata_days)
    )
    counts = {
        "idempotency_records": await _count(session, expired),
        "webhook_receipts": await _count(session, orphan),
    }
    await session.execute(
        delete(IdempotencyRecord).where(IdempotencyRecord.id.in_(expired)).execution_options(synchronize_session=False)
    )
    await session.execute(
        delete(WebhookReceipt).where(WebhookReceipt.id.in_(orphan)).execution_options(synchronize_session=False)
    )
    return counts


async def active_project_ids(session: AsyncSession) -> list[str]:
    return list(
        (
            await session.execute(
                select(Project.id).where(Project.status == ProjectStatus.ACTIVE).order_by(Project.created_at)
            )
        )
        .scalars()
        .all()
    )
