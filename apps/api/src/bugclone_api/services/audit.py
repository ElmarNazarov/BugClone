# SPDX-License-Identifier: Apache-2.0
"""Append-only, hash-chained audit log (FR-43, TH-11, TH-13).

Every project has its own chain (``chain_id = project_id``); events without a project go to the
``global`` chain. Each event stores ``prev_hash`` and ``hash = sha256(canonical(event fields + prev_hash))``.
The chain head row is advanced with a conditional ``UPDATE ... WHERE seq = :expected`` so concurrent
writers serialize correctly on SQLite and PostgreSQL. :func:`verify_chain` recomputes every hash and
detects edited, deleted, reordered or inserted events.
"""

from __future__ import annotations

import json
from dataclasses import dataclass
from datetime import datetime
from typing import Any, Literal

from sqlalchemy import event, func, insert, select, update
from sqlalchemy.dialects import postgresql, sqlite
from sqlalchemy.ext.asyncio import AsyncSession

from bugclone_api.context import current_request_id
from bugclone_api.db.models import AuditChainHead, AuditEvent
from bugclone_api.services._common import dialect_name, sanitize_payload, utcnow
from bugclone_domain.canonical import canonical_json, sha256_hex
from bugclone_domain.errors import BugCloneError
from bugclone_domain.ids import new_id

GENESIS_HASH = "0" * 64
GLOBAL_CHAIN = "global"
Outcome = Literal["allowed", "denied", "error"]


@event.listens_for(AuditEvent, "before_update")
def _deny_update(*_: Any) -> None:
    raise BugCloneError("audit_events is append-only")


@event.listens_for(AuditEvent, "before_delete")
def _deny_delete(*_: Any) -> None:
    raise BugCloneError("audit_events is append-only")


def chain_for(project_id: str | None) -> str:
    return project_id or GLOBAL_CHAIN


def compute_hash(
    *,
    prev_hash: str,
    chain_id: str,
    seq: int,
    event_id: str,
    project_id: str | None,
    principal_id: str | None,
    operation: str,
    subject_ref: str | None,
    outcome: str,
    request_id: str | None,
    occurred_at: datetime,
    metadata: dict[str, Any],
) -> str:
    material = canonical_json(
        {
            "prev_hash": prev_hash,
            "chain_id": chain_id,
            "seq": seq,
            "id": event_id,
            "project_id": project_id,
            "principal_id": principal_id,
            "operation": operation,
            "subject_ref": subject_ref,
            "outcome": outcome,
            "request_id": request_id,
            "occurred_at": occurred_at.isoformat(timespec="microseconds"),
            "metadata": metadata,
        }
    )
    return sha256_hex(material)


async def _ensure_head(session: AsyncSession, chain_id: str) -> None:
    values = {"chain_id": chain_id, "seq": 0, "head_hash": GENESIS_HASH, "updated_at": utcnow()}
    dialect = dialect_name(session)
    if dialect == "postgresql":
        stmt = postgresql.insert(AuditChainHead).values(**values).on_conflict_do_nothing()
    elif dialect == "sqlite":
        stmt = sqlite.insert(AuditChainHead).values(**values).on_conflict_do_nothing()
    else:  # pragma: no cover - only SQLite and PostgreSQL are supported metadata stores
        existing = await session.get(AuditChainHead, chain_id)
        if existing is not None:
            return
        stmt = insert(AuditChainHead).values(**values)
    await session.execute(stmt)


async def record(
    session: AsyncSession,
    *,
    operation: str,
    outcome: Outcome = "allowed",
    project_id: str | None = None,
    principal_id: str | None = None,
    subject_ref: str | None = None,
    request_id: str | None = None,
    metadata: dict[str, Any] | None = None,
    occurred_at: datetime | None = None,
) -> AuditEvent:
    """Append one audit event in the caller's transaction (never stores raw secrets or payloads)."""
    chain_id = chain_for(project_id)
    clean_metadata = sanitize_payload(metadata or {})
    request_id = request_id or current_request_id()
    occurred = occurred_at or utcnow()
    await _ensure_head(session, chain_id)
    for _attempt in range(50):
        head = (
            await session.execute(
                select(AuditChainHead.seq, AuditChainHead.head_hash).where(AuditChainHead.chain_id == chain_id)
            )
        ).one()
        seq = int(head.seq) + 1
        event_id = new_id()
        digest = compute_hash(
            prev_hash=head.head_hash,
            chain_id=chain_id,
            seq=seq,
            event_id=event_id,
            project_id=project_id,
            principal_id=principal_id,
            operation=operation,
            subject_ref=subject_ref,
            outcome=outcome,
            request_id=request_id,
            occurred_at=occurred,
            metadata=clean_metadata,
        )
        advanced = await session.execute(
            update(AuditChainHead)
            .where(AuditChainHead.chain_id == chain_id, AuditChainHead.seq == head.seq)
            .values(seq=seq, head_hash=digest, updated_at=utcnow())
            .execution_options(synchronize_session=False)
        )
        if advanced.rowcount != 1:  # type: ignore[attr-defined]
            continue
        audit_event = AuditEvent(
            id=event_id,
            chain_id=chain_id,
            seq=seq,
            project_id=project_id,
            principal_id=principal_id,
            operation=operation,
            subject_ref=subject_ref,
            outcome=outcome,
            request_id=request_id,
            occurred_at=occurred,
            metadata_sanitized=clean_metadata,
            prev_hash=head.head_hash,
            hash=digest,
        )
        session.add(audit_event)
        await session.flush()
        return audit_event
    raise BugCloneError("audit chain is under heavy contention; retry the operation")


@dataclass(frozen=True)
class ChainVerification:
    chain_id: str
    ok: bool
    checked: int
    head_seq: int
    head_hash: str
    first_broken_seq: int | None = None
    reason: str | None = None


async def verify_chain(session: AsyncSession, chain_id: str, *, batch_size: int = 1000) -> ChainVerification:
    """Recompute the whole chain; detects edits, deletions, insertions and head tampering."""
    head = await session.get(AuditChainHead, chain_id, populate_existing=True)
    head_seq = int(head.seq) if head else 0
    head_hash = head.head_hash if head else GENESIS_HASH
    prev_hash = GENESIS_HASH
    expected_seq = 1
    checked = 0
    last_seq = 0
    while True:
        rows = (
            (
                await session.execute(
                    select(AuditEvent)
                    .where(AuditEvent.chain_id == chain_id, AuditEvent.seq > last_seq)
                    .order_by(AuditEvent.seq)
                    .limit(batch_size)
                    .execution_options(populate_existing=True)
                )
            )
            .scalars()
            .all()
        )
        if not rows:
            break
        for row in rows:
            if row.seq != expected_seq:
                return ChainVerification(chain_id, False, checked, head_seq, head_hash, expected_seq, "sequence gap")
            if row.prev_hash != prev_hash:
                return ChainVerification(chain_id, False, checked, head_seq, head_hash, row.seq, "broken link")
            digest = compute_hash(
                prev_hash=row.prev_hash,
                chain_id=row.chain_id,
                seq=row.seq,
                event_id=row.id,
                project_id=row.project_id,
                principal_id=row.principal_id,
                operation=row.operation,
                subject_ref=row.subject_ref,
                outcome=row.outcome,
                request_id=row.request_id,
                occurred_at=row.occurred_at,
                metadata=row.metadata_sanitized,
            )
            if digest != row.hash:
                return ChainVerification(chain_id, False, checked, head_seq, head_hash, row.seq, "hash mismatch")
            prev_hash = row.hash
            expected_seq += 1
            checked += 1
            last_seq = row.seq
    if checked != head_seq or prev_hash != head_hash:
        return ChainVerification(
            chain_id, False, checked, head_seq, head_hash, checked + 1, "chain head does not match events"
        )
    return ChainVerification(chain_id, True, checked, head_seq, head_hash)


async def count_events(session: AsyncSession, project_id: str) -> int:
    return int(
        (
            await session.execute(
                select(func.count()).select_from(AuditEvent).where(AuditEvent.project_id == project_id)
            )
        ).scalar_one()
    )


AUDIT_EXPORT_FORMAT = "bugclone.audit-export.v1"


@dataclass(frozen=True)
class ExportVerification:
    """Offline verification of a JSONL audit export (``POST /projects/{id}/audit-exports``)."""

    ok: bool
    checked: int
    complete: bool
    head_hash: str | None
    first_broken_seq: int | None = None
    reason: str | None = None


def verify_export(data: bytes) -> ExportVerification:
    """Recompute every exported event hash and the links between consecutive events.

    ``complete`` means the export starts at the genesis event and ends at the chain head recorded in its
    header, i.e. it proves the whole chain; a ``since``/``until`` window proves only its own events.
    """
    try:
        lines = [line for line in data.decode("utf-8").splitlines() if line.strip()]
        header = json.loads(lines[0]) if lines else None
    except (UnicodeDecodeError, ValueError):
        return ExportVerification(False, 0, False, None, None, "not a JSONL audit export")
    if not isinstance(header, dict) or header.get("export") != AUDIT_EXPORT_FORMAT:
        return ExportVerification(False, 0, False, None, None, "missing bugclone.audit-export.v1 header")
    head_hash = header.get("head_hash") if isinstance(header.get("head_hash"), str) else None
    checked = 0
    first: dict[str, Any] | None = None
    prev: dict[str, Any] | None = None
    for line in lines[1:]:
        try:
            record = json.loads(line)
            digest = compute_hash(
                prev_hash=record["prev_hash"],
                chain_id=record["chain_id"],
                seq=int(record["seq"]),
                event_id=record["id"],
                project_id=record.get("project_id"),
                principal_id=record.get("principal_id"),
                operation=record["operation"],
                subject_ref=record.get("subject_ref"),
                outcome=record["outcome"],
                request_id=record.get("request_id"),
                occurred_at=datetime.fromisoformat(record["occurred_at"]),
                metadata=record.get("metadata") or {},
            )
        except (ValueError, KeyError, TypeError):
            return ExportVerification(False, checked, False, head_hash, checked + 1, "malformed event record")
        seq = int(record["seq"])
        if digest != record.get("hash"):
            return ExportVerification(False, checked, False, head_hash, seq, "hash mismatch")
        if prev is not None:
            if seq != int(prev["seq"]) + 1:
                return ExportVerification(False, checked, False, head_hash, seq, "sequence gap")
            if record["prev_hash"] != prev["hash"] or record["chain_id"] != prev["chain_id"]:
                return ExportVerification(False, checked, False, head_hash, seq, "broken link")
        first = first or record
        prev = record
        checked += 1
    if checked != header.get("event_count"):
        return ExportVerification(False, checked, False, head_hash, None, "event count does not match the header")
    complete = (first is None and head_hash == GENESIS_HASH) or (
        first is not None
        and prev is not None
        and int(first["seq"]) == 1
        and first["prev_hash"] == GENESIS_HASH
        and prev["hash"] == head_hash
    )
    if header.get("chain_verified") is not True:
        return ExportVerification(False, checked, complete, head_hash, None, "the chain did not verify at export time")
    return ExportVerification(True, checked, complete, head_hash)
