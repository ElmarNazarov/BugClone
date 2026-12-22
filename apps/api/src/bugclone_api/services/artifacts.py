# SPDX-License-Identifier: Apache-2.0
"""Artifact metadata + two-phase upload (§5.6, FR-03/04/05, TH-05/06/07).

Upload: the request body is spooled (size-limited, hashed) into ``{home}/tmp``, validated
(``bugclone_media``), written to the store's quarantine, privacy-scanned (``bugclone_privacy``) and
published. Raw uploads are always ``PROJECT_RESTRICTED``. Duplicates within project + classification are
stored once. Without a validator the artifact stays ``QUARANTINED`` and an ``artifact.validate`` outbox
message asks a worker to finish the job.

Textual uploads (text, JSON, HAR) additionally get a redacted ``PROJECT_SANITIZED`` copy (linked through
``sanitized_artifact_id``) when the sanitizer port is available; that copy is re-scanned before it is
recorded, so its own ``scan`` states whether anything detectable is left.

Secret scanning (FP-32): credential findings (``SECRET_FINDING_KINDS``) of an upload either keep it
``PROJECT_RESTRICTED`` and blocked from external use (``secret_upload_action: restrict``, the default) or reject
it with 422 ``secret_detected`` and remove the quarantined bytes (``reject``). Internal outputs are scanned
in memory when the ``scan_bytes`` port is wired; credentials found in a ``PUBLIC_FIXTURE`` or
``PROJECT_SANITIZED`` output escalate it to ``PROJECT_RESTRICTED`` (capsule archives keep their own leak gate).
"""

from __future__ import annotations

import asyncio
import contextlib
from dataclasses import dataclass
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any

from sqlalchemy import select
from sqlalchemy.exc import IntegrityError as SAIntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from bugclone_api.db.models import Artifact, Project
from bugclone_api.errors import PayloadTooLargeError, UnsupportedMediaError
from bugclone_api.ports import Ports, SanitizedContent, ScanOutcome, iter_file
from bugclone_api.principal import AuthPrincipal
from bugclone_api.services import access, governance, outbox
from bugclone_api.services._common import sanitize_text, utcnow
from bugclone_domain.enums import ArtifactRole, ArtifactStatus, DataClassification
from bugclone_domain.errors import (
    BackendUnavailableError,
    IntegrityError,
    InvalidStateTransition,
    NotFoundError,
    ValidationFailedError,
)
from bugclone_domain.models.media import UploadValidation
from bugclone_domain.models.policy import ProjectPolicy, UploadLimits
from bugclone_domain.protocols import ArtifactRef, InternalArtifactStore, ScanReceipt

#: Classifications of internal outputs that are escalated to PROJECT_RESTRICTED when credentials are found.
_ESCALATED = frozenset({DataClassification.PUBLIC_FIXTURE, DataClassification.PROJECT_SANITIZED})
LIVE_STATUSES = frozenset({ArtifactStatus.QUARANTINED, ArtifactStatus.VALIDATED, ArtifactStatus.PUBLISHED})
READABLE_STATUSES = frozenset({ArtifactStatus.VALIDATED, ArtifactStatus.PUBLISHED})


@dataclass(frozen=True)
class SpooledUpload:
    path: Path
    sha256: str
    size: int
    filename: str | None


@dataclass(frozen=True)
class IngestResult:
    artifact: Artifact
    created: bool
    pending_validation: bool


def require_store(ports: Ports) -> InternalArtifactStore:
    if ports.store is None:
        raise BackendUnavailableError(
            "artifact store is not available",
            details={"remediation": "install bugclone-artifacts and configure BUGCLONE_ARTIFACT_BACKEND"},
        )
    return ports.store


def retention_for(policy: ProjectPolicy, classification: DataClassification, now: datetime) -> datetime | None:
    if classification in (DataClassification.PROJECT_RESTRICTED, DataClassification.SECRET_REF):
        return now + timedelta(days=policy.retention.restricted_days)
    if classification == DataClassification.PROJECT_SANITIZED:
        return now + timedelta(days=policy.retention.sanitized_days)
    return None


def to_ref(artifact: Artifact) -> ArtifactRef:
    return ArtifactRef(
        artifact_id=artifact.store_artifact_id,
        project_id=artifact.project_id,
        sha256=artifact.sha256,
        bytes=artifact.bytes,
        media_type=artifact.media_type,
        classification=artifact.classification,
        status=artifact.status.value,
        storage_key=artifact.storage_key,
        role=artifact.role,
    )


def effective_upload_limits(policy: ProjectPolicy, hard_cap_mib: int) -> UploadLimits:
    """Project policy limits, never above the operator hard cap (``BUGCLONE_MAX_UPLOAD_MIB``)."""
    limits = policy.uploads
    if limits.max_file_mib > hard_cap_mib:
        limits = limits.model_copy(update={"max_file_mib": hard_cap_mib})
    return limits


def _scan_dict(scan: ScanOutcome, *, truncated: bool) -> dict[str, Any]:
    out: dict[str, Any] = {
        "findings_count": scan.findings_count,
        "finding_kinds": list(scan.finding_kinds),
        "blocked_external": bool(scan.blocked or not scan.scanned),
        "truncated": truncated,
        "notes": list(scan.notes),
        "scanned": scan.scanned,
    }
    if scan.gate is not None:
        # Served as ArtifactScan.gate; the leading note is kept for readers that predate the field.
        out["gate"] = scan.gate
        out["notes"] = [f"privacy gate {scan.gate}", *out["notes"]]
    return out


SECRET_DETECTED = "secret_detected"


class SecretDetectedError(ValidationFailedError):
    """422: the data policy rejects uploads that contain credentials (details carry finding kinds only)."""

    def __init__(self, kinds: list[str]) -> None:
        super().__init__(
            "upload rejected: credentials detected; the project data policy rejects such uploads",
            details={"code": SECRET_DETECTED, "finding_kinds": kinds, "status": ArtifactStatus.REJECTED.value},
        )
        self.finding_kinds = kinds


def _secret_note(kinds: list[str]) -> str:
    return f"credentials detected ({', '.join(kinds)}); kept PROJECT_RESTRICTED and blocked from external use"


def _raise_rejection(outcome: UploadValidation) -> None:
    """413 for size/pixel/page/zip-bomb limits, 415 for type problems, 422 for everything else."""
    reason = sanitize_text(outcome.reason or "upload rejected by validator", max_len=300)
    rejection = outcome.code or "invalid"
    details = {
        "reason": reason,
        "code": sanitize_text(outcome.reason_code or rejection, max_len=64),
        "media_type": outcome.media_type,
        "status": ArtifactStatus.REJECTED.value,
    }
    if rejection == "too_large":
        raise PayloadTooLargeError(f"upload rejected: {reason}", details=details)
    if rejection == "unsupported_media":
        raise UnsupportedMediaError(f"upload rejected: {reason}", details=details)
    raise ValidationFailedError(f"upload rejected: {reason}", details=details)


async def find_duplicate(
    session: AsyncSession, project_id: str, sha256: str, classification: DataClassification
) -> Artifact | None:
    return (
        await session.execute(
            select(Artifact).where(
                Artifact.project_id == project_id,
                Artifact.sha256 == sha256,
                Artifact.classification == classification,
            )
        )
    ).scalar_one_or_none()


async def ingest_upload(
    session: AsyncSession,
    *,
    ports: Ports,
    project: Project,
    uploader_id: str,
    upload: SpooledUpload,
    declared_media_type: str | None,
    role: ArtifactRole,
    limits: UploadLimits,
) -> IngestResult:
    """Validate -> quarantine -> scan -> publish one spooled upload (raises typed errors on rejection)."""
    store = require_store(ports)
    max_bytes = limits.max_file_mib * 1024 * 1024
    if upload.size > max_bytes:
        raise PayloadTooLargeError(
            "upload exceeds the per-file limit", details={"limit_bytes": max_bytes, "size_bytes": upload.size}
        )
    if upload.size == 0:
        raise ValidationFailedError("empty upload", details={"reason": "file is empty"})
    classification = DataClassification.PROJECT_RESTRICTED
    existing = await find_duplicate(session, project.id, upload.sha256, classification)
    if existing is not None and existing.status in LIVE_STATUSES:
        return IngestResult(existing, created=False, pending_validation=existing.status == ArtifactStatus.QUARANTINED)

    outcome: UploadValidation | None = None
    if ports.validate_upload is not None:
        outcome = await ports.validate_upload(upload.path, declared_media_type, role, limits)
        if not outcome.ok:
            _raise_rejection(outcome)
        media_type = outcome.media_type
    else:
        media_type = (declared_media_type or "application/octet-stream")[:200]

    ref = await store.put_quarantined(project.id, iter_file(upload.path), media_type, max_bytes)
    try:
        if ref.sha256 != upload.sha256 or ref.bytes != upload.size:
            raise IntegrityError("stored content does not match the received upload")
        if outcome is not None:
            if ports.scan_content is not None:
                scan = await ports.scan_content(upload.path, media_type)
            else:
                scan = ScanOutcome(
                    scanned=False, blocked=True, notes=["privacy scanner unavailable; external use denied"]
                )
            secrets = governance.secret_kinds(scan.finding_kinds)
            if secrets:
                if governance.policy_of(project).secret_upload_action == "reject":
                    raise SecretDetectedError(secrets)
                scan = scan.model_copy(update={"blocked": True, "notes": [_secret_note(secrets), *scan.notes][:12]})
            receipt = ScanReceipt(
                artifact_id=ref.artifact_id,
                passed=True,
                classification=classification,
                findings=[{"kind": kind} for kind in scan.finding_kinds],
                notes=list(scan.notes),
            )
            ref = await store.publish(ref.artifact_id, receipt)
            status = ArtifactStatus.VALIDATED
        else:
            scan = ScanOutcome(
                scanned=False, blocked=True, notes=["awaiting validation: upload validator not installed"]
            )
            status = ArtifactStatus.QUARANTINED

        now = utcnow()
        policy = ProjectPolicy.model_validate(project.policy)
        values: dict[str, Any] = {
            "sha256": upload.sha256,
            "media_type": media_type,
            "bytes": upload.size,
            "storage_key": ref.storage_key,
            "store_artifact_id": ref.artifact_id,
            "classification": classification,
            "status": status,
            "role": role,
            "uploader_id": uploader_id,
            "original_name": sanitize_text(Path(upload.filename).name, max_len=255) if upload.filename else None,
            "scan": _scan_dict(scan, truncated=bool(outcome.truncated) if outcome else False),
            "validation": {
                "validated": outcome is not None,
                "metadata": outcome.metadata if outcome else {},
                "declared_media_type": declared_media_type,
            },
            "reject_reason": None,
            "retention_at": retention_for(policy, classification, now),
        }
        if existing is not None:
            for key, value in values.items():
                setattr(existing, key, value)
            artifact = existing
        else:
            artifact = Artifact(id=ref.artifact_id, project_id=project.id, **values)
            try:
                async with session.begin_nested():
                    session.add(artifact)
                    await session.flush()
            except SAIntegrityError:
                # A concurrent upload of the same content to this project inserted it first: both
                # requests found no duplicate. Answer with that artifact, as for a later upload.
                winner = await find_duplicate(session, project.id, upload.sha256, classification)
                if winner is None or winner.status not in LIVE_STATUSES:
                    raise
                with contextlib.suppress(Exception):
                    await store.delete(ref)
                return IngestResult(
                    winner, created=False, pending_validation=winner.status == ArtifactStatus.QUARANTINED
                )
        await session.flush()
    except BaseException:
        with contextlib.suppress(Exception):
            await store.delete(ref)
        raise
    if status == ArtifactStatus.VALIDATED and ports.sanitize_content is not None:
        sanitized = await ports.sanitize_content(upload.path, media_type, role)
        if sanitized is not None:
            derivative = await _store_sanitized(
                session,
                ports=ports,
                store=store,
                project=project,
                source=artifact,
                sanitized=sanitized,
                scratch=upload.path.with_name(upload.path.name + ".sanitized"),
            )
            artifact.sanitized_artifact_id = derivative.id
            await session.flush()
    if status == ArtifactStatus.QUARANTINED:
        await outbox.add(
            session,
            event_type="artifact.validate",
            aggregate_type="artifact",
            aggregate_id=artifact.id,
            dedup_key=f"artifact.validate:{artifact.id}:{artifact.store_artifact_id}",
            project_id=project.id,
            payload={"artifact_id": artifact.id, "role": role.value},
        )
    return IngestResult(artifact, created=True, pending_validation=status == ArtifactStatus.QUARANTINED)


async def _store_sanitized(
    session: AsyncSession,
    *,
    ports: Ports,
    store: InternalArtifactStore,
    project: Project,
    source: Artifact,
    sanitized: SanitizedContent,
    scratch: Path,
) -> Artifact:
    """Record the redacted copy of ``source`` as a PUBLISHED ``PROJECT_SANITIZED`` artifact.

    The copy is re-scanned (it may still contain personal data the redactor could not recognise) and is
    deduplicated by content within the project like any other artifact.
    """
    classification = DataClassification.PROJECT_SANITIZED
    if ports.scan_content is not None:
        await asyncio.to_thread(scratch.write_bytes, sanitized.data)
        try:
            scan = await ports.scan_content(scratch, sanitized.media_type)
        finally:
            await asyncio.to_thread(scratch.unlink, True)
    else:
        scan = ScanOutcome(scanned=False, blocked=True, notes=["privacy scanner unavailable; external use denied"])
    scan = scan.model_copy(
        update={"notes": [*sanitized.notes, f"{sanitized.redaction_count} value(s) redacted", *scan.notes][:12]}
    )
    ref = await store.put_bytes(project.id, sanitized.data, sanitized.media_type, classification)
    existing = await find_duplicate(session, project.id, ref.sha256, classification)
    if existing is not None and existing.status in LIVE_STATUSES:
        return existing
    now = utcnow()
    values: dict[str, Any] = {
        "sha256": ref.sha256,
        "media_type": sanitized.media_type[:200],
        "bytes": ref.bytes,
        "storage_key": ref.storage_key,
        "store_artifact_id": ref.artifact_id,
        "classification": classification,
        "status": ArtifactStatus.PUBLISHED,
        "role": source.role,
        "uploader_id": source.uploader_id,
        "original_name": f"{source.original_name}.sanitized"[:255] if source.original_name else None,
        "scan": _scan_dict(scan, truncated=False),
        "validation": {"validated": True, "derived_from": source.id, "redaction_count": sanitized.redaction_count},
        "reject_reason": None,
        "retention_at": retention_for(ProjectPolicy.model_validate(project.policy), classification, now),
    }
    if existing is not None:
        for key, value in values.items():
            setattr(existing, key, value)
        derivative = existing
    else:
        derivative = Artifact(id=ref.artifact_id, project_id=project.id, **values)
        session.add(derivative)
    await session.flush()
    return derivative


async def complete_validation(
    session: AsyncSession,
    *,
    ports: Ports,
    artifact_id: str,
    outcome: UploadValidation,
    scan: ScanOutcome | None,
) -> Artifact:
    """Worker-side completion of a QUARANTINED artifact: publish (VALIDATED) or reject (bytes removed)."""
    store = require_store(ports)
    artifact = await session.get(Artifact, artifact_id, populate_existing=True)
    if artifact is None:
        raise NotFoundError("artifact not found")
    if artifact.status != ArtifactStatus.QUARANTINED:
        raise InvalidStateTransition(
            f"artifact is {artifact.status}; only QUARANTINED artifacts can be validated",
            details={"artifact_id": artifact_id},
        )
    if not outcome.ok:
        with contextlib.suppress(Exception):
            await store.delete(to_ref(artifact))
        artifact.status = ArtifactStatus.REJECTED
        artifact.reject_reason = sanitize_text(outcome.reason or "rejected by validator", max_len=500)
        artifact.validation = {"validated": True, "metadata": outcome.metadata, "rejected": True}
        await session.flush()
        return artifact
    effective_scan = scan or ScanOutcome(scanned=False, blocked=True, notes=["not scanned"])
    secrets = governance.secret_kinds(effective_scan.finding_kinds)
    if secrets:
        project = await session.get(Project, artifact.project_id)
        if project is not None and governance.policy_of(project).secret_upload_action == "reject":
            with contextlib.suppress(Exception):
                await store.delete(to_ref(artifact))
            artifact.status = ArtifactStatus.REJECTED
            artifact.reject_reason = "credentials detected; the project data policy rejects such uploads"
            artifact.scan = _scan_dict(effective_scan, truncated=outcome.truncated)
            artifact.validation = {"validated": True, "metadata": outcome.metadata, "rejected": True}
            await session.flush()
            return artifact
        effective_scan = effective_scan.model_copy(
            update={"blocked": True, "notes": [_secret_note(secrets), *effective_scan.notes][:12]}
        )
    receipt = ScanReceipt(
        artifact_id=artifact.store_artifact_id,
        passed=True,
        classification=artifact.classification,
        findings=[{"kind": kind} for kind in effective_scan.finding_kinds],
        notes=list(effective_scan.notes),
    )
    ref = await store.publish(artifact.store_artifact_id, receipt)
    artifact.storage_key = ref.storage_key
    artifact.media_type = outcome.media_type
    artifact.status = ArtifactStatus.VALIDATED
    artifact.scan = _scan_dict(effective_scan, truncated=outcome.truncated)
    artifact.validation = {"validated": True, "metadata": outcome.metadata}
    await session.flush()
    return artifact


async def store_internal(
    session: AsyncSession,
    *,
    ports: Ports,
    project_id: str,
    data: bytes,
    media_type: str,
    classification: DataClassification,
    role: ArtifactRole,
    created_by: str,
    original_name: str | None = None,
) -> Artifact:
    """Store a trusted internal output (reports, receipts, capsules, audit exports) as PUBLISHED.

    With the ``scan_bytes`` port the bytes are secret-scanned first; see the module docstring.
    """
    store = require_store(ports)
    project = await session.get(Project, project_id)
    if project is None:
        raise NotFoundError("project not found")
    scan_record: dict[str, Any] = {
        "findings_count": 0,
        "finding_kinds": [],
        "blocked_external": classification != DataClassification.PUBLIC_FIXTURE,
        "truncated": False,
        "notes": ["internal output"],
        "scanned": False,
    }
    if ports.scan_bytes is not None:
        scan = await ports.scan_bytes(data, media_type)
        secrets = governance.secret_kinds(scan.finding_kinds)
        notes = ["internal output", *scan.notes]
        if secrets and role != ArtifactRole.CAPSULE and classification in _ESCALATED:
            classification = DataClassification.PROJECT_RESTRICTED
            notes.insert(1, _secret_note(secrets))
        scan_record = _scan_dict(scan.model_copy(update={"notes": notes[:12]}), truncated=False)
        scan_record["blocked_external"] = bool(scan_record["blocked_external"]) or (
            classification != DataClassification.PUBLIC_FIXTURE
        )
    ref = await store.put_bytes(project_id, data, media_type, classification)
    existing = await find_duplicate(session, project_id, ref.sha256, classification)
    if existing is not None and existing.status in LIVE_STATUSES:
        return existing
    now = utcnow()
    values: dict[str, Any] = {
        "sha256": ref.sha256,
        "media_type": media_type[:200],
        "bytes": ref.bytes,
        "storage_key": ref.storage_key,
        "store_artifact_id": ref.artifact_id,
        "classification": classification,
        "status": ArtifactStatus.PUBLISHED,
        "role": role,
        "uploader_id": created_by,
        "original_name": original_name,
        "scan": scan_record,
        "validation": {"validated": True, "internal": True},
        "reject_reason": None,
        "retention_at": retention_for(ProjectPolicy.model_validate(project.policy), classification, now),
    }
    if existing is not None:
        for key, value in values.items():
            setattr(existing, key, value)
        artifact = existing
    else:
        artifact = Artifact(id=ref.artifact_id, project_id=project_id, **values)
        session.add(artifact)
    await session.flush()
    return artifact


async def get_for_principal(
    session: AsyncSession, artifact_id: str, principal: AuthPrincipal, *, content: bool = False
) -> Artifact:
    """Artifact visible to ``principal`` (404 across projects; restricted content needs restricted-read)."""
    artifact, _access = await access.require_artifact(session, principal, artifact_id, content=content)
    if content and artifact.status not in READABLE_STATUSES:
        raise InvalidStateTransition(
            f"artifact is {artifact.status}; content is not available", details={"status": artifact.status.value}
        )
    return artifact


async def mark_deleted(session: AsyncSession, artifact: Artifact, *, ports: Ports) -> bool:
    """Remove bytes from the store (if configured) and mark metadata DELETED. Returns True if bytes removed."""
    removed = False
    if ports.store is not None and artifact.status != ArtifactStatus.DELETED:
        try:
            removed = await ports.store.delete(to_ref(artifact))
        except Exception:  # deletion failures are reported, metadata still marks the intent
            removed = False
    artifact.status = ArtifactStatus.DELETED
    await session.flush()
    return removed
