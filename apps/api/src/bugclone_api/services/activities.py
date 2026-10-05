"""Durable activities with idempotent logical keys and authoritative receipts (FR-39, NFR-12, T-19).

A *logical key* names one side-effecting step of a run (``provision:baseline``, ``oracle:<hash>:2``...).
``begin`` returns the stored receipt when the step already succeeded, so a resumed worker never repeats an
irreversible side effect; otherwise it opens a new attempt with a lease. ``complete`` writes exactly one
receipt per (run, logical key); a conflicting second receipt is rejected.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import timedelta
from typing import Any

from pydantic import BaseModel
from sqlalchemy import select, update
from sqlalchemy.ext.asyncio import AsyncSession

from bugclone_api.db.models import Activity, ActivityReceipt, Run
from bugclone_api.errors import IdempotencyConflictError
from bugclone_api.services._common import sanitize_text, utcnow
from bugclone_domain.canonical import content_hash
from bugclone_domain.enums import ActivityState
from bugclone_domain.errors import ConflictError, InvalidStateTransition, NotFoundError
from bugclone_domain.ids import new_id
from bugclone_domain.state import RUN_TERMINAL


@dataclass(frozen=True)
class ActivityStart:
    activity: Activity
    receipt: dict[str, Any] | None
    already_completed: bool
    resumed: bool = False


def _receipt_payload(receipt: dict[str, Any] | BaseModel) -> dict[str, Any]:
    if isinstance(receipt, BaseModel):
        return receipt.model_dump(mode="json")
    return dict(receipt)


async def get_receipt(session: AsyncSession, run_id: str, logical_key: str) -> ActivityReceipt | None:
    return (
        await session.execute(
            select(ActivityReceipt).where(ActivityReceipt.run_id == run_id, ActivityReceipt.logical_key == logical_key)
        )
    ).scalar_one_or_none()


async def begin(
    session: AsyncSession,
    *,
    run_id: str,
    type: str,
    logical_key: str,
    worker_id: str,
    lease_seconds: float = 60.0,
    allow_terminal: bool = False,
) -> ActivityStart:
    """Start (or resume) a logical activity. ``allow_terminal`` is for cleanup steps after a terminal status."""
    status = (await session.execute(select(Run.status).where(Run.id == run_id))).scalar_one_or_none()
    if status is None:
        raise NotFoundError("run not found")
    receipt = await get_receipt(session, run_id, logical_key)
    if receipt is not None:
        activity = await session.get(Activity, receipt.activity_id)
        if activity is None:  # pragma: no cover - FK guarantees the activity exists
            raise NotFoundError("activity of stored receipt not found")
        return ActivityStart(activity, dict(receipt.receipt), already_completed=True)
    if status in RUN_TERMINAL and not allow_terminal:
        raise InvalidStateTransition(
            "run is terminal; only cleanup activities may start", details={"run_id": run_id, "logical_key": logical_key}
        )
    now = utcnow()
    latest = (
        await session.execute(
            select(Activity)
            .where(Activity.run_id == run_id, Activity.logical_key == logical_key)
            .order_by(Activity.attempt.desc())
            .limit(1)
            .execution_options(populate_existing=True)
        )
    ).scalar_one_or_none()
    if latest is not None and latest.state == ActivityState.RUNNING:
        lease_alive = latest.lease_until is not None and latest.lease_until > now
        if latest.worker_id == worker_id:
            latest.lease_until = now + timedelta(seconds=lease_seconds)
            await session.flush()
            return ActivityStart(latest, None, already_completed=False, resumed=True)
        if lease_alive:
            raise ConflictError(
                "activity is running on another worker",
                details={"activity_id": latest.id, "logical_key": logical_key},
            )
        latest.state = ActivityState.FAILED
        latest.error = "lease expired (worker lost)"
        latest.finished_at = now
        await session.flush()
    attempt = (latest.attempt + 1) if latest is not None else 1
    activity = Activity(
        id=new_id(),
        run_id=run_id,
        type=type[:64],
        logical_key=logical_key,
        attempt=attempt,
        state=ActivityState.RUNNING,
        worker_id=worker_id[:200],
        lease_until=now + timedelta(seconds=lease_seconds),
        started_at=now,
    )
    session.add(activity)
    await session.flush()
    return ActivityStart(activity, None, already_completed=False)


async def heartbeat(session: AsyncSession, activity_id: str, *, worker_id: str, lease_seconds: float = 60.0) -> bool:
    result = await session.execute(
        update(Activity)
        .where(
            Activity.id == activity_id,
            Activity.worker_id == worker_id,
            Activity.state == ActivityState.RUNNING,
        )
        .values(lease_until=utcnow() + timedelta(seconds=lease_seconds), version=Activity.version + 1)
        .execution_options(synchronize_session=False)
    )
    return result.rowcount == 1  # type: ignore[attr-defined]


async def complete(
    session: AsyncSession,
    activity_id: str,
    *,
    receipt: dict[str, Any] | BaseModel,
    receipt_artifact_id: str | None = None,
) -> ActivityReceipt:
    """Store the authoritative receipt exactly once; identical repeats are no-ops, different ones conflict."""
    activity = await session.get(Activity, activity_id, populate_existing=True)
    if activity is None:
        raise NotFoundError("activity not found")
    payload = _receipt_payload(receipt)
    digest = content_hash(payload)
    existing = await get_receipt(session, activity.run_id, activity.logical_key)
    if existing is not None:
        if existing.receipt_hash != digest:
            raise IdempotencyConflictError(
                "a different receipt was already recorded for this logical activity",
                details={"logical_key": activity.logical_key, "activity_id": existing.activity_id},
            )
        if activity.state != ActivityState.SUCCEEDED:
            activity.state = ActivityState.SUCCEEDED
            activity.finished_at = utcnow()
            await session.flush()
        return existing
    if activity.state not in (ActivityState.RUNNING, ActivityState.PENDING):
        raise InvalidStateTransition(
            f"activity is {activity.state}; cannot complete", details={"activity_id": activity_id}
        )
    record = ActivityReceipt(
        id=new_id(),
        activity_id=activity.id,
        run_id=activity.run_id,
        logical_key=activity.logical_key,
        receipt=payload,
        receipt_hash=digest,
        receipt_artifact_id=receipt_artifact_id,
    )
    session.add(record)
    activity.state = ActivityState.SUCCEEDED
    activity.finished_at = utcnow()
    activity.receipt_artifact_id = receipt_artifact_id
    activity.lease_until = None
    await session.flush()
    return record


async def fail(session: AsyncSession, activity_id: str, *, error: str, cancelled: bool = False) -> Activity:
    activity = await session.get(Activity, activity_id, populate_existing=True)
    if activity is None:
        raise NotFoundError("activity not found")
    if activity.state == ActivityState.SUCCEEDED:
        raise InvalidStateTransition("activity already succeeded", details={"activity_id": activity_id})
    activity.state = ActivityState.CANCELLED if cancelled else ActivityState.FAILED
    activity.error = sanitize_text(error, max_len=1000)
    activity.finished_at = utcnow()
    activity.lease_until = None
    await session.flush()
    return activity


async def expired(session: AsyncSession, *, limit: int = 100) -> list[Activity]:
    """RUNNING activities whose lease expired (reaper input)."""
    rows = await session.execute(
        select(Activity)
        .where(Activity.state == ActivityState.RUNNING, Activity.lease_until < utcnow())
        .order_by(Activity.lease_until)
        .limit(limit)
    )
    return list(rows.scalars().all())
