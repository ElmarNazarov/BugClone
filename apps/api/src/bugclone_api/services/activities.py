# SPDX-License-Identifier: Apache-2.0
"""Durable activities with idempotent logical keys and authoritative receipts (FR-39, NFR-12, T-19).

A *logical key* names one side-effecting step of a run (``provision:baseline``, ``oracle:<hash>:2``...).
``begin`` returns the stored receipt when the step already succeeded, so a resumed worker never repeats an
irreversible side effect; otherwise it opens a new attempt with a lease. ``complete`` writes exactly one
receipt per (scope, logical key); a conflicting second receipt is rejected.

Every activity belongs to a *scope*: ``run:<run_id>`` for run activities (``begin(run_id=...)``; the run's
status gates new attempts) or another aggregate for run-less work such as case analysis, capsule builds or
deletions (``begin(scope="case:<id>")``), so those share the same durable receipts table.
"""

from __future__ import annotations

import math
import re
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Any

from pydantic import BaseModel
from sqlalchemy import select, update
from sqlalchemy.ext.asyncio import AsyncSession

from bugclone_api.db.models import Activity, ActivityReceipt, Run
from bugclone_api.errors import IdempotencyConflictError
from bugclone_api.services._common import sanitize_text, utcnow
from bugclone_domain.canonical import content_hash
from bugclone_domain.enums import ActivityState
from bugclone_domain.errors import ConflictError, InvalidStateTransition, NotFoundError, ValidationFailedError
from bugclone_domain.ids import new_id
from bugclone_domain.state import RUN_TERMINAL

_SCOPE_RE = re.compile(r"^[a-z][a-z_]{0,31}:[A-Za-z0-9][A-Za-z0-9_.\-]{0,63}$")


def run_scope(run_id: str) -> str:
    return f"run:{run_id}"


def resolve_scope(*, run_id: str | None, scope: str | None) -> tuple[str, str | None]:
    """``(scope, run_id)`` of an activity; ``run:<id>`` scopes always carry their run id."""
    if run_id is not None:
        expected = run_scope(run_id)
        if scope is not None and scope != expected:
            raise ValidationFailedError("scope does not match run_id", details={"scope": scope[:100]})
        return expected, run_id
    if scope is None:
        raise ValidationFailedError("an activity needs run_id or scope")
    if len(scope) > 100 or not _SCOPE_RE.match(scope):
        raise ValidationFailedError(
            "activity scope must look like '<kind>:<id>' (e.g. case:<id>)", details={"scope": scope[:100]}
        )
    if scope.startswith("run:"):
        return scope, scope.removeprefix("run:")
    return scope, None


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


async def get_receipt(
    session: AsyncSession, run_id: str | None, logical_key: str, *, scope: str | None = None
) -> ActivityReceipt | None:
    """Stored receipt of ``logical_key`` in the run (``run_id``) or another ``scope``."""
    key_scope, _ = resolve_scope(run_id=run_id, scope=scope)
    return (
        await session.execute(
            select(ActivityReceipt).where(
                ActivityReceipt.scope == key_scope, ActivityReceipt.logical_key == logical_key
            )
        )
    ).scalar_one_or_none()


def _run_lease_taken_over(
    run_lease: tuple[str | None, datetime | None], *, holder: str, caller: str, now: datetime
) -> bool:
    """The caller holds the live run lease and the activity's holder does not (Master §7.5, §19.7).

    A run's activities execute only under its run lease. The run lease (60 s by default) is shorter
    than an activity lease (120 s), so a killed worker's activity can outlive its run lease; once
    another worker has claimed the run, the old holder can no longer write the run (its claim token is
    fenced off) and its activity is superseded instead of blocking the run until it expires. A late
    ``complete`` from the old holder is refused (the activity is no longer RUNNING).
    """
    owner, until = run_lease
    return owner is not None and until is not None and until > now and owner == caller[:200] and holder != owner


async def begin(
    session: AsyncSession,
    *,
    run_id: str | None = None,
    scope: str | None = None,
    type: str,
    logical_key: str,
    worker_id: str,
    lease_seconds: float = 60.0,
    allow_terminal: bool = False,
) -> ActivityStart:
    """Start (or resume) a logical activity of a run (``run_id``) or of another aggregate (``scope``).

    ``allow_terminal`` is for cleanup steps after a terminal run status; run-less scopes have no status gate.
    """
    key_scope, run_id = resolve_scope(run_id=run_id, scope=scope)
    status = None
    run_lease: tuple[str | None, datetime | None] = (None, None)
    if run_id is not None:
        row = (
            await session.execute(select(Run.status, Run.lease_owner, Run.lease_until).where(Run.id == run_id))
        ).one_or_none()
        if row is None:
            raise NotFoundError("run not found")
        status, run_lease = row[0], (row[1], row[2])
    receipt = await get_receipt(session, None, logical_key, scope=key_scope)
    if receipt is not None:
        activity = await session.get(Activity, receipt.activity_id)
        if activity is None:  # pragma: no cover - FK guarantees the activity exists
            raise NotFoundError("activity of stored receipt not found")
        return ActivityStart(activity, dict(receipt.receipt), already_completed=True)
    if status is not None and status in RUN_TERMINAL and not allow_terminal:
        raise InvalidStateTransition(
            "run is terminal; only cleanup activities may start", details={"run_id": run_id, "logical_key": logical_key}
        )
    now = utcnow()
    latest = (
        await session.execute(
            select(Activity)
            .where(Activity.scope == key_scope, Activity.logical_key == logical_key)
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
        if lease_alive and not _run_lease_taken_over(run_lease, holder=latest.worker_id, caller=worker_id, now=now):
            assert latest.lease_until is not None
            raise ConflictError(
                "activity is running on another worker",
                details={
                    "activity_id": latest.id,
                    "logical_key": logical_key,
                    "retry_after_seconds": max(1, math.ceil((latest.lease_until - now).total_seconds())),
                },
            )
        latest.state = ActivityState.FAILED
        latest.error = (
            "superseded: the run lease was taken over by another worker"
            if lease_alive
            else "lease expired (worker lost)"
        )
        latest.finished_at = now
        await session.flush()
    attempt = (latest.attempt + 1) if latest is not None else 1
    activity = Activity(
        id=new_id(),
        run_id=run_id,
        scope=key_scope,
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
    existing = await get_receipt(session, None, activity.logical_key, scope=activity.scope)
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
        scope=activity.scope,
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
