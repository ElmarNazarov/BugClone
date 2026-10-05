"""Repro capsules: request, record build, gated export, replay and verify-fix runs (FR-27..FR-31, §11).

The capsule bytes are produced by a worker (``capsule.build`` outbox message -> ``bugclone_capsule``).
When the build is recorded, an ``EXPORT_CAPSULE`` approval bound to the manifest hash is requested; the
capsule artifact can only be downloaded after a human approves it, and the single-use approval is
consumed by the download (TH-11).
"""

from __future__ import annotations

from typing import Any

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from bugclone_api.db.models import Approval, Artifact, Capsule, Case, Project, Run, Source
from bugclone_api.errors import IdempotencyConflictError
from bugclone_api.services import approvals, outbox, runs
from bugclone_domain.canonical import content_hash
from bugclone_domain.enums import (
    ApprovalStatus,
    ApprovalType,
    CapsuleVariant,
    CapsuleVerificationState,
    ExportGate,
    RunKind,
    RunStatus,
    Verdict,
)
from bugclone_domain.errors import (
    ApprovalRequiredError,
    ConflictError,
    InvalidStateTransition,
    NotFoundError,
    PolicyDeniedError,
    ValidationFailedError,
)
from bugclone_domain.ids import new_id
from bugclone_domain.models.api import CapsuleCreate, CapsuleOut, ReplayRequest, VerifyFixRequest
from bugclone_domain.models.approvals import ApprovalScope
from bugclone_domain.models.capsule import CapsuleManifest
from bugclone_domain.models.common import Budgets
from bugclone_domain.models.policy import ProjectPolicy

_VERIFICATION_BY_VERDICT: dict[Verdict, CapsuleVerificationState] = {
    Verdict.VERIFIED_REPRODUCTION: CapsuleVerificationState.VERIFIED,
    Verdict.SYMPTOM_REPRODUCED: CapsuleVerificationState.QUALIFIED,
    Verdict.FLAKY: CapsuleVerificationState.QUALIFIED,
    Verdict.CANDIDATE: CapsuleVerificationState.QUALIFIED,
}


def _request_hash(run_id: str, body: CapsuleCreate) -> str:
    return content_hash({"run_id": run_id, **body.model_dump(mode="json", exclude={"idempotency_key"})})


async def request(
    session: AsyncSession,
    *,
    run: Run,
    project: Project,
    created_by: str,
    body: CapsuleCreate,
) -> tuple[Capsule, bool]:
    """Queue a capsule build for a COMPLETED run (idempotent per project + key)."""
    req_hash = _request_hash(run.id, body)
    existing = (
        await session.execute(
            select(Capsule).where(Capsule.project_id == project.id, Capsule.idempotency_key == body.idempotency_key)
        )
    ).scalar_one_or_none()
    if existing is not None:
        if existing.request_hash == req_hash:
            return existing, False
        raise IdempotencyConflictError(
            "idempotency key was already used for a different capsule request", details={"capsule_id": existing.id}
        )
    if run.status != RunStatus.COMPLETED:
        raise InvalidStateTransition(
            f"capsules can only be built from COMPLETED runs (run is {run.status.value})",
            details={"run_id": run.id, "status": run.status.value},
        )
    include_source = body.include_source or body.variant == CapsuleVariant.SOURCE_INCLUDED
    policy = ProjectPolicy.model_validate(project.policy)
    if include_source and not policy.allow_private_source_export:
        raise PolicyDeniedError(
            "project policy forbids exporting private source in capsules; use a SOURCE_REFERENCE capsule",
            details={"policy": "allow_private_source_export"},
        )
    variant = CapsuleVariant.SOURCE_INCLUDED if include_source else CapsuleVariant.SOURCE_REFERENCE
    capsule = Capsule(
        id=new_id(),
        project_id=project.id,
        case_id=run.case_id,
        run_id=run.id,
        variant=variant,
        include_source=include_source,
        verification_state=CapsuleVerificationState.PENDING,
        export_gate=ExportGate.NOT_RUN,
        idempotency_key=body.idempotency_key,
        request_hash=req_hash,
        created_by=created_by,
    )
    session.add(capsule)
    await session.flush()
    await outbox.add(
        session,
        event_type="capsule.build",
        aggregate_type="capsule",
        aggregate_id=capsule.id,
        dedup_key=f"capsule.build:{capsule.id}",
        project_id=project.id,
        payload={"capsule_id": capsule.id, "run_id": run.id, "variant": variant.value},
    )
    return capsule, True


def export_scope(capsule: Capsule) -> ApprovalScope:
    if capsule.manifest_hash is None:
        raise ConflictError("capsule has not been built yet")
    return ApprovalScope(
        approval_type=ApprovalType.EXPORT_CAPSULE,
        project_id=capsule.project_id,
        case_id=capsule.case_id,
        run_id=capsule.run_id,
        spec_hash=capsule.manifest_hash,
        action="export_capsule",
        materials=[capsule.capsule_artifact_id] if capsule.capsule_artifact_id else [],
        destinations=["download"],
        expected_effect="download the capsule archive"
        + (" including private source" if capsule.include_source else ""),
    )


async def record_built(
    session: AsyncSession,
    *,
    capsule_id: str,
    manifest: CapsuleManifest,
    artifact_id: str,
    export_gate: ExportGate,
    requested_by: str,
    approval_ttl_seconds: int,
) -> Capsule:
    """Worker-side: persist manifest + archive and request the EXPORT_CAPSULE approval (unless blocked)."""
    capsule = await session.get(Capsule, capsule_id, populate_existing=True)
    if capsule is None:
        raise NotFoundError("capsule not found")
    if manifest.capsule_id != capsule.id or manifest.run_id != capsule.run_id:
        raise ValidationFailedError("manifest does not belong to this capsule")
    artifact = await session.get(Artifact, artifact_id)
    if artifact is None or artifact.project_id != capsule.project_id:
        raise NotFoundError("artifact not found")
    capsule.manifest = manifest.model_dump(mode="json")
    capsule.manifest_hash = manifest.manifest_hash()
    capsule.capsule_artifact_id = artifact.id
    capsule.export_gate = export_gate
    if export_gate == ExportGate.BLOCKED:
        capsule.verification_state = CapsuleVerificationState.BLOCKED
    else:
        capsule.verification_state = _VERIFICATION_BY_VERDICT.get(manifest.verdict, CapsuleVerificationState.QUALIFIED)
    await session.flush()
    if export_gate != ExportGate.BLOCKED:
        approval = await approvals.request(
            session,
            scope=export_scope(capsule),
            requested_by=requested_by,
            ttl_seconds=approval_ttl_seconds,
            reason="export repro capsule",
        )
        capsule.pending_approval_id = approval.id
        await session.flush()
    return capsule


async def capsule_for_artifact(session: AsyncSession, artifact_id: str) -> Capsule | None:
    return (
        await session.execute(select(Capsule).where(Capsule.capsule_artifact_id == artifact_id))
    ).scalar_one_or_none()


async def check_export_allowed(session: AsyncSession, capsule: Capsule, *, consume: bool) -> Approval:
    """Raise unless the capsule may be exported; consumes the single-use approval when ``consume``."""
    if capsule.revoked_at is not None:
        raise PolicyDeniedError("capsule was revoked")
    if capsule.export_gate == ExportGate.BLOCKED:
        raise PolicyDeniedError("privacy leak gate blocked this capsule; it cannot be exported")
    if capsule.pending_approval_id is None:
        raise ConflictError("capsule export approval has not been requested yet")
    if consume:
        return await approvals.validate_and_consume(
            session,
            approval_id=capsule.pending_approval_id,
            scope=export_scope(capsule),
            approval_type=ApprovalType.EXPORT_CAPSULE,
        )
    approval = await approvals.get(session, capsule.pending_approval_id)
    if approvals.effective_status(approval) != ApprovalStatus.APPROVED:
        raise ApprovalRequiredError(
            "capsule export requires an approved EXPORT_CAPSULE approval", approval_id=approval.id
        )
    return approval


def _require_built(capsule: Capsule) -> CapsuleManifest:
    if capsule.revoked_at is not None:
        raise PolicyDeniedError("capsule was revoked")
    if capsule.manifest is None or capsule.manifest_hash is None:
        raise ConflictError("capsule has not been built yet", details={"capsule_id": capsule.id})
    return CapsuleManifest.model_validate(capsule.manifest)


async def _source_in_project(session: AsyncSession, project_id: str, source_id: str) -> Source:
    source = await session.get(Source, source_id)
    if source is None or source.project_id != project_id:
        raise NotFoundError("source not found")
    return source


async def _case_budgets(session: AsyncSession, case_id: str) -> tuple[Case, Budgets]:
    case = await session.get(Case, case_id)
    if case is None:
        raise NotFoundError("case not found")
    return case, Budgets.model_validate(case.budgets)


async def replay(
    session: AsyncSession, *, capsule: Capsule, project: Project, body: ReplayRequest, actor: str
) -> runs.EnqueueResult:
    manifest = _require_built(capsule)
    policy = ProjectPolicy.model_validate(project.policy)
    if body.profile not in policy.allowed_profiles:
        raise PolicyDeniedError(f"profile {body.profile.value} is not allowed by the project policy")
    if capsule.variant == CapsuleVariant.SOURCE_REFERENCE and not body.source_id:
        raise ValidationFailedError("SOURCE_REFERENCE capsules need source_id to replay")
    if body.source_id:
        await _source_in_project(session, project.id, body.source_id)
    case, budgets = await _case_budgets(session, capsule.case_id)
    params: dict[str, Any] = {
        "capsule_id": capsule.id,
        "manifest_hash": capsule.manifest_hash,
        "source_id": body.source_id,
        "repetitions": body.repetitions,
    }
    return await runs.enqueue(
        session,
        project_id=project.id,
        case_id=case.id,
        created_by=actor,
        kind=RunKind.REPLAY,
        idempotency_key=body.idempotency_key,
        params=params,
        profile=body.profile,
        data_mode=manifest.data_mode,
        budgets=budgets,
        source_id=body.source_id,
        parent_run_id=capsule.run_id,
        capsule_id=capsule.id,
    )


async def verify_fix(
    session: AsyncSession, *, capsule: Capsule, project: Project, body: VerifyFixRequest, actor: str
) -> runs.EnqueueResult:
    manifest = _require_built(capsule)
    await _source_in_project(session, project.id, body.source_id)
    case, budgets = await _case_budgets(session, capsule.case_id)
    parent = await session.get(Run, capsule.run_id)
    profile = parent.profile if parent is not None else case.run_profile
    return await runs.enqueue(
        session,
        project_id=project.id,
        case_id=case.id,
        created_by=actor,
        kind=RunKind.VERIFY_FIX,
        idempotency_key=body.idempotency_key,
        params={"capsule_id": capsule.id, "manifest_hash": capsule.manifest_hash, "source_id": body.source_id},
        profile=profile,
        data_mode=manifest.data_mode,
        budgets=budgets,
        source_id=body.source_id,
        parent_run_id=capsule.run_id,
        capsule_id=capsule.id,
    )


def to_out(capsule: Capsule, *, include_manifest: bool = False) -> CapsuleOut:
    return CapsuleOut(
        id=capsule.id,
        case_id=capsule.case_id,
        run_id=capsule.run_id,
        manifest_hash=capsule.manifest_hash,
        artifact_id=capsule.capsule_artifact_id,
        variant=capsule.variant,
        verification_state=capsule.verification_state,
        export_gate=capsule.export_gate,
        created_at=capsule.created_at,
        manifest=capsule.manifest if include_manifest else None,
        pending_approval_id=capsule.pending_approval_id,
        revoked=capsule.revoked_at is not None,
    )
