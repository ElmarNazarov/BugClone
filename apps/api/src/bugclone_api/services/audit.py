"""Append-only, hash-chained audit log (FR-43, TH-11, TH-13).

Every project has its own chain (``chain_id = project_id``); events without a project go to the
``global`` chain. Each event stores ``prev_hash`` and ``hash = sha256(canonical(event fields + prev_hash))``.
The chain head row is advanced with a conditional ``UPDATE ... WHERE seq = :expected`` so concurrent
writers serialize correctly on SQLite and PostgreSQL. :func:`verify_chain` recomputes every hash and
detects edited, deleted, reordered or inserted events.
"""

from __future__ import annotations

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
