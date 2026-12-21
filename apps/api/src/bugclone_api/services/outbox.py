# SPDX-License-Identifier: Apache-2.0
"""Transactional outbox (§5.6, T-28).

``add`` is called inside the same transaction as the aggregate change, so either both the run row and
its ``run.start`` message exist or neither does. Workers ``claim`` messages with a lease (SKIP LOCKED on
PostgreSQL, an atomic conditional UPDATE on SQLite), process them idempotently, then ``mark_done``.
A crashed worker's claim expires and the message becomes claimable again; ``dedup_key`` guarantees one
logical message per aggregate event.
"""

from __future__ import annotations

from datetime import timedelta
from typing import Any

from sqlalchemy import and_, func, or_, select, update
from sqlalchemy.ext.asyncio import AsyncSession

from bugclone_api.db.models import OutboxMessage
from bugclone_api.services._common import dialect_name, sanitize_text, utcnow
from bugclone_domain.errors import NotFoundError
from bugclone_domain.ids import new_id

PENDING = "PENDING"
CLAIMED = "CLAIMED"
DONE = "DONE"
DEAD = "DEAD"


async def add(
    session: AsyncSession,
    *,
    event_type: str,
    aggregate_type: str,
    aggregate_id: str,
    dedup_key: str | None = None,
    payload: dict[str, Any] | None = None,
    project_id: str | None = None,
    delay_seconds: float = 0.0,
    max_attempts: int = 10,
) -> OutboxMessage:
    """Add a message in the caller's transaction; an existing message with the same dedup key is returned."""
    key = dedup_key or f"{event_type}:{aggregate_id}"
    existing = (await session.execute(select(OutboxMessage).where(OutboxMessage.dedup_key == key))).scalar_one_or_none()
    if existing is not None:
        return existing
    message = OutboxMessage(
        id=new_id(),
        event_type=event_type,
        aggregate_type=aggregate_type,
        aggregate_id=aggregate_id,
        project_id=project_id,
        dedup_key=key,
        payload=payload or {},
        status=PENDING,
        attempts=0,
        max_attempts=max_attempts,
        available_at=utcnow() + timedelta(seconds=delay_seconds),
    )
    session.add(message)
    await session.flush()
    return message


def _claimable(now: Any) -> Any:
    return or_(
        and_(OutboxMessage.status == PENDING, OutboxMessage.available_at <= now),
        and_(OutboxMessage.status == CLAIMED, OutboxMessage.lease_until < now),
    )


async def claim(
    session: AsyncSession,
    *,
    worker_id: str,
    limit: int = 10,
    lease_seconds: float = 60.0,
    event_types: list[str] | None = None,
) -> list[OutboxMessage]:
    """Claim up to ``limit`` available messages for ``worker_id``; commit to make the claim durable."""
    now = utcnow()
    token = new_id()
    candidates = select(OutboxMessage.id).where(_claimable(now))
    if event_types:
        candidates = candidates.where(OutboxMessage.event_type.in_(event_types))
    candidates = candidates.order_by(OutboxMessage.available_at, OutboxMessage.created_at).limit(limit)
    values = {
        "status": CLAIMED,
        "claimed_by": worker_id[:200],
        "claim_token": token,
        "lease_until": now + timedelta(seconds=lease_seconds),
        "attempts": OutboxMessage.attempts + 1,
    }
    if dialect_name(session) == "postgresql":
        ids = list((await session.execute(candidates.with_for_update(skip_locked=True))).scalars().all())
        if not ids:
            return []
        stmt = update(OutboxMessage).where(OutboxMessage.id.in_(ids))
    else:
        stmt = update(OutboxMessage).where(OutboxMessage.id.in_(candidates.scalar_subquery()), _claimable(now))
    await session.execute(stmt.values(**values).execution_options(synchronize_session=False))
    rows = await session.execute(
        select(OutboxMessage)
        .where(OutboxMessage.claim_token == token)
        .order_by(OutboxMessage.available_at, OutboxMessage.created_at)
        .execution_options(populate_existing=True)
    )
    return list(rows.scalars().all())


async def mark_done(session: AsyncSession, message_id: str, *, claim_token: str | None = None) -> bool:
    """Mark a claimed message processed. Returns False when the claim was lost (lease expired and re-claimed)."""
    conditions = [OutboxMessage.id == message_id, OutboxMessage.status == CLAIMED]
    if claim_token is not None:
        conditions.append(OutboxMessage.claim_token == claim_token)
    result = await session.execute(
        update(OutboxMessage)
        .where(*conditions)
        .values(status=DONE, processed_at=utcnow(), lease_until=None, last_error=None)
        .execution_options(synchronize_session=False)
    )
    if result.rowcount == 1:  # type: ignore[attr-defined]
        return True
    if await session.get(OutboxMessage, message_id) is None:
        raise NotFoundError("outbox message not found")
    return False


async def mark_failed(
    session: AsyncSession,
    message_id: str,
    *,
    error: str,
    claim_token: str | None = None,
    retry_in_seconds: float | None = None,
) -> str:
    """Record a processing failure: back off and retry, or move to DEAD after ``max_attempts``."""
    message = (
        await session.execute(
            select(OutboxMessage).where(OutboxMessage.id == message_id).execution_options(populate_existing=True)
        )
    ).scalar_one_or_none()
    if message is None:
        raise NotFoundError("outbox message not found")
    if message.status != CLAIMED or (claim_token is not None and message.claim_token != claim_token):
        return message.status
    delay = retry_in_seconds if retry_in_seconds is not None else min(300.0, 2.0 ** max(message.attempts, 1))
    new_status = DEAD if message.attempts >= message.max_attempts else PENDING
    await session.execute(
        update(OutboxMessage)
        .where(OutboxMessage.id == message_id, OutboxMessage.claim_token == message.claim_token)
        .values(
            status=new_status,
            last_error=sanitize_text(error, max_len=1000),
            lease_until=None,
            claim_token=None,
            available_at=utcnow() + timedelta(seconds=delay),
        )
        .execution_options(synchronize_session=False)
    )
    return new_status


async def renew_claim(session: AsyncSession, message_id: str, claim_token: str, lease_seconds: float = 60.0) -> bool:
    """Extend the lease of a message this worker still holds (long handlers call it as a heartbeat).

    Returns ``False`` when the claim was lost: the lease already expired and another worker re-claimed the
    message, or it was completed. The worker must then stop and must not mark the message done.
    """
    if lease_seconds <= 0:
        raise ValueError("lease_seconds must be positive")
    now = utcnow()
    result = await session.execute(
        update(OutboxMessage)
        .where(
            OutboxMessage.id == message_id,
            OutboxMessage.status == CLAIMED,
            OutboxMessage.claim_token == claim_token,
        )
        .values(lease_until=now + timedelta(seconds=lease_seconds))
        .execution_options(synchronize_session=False)
    )
    if result.rowcount == 1:  # type: ignore[attr-defined]
        return True
    if await session.get(OutboxMessage, message_id) is None:
        raise NotFoundError("outbox message not found")
    return False


async def dead_letter(session: AsyncSession, message_id: str, claim_token: str, error: str) -> bool:
    """Move a claimed message to ``DEAD`` right away (a permanent failure: retrying cannot help).

    Returns ``False`` when the claim was lost. The error is stored sanitized and bounded.
    """
    result = await session.execute(
        update(OutboxMessage)
        .where(
            OutboxMessage.id == message_id,
            OutboxMessage.status == CLAIMED,
            OutboxMessage.claim_token == claim_token,
        )
        .values(
            status=DEAD,
            last_error=sanitize_text(error, max_len=1000),
            lease_until=None,
            claim_token=None,
            processed_at=utcnow(),
        )
        .execution_options(synchronize_session=False)
    )
    if result.rowcount == 1:  # type: ignore[attr-defined]
        return True
    if await session.get(OutboxMessage, message_id) is None:
        raise NotFoundError("outbox message not found")
    return False


async def pending_count(session: AsyncSession) -> int:
    return int(
        (
            await session.execute(
                select(func.count()).select_from(OutboxMessage).where(OutboxMessage.status.in_([PENDING, CLAIMED]))
            )
        ).scalar_one()
    )
