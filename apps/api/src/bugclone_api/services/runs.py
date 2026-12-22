# SPDX-License-Identifier: Apache-2.0
"""Run lifecycle service shared by API routes and the orchestrator (§5.6, §7.1, FR-39, NFR-15).

Rules enforced here (never in callers):
* status transitions only via ``bugclone_domain.state.check_run_transition``; terminal runs are immutable;
* run row, run spec, usage counters, first event and the ``run.start`` outbox message are written in the
  caller's single transaction (T-28);
* duplicate submissions with the same project + idempotency key return the same run; a different
  request under the same key is an ``IDEMPOTENCY_CONFLICT`` (T-20);
* claims use ``FOR UPDATE SKIP LOCKED`` on PostgreSQL and an atomic conditional ``UPDATE`` on SQLite;
* ``VERIFIED_REPRODUCTION`` is only accepted with a verification summary that proves it (TH-17).
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Any

from sqlalchemy import and_, case, func, or_, select, update
from sqlalchemy.ext.asyncio import AsyncSession

from bugclone_api.db.models import (
    Candidate,
    Case,
    DatasetReportRecord,
    DatasetSpecRecord,
    OracleRun,
    OutboxMessage,
    Project,
    Run,
    RunEvent,
    RunSpec,
    UsageCounter,
)
from bugclone_api.errors import IdempotencyConflictError, VersionConflictError
from bugclone_api.services import outbox
from bugclone_api.services._common import dialect_name, for_update, sanitize_payload, sanitize_text, utcnow
from bugclone_domain.canonical import content_hash
from bugclone_domain.enums import (
    CaseState,
    DataMode,
    ExportGate,
    FixVerdict,
    RootCauseAssessment,
    RunEventType,
    RunKind,
    RunProfile,
    RunStatus,
    Stage,
    Verdict,
)
from bugclone_domain.errors import (
    BudgetExhaustedError,
    InvalidStateTransition,
    NotFoundError,
    ValidationFailedError,
)
from bugclone_domain.ids import new_id
from bugclone_domain.models.common import Budgets
from bugclone_domain.models.dataset import CandidateMetrics, DatasetReport
from bugclone_domain.models.oracle import OracleResult, ReferenceSignature, VerificationSummary
from bugclone_domain.models.policy import ProjectPolicy
from bugclone_domain.state import RUN_PAUSED, RUN_TERMINAL, RUN_WORK_STAGES, check_run_transition

CLAIMABLE_STATUSES: frozenset[RunStatus] = frozenset(
    {RunStatus.QUEUED, RunStatus.RETRYING, RunStatus.CANCELLING, *RUN_WORK_STAGES}
)

USAGE_WALL_SECONDS = "wall_seconds"
USAGE_CANDIDATES = "candidates"
USAGE_LLM_CALLS = "llm_calls"
USAGE_TOKENS = "tokens"
USAGE_COST_USD = "cost_usd"

_DEFAULT_TERMINAL_VERDICT: dict[RunStatus, Verdict] = {
    RunStatus.CANCELLED: Verdict.NOT_EVALUATED,
    RunStatus.FAILED: Verdict.NOT_EVALUATED,
    RunStatus.POLICY_DENIED: Verdict.NOT_EVALUATED,
    RunStatus.BUDGET_EXHAUSTED: Verdict.INCONCLUSIVE,
}

_STATUS_STAGE: dict[RunStatus, Stage] = {
    RunStatus.INGESTING: Stage.INGEST,
    RunStatus.PLANNING: Stage.PLAN,
    RunStatus.WAITING_APPROVAL: Stage.APPROVE,
    RunStatus.PROVISIONING: Stage.PROVISION,
    RunStatus.BASELINE: Stage.BASELINE,
    RunStatus.SEARCHING: Stage.REDUCE,
    RunStatus.VERIFYING: Stage.VERIFY,
    RunStatus.PACKAGING: Stage.PACKAGE,
}


@dataclass(frozen=True)
class EnqueueResult:
    run: Run
    created: bool


@dataclass(frozen=True)
class UsageReservation:
    run_id: str
    metric: str
    used: float
    limit: float | None


# ------------------------------------------------------------------------------------------ helpers
async def get_run(session: AsyncSession, run_id: str, *, lock: bool = False) -> Run:
    stmt = select(Run).where(Run.id == run_id).execution_options(populate_existing=True)
    if lock:
        stmt = for_update(session, stmt)
    run = (await session.execute(stmt)).scalar_one_or_none()
    if run is None:
        raise NotFoundError("run not found")
    return run


def _ensure_mutable(run: Run, what: str) -> None:
    if run.status in RUN_TERMINAL:
        raise InvalidStateTransition(
            f"run is terminal ({run.status}); terminal runs are immutable ({what} rejected)",
            details={"run_id": run.id, "status": run.status.value},
        )


def request_hash(
    *,
    case_id: str,
    kind: RunKind,
    params: dict[str, Any],
    profile: RunProfile | None = None,
    data_mode: DataMode | None = None,
    budgets: Budgets | None = None,
) -> str:
    """Hash of everything that defines a run request (same key + different hash -> conflict, NFR-15)."""
    return content_hash(
        {
            "case_id": case_id,
            "kind": kind.value,
            "params": params,
            "profile": profile.value if profile else None,
            "data_mode": data_mode.value if data_mode else None,
            "budgets": budgets.model_dump(mode="json") if budgets else None,
        }
    )


def usage_limits(budgets: Budgets) -> dict[str, float | None]:
    return {
        USAGE_WALL_SECONDS: float(budgets.wall_seconds),
        USAGE_CANDIDATES: float(budgets.max_candidates),
        USAGE_LLM_CALLS: float(budgets.max_llm_calls),
        USAGE_TOKENS: float(budgets.max_tokens),
        USAGE_COST_USD: budgets.max_cost_usd,
    }


# ------------------------------------------------------------------------------------------ enqueue
async def enqueue(
    session: AsyncSession,
    *,
    project_id: str,
    case_id: str,
    created_by: str,
    kind: RunKind,
    idempotency_key: str,
    params: dict[str, Any],
    profile: RunProfile,
    data_mode: DataMode,
    budgets: Budgets,
    source_id: str | None = None,
    plan_id: str | None = None,
    parent_run_id: str | None = None,
    capsule_id: str | None = None,
    attempt_no: int = 1,
    run_spec_id: str | None = None,
) -> EnqueueResult:
    """Create run spec + run (QUEUED) + usage counters + first event + ``run.start`` outbox message."""
    req_hash = request_hash(
        case_id=case_id, kind=kind, params=params, profile=profile, data_mode=data_mode, budgets=budgets
    )
    existing = (
        await session.execute(select(Run).where(Run.project_id == project_id, Run.idempotency_key == idempotency_key))
    ).scalar_one_or_none()
    if existing is not None:
        if existing.request_hash == req_hash:
            return EnqueueResult(existing, False)
        raise IdempotencyConflictError(
            "idempotency key was already used for a different run request",
            details={"run_id": existing.id},
        )

    now = utcnow()
    if run_spec_id is None:
        spec_params = {
            **params,
            "kind": kind.value,
            "profile": profile.value,
            "data_mode": data_mode.value,
            "budgets": budgets.model_dump(mode="json"),
        }
        spec = RunSpec(
            id=new_id(),
            case_id=case_id,
            source_id=source_id,
            plan_id=plan_id,
            params=spec_params,
            spec_hash=content_hash(spec_params),
        )
        session.add(spec)
        await session.flush()
        run_spec_id = spec.id

    run_id = new_id()
    run = Run(
        id=run_id,
        project_id=project_id,
        case_id=case_id,
        run_spec_id=run_spec_id,
        kind=kind,
        profile=profile,
        data_mode=data_mode,
        workflow_id=f"bugclone-run-{run_id}",
        status=RunStatus.QUEUED,
        verdict=None,
        root_cause=RootCauseAssessment.UNKNOWN,
        fix_verdict=FixVerdict.NOT_TESTED,
        export_gate=ExportGate.NOT_RUN,
        parent_run_id=parent_run_id,
        capsule_id=capsule_id,
        attempt_no=attempt_no,
        idempotency_key=idempotency_key,
        request_hash=req_hash,
        created_by=created_by,
        created_at=now,
        available_at=now,
        event_seq=0,
    )
    session.add(run)
    await session.flush()
    for metric, limit in usage_limits(budgets).items():
        session.add(UsageCounter(run_id=run_id, metric=metric, used=0.0, limit_value=limit))
    await session.flush()
    await append_event(
        session,
        run_id,
        RunEventType.STATUS_CHANGED,
        state=RunStatus.QUEUED,
        payload={"from": RunStatus.DRAFT.value, "to": RunStatus.QUEUED.value, "kind": kind.value},
    )
    await outbox.add(
        session,
        event_type="run.start",
        aggregate_type="run",
        aggregate_id=run_id,
        dedup_key=f"run.start:{run_id}",
        project_id=project_id,
        payload={"run_id": run_id, "workflow_id": run.workflow_id, "kind": kind.value},
    )
    # One conditional UPDATE, not a read-modify-write of the case this request loaded earlier: the
    # analysis worker may have moved the case (DRAFT -> READY) in the meantime, which is no conflict.
    await session.execute(
        update(Case)
        .where(Case.id == case_id, Case.state.not_in((CaseState.DELETING, CaseState.DELETED)))
        .values(state=CaseState.IN_PROGRESS, latest_run_id=run_id, version=Case.version + 1)
        .execution_options(synchronize_session="fetch")
    )
    return EnqueueResult(run, True)


# ------------------------------------------------------------------------------------------ claims
async def _saturated_projects(session: AsyncSession, now: datetime) -> list[str]:
    """Projects whose live leased runs already reach ``policy.max_concurrent_runs`` (NFR-05 fairness)."""
    rows = (
        await session.execute(
            select(Run.project_id, func.count())
            .where(Run.lease_until.is_not(None), Run.lease_until >= now, Run.status.in_(CLAIMABLE_STATUSES))
            .group_by(Run.project_id)
        )
    ).all()
    saturated: list[str] = []
    for project_id, active in rows:
        project = await session.get(Project, project_id)
        if project is None:
            continue
        cap = ProjectPolicy.model_validate(project.policy).max_concurrent_runs
        if active >= cap:
            saturated.append(project_id)
    return saturated


def _claimable_condition(now: datetime) -> Any:
    return and_(
        Run.status.in_(CLAIMABLE_STATUSES),
        or_(Run.lease_until.is_(None), Run.lease_until < now),
        Run.available_at <= now,
    )


async def claim_next(
    session: AsyncSession,
    *,
    worker_id: str,
    lease_seconds: float = 60.0,
    kinds: list[RunKind] | None = None,
    run_id: str | None = None,
) -> Run | None:
    """Lease the oldest claimable run (or ``run_id``) to ``worker_id``. Commit to make the lease durable.

    Claimable: QUEUED / RETRYING / CANCELLING / work stages whose lease is absent or expired (crashed
    worker -> resume, NFR-12). Paused (WAITING_*) and terminal runs are never claimed.
    """
    now = utcnow()
    token = new_id()
    condition = _claimable_condition(now)
    candidate = select(Run.id).where(condition)
    if run_id is not None:
        candidate = candidate.where(Run.id == run_id)
    if kinds:
        candidate = candidate.where(Run.kind.in_(kinds))
    saturated = await _saturated_projects(session, now)
    if saturated:
        candidate = candidate.where(Run.project_id.not_in(saturated))
    candidate = candidate.order_by(Run.created_at, Run.id).limit(1)
    values = {
        "lease_owner": worker_id[:200],
        "lease_until": now + timedelta(seconds=lease_seconds),
        "claim_token": token,
        "claimed_at": now,
        "version": Run.version + 1,
    }
    if dialect_name(session) == "postgresql":
        chosen = (await session.execute(candidate.with_for_update(skip_locked=True))).scalar_one_or_none()
        if chosen is None:
            return None
        stmt = update(Run).where(Run.id == chosen)
    else:
        stmt = update(Run).where(Run.id == candidate.scalar_subquery(), condition)
    result = await session.execute(stmt.values(**values).execution_options(synchronize_session=False))
    if result.rowcount != 1:  # type: ignore[attr-defined]
        return None
    claimed = (
        await session.execute(select(Run).where(Run.claim_token == token).execution_options(populate_existing=True))
    ).scalar_one_or_none()
    return claimed


async def renew_lease(session: AsyncSession, run_id: str, *, claim_token: str, lease_seconds: float = 60.0) -> bool:
    result = await session.execute(
        update(Run)
        .where(Run.id == run_id, Run.claim_token == claim_token, Run.status.not_in(RUN_TERMINAL))
        .values(lease_until=utcnow() + timedelta(seconds=lease_seconds))
        .execution_options(synchronize_session=False)
    )
    return result.rowcount == 1  # type: ignore[attr-defined]


async def release_lease(session: AsyncSession, run_id: str, *, claim_token: str, delay_seconds: float = 0.0) -> bool:
    result = await session.execute(
        update(Run)
        .where(Run.id == run_id, Run.claim_token == claim_token)
        .values(
            lease_owner=None,
            lease_until=None,
            claim_token=None,
            available_at=utcnow() + timedelta(seconds=delay_seconds),
        )
        .execution_options(synchronize_session=False)
    )
    return result.rowcount == 1  # type: ignore[attr-defined]


# ------------------------------------------------------------------------------------------ events
async def append_event(
    session: AsyncSession,
    run_id: str,
    event_type: RunEventType,
    *,
    stage: Stage | None = None,
    state: RunStatus | None = None,
    payload: dict[str, Any] | None = None,
    allow_terminal: bool = False,
) -> RunEvent:
    """Append an ordered, sanitized event (``seq`` allocated atomically from ``runs.event_seq``)."""
    if not allow_terminal:
        current = (await session.execute(select(Run.status).where(Run.id == run_id))).scalar_one_or_none()
        if current is None:
            raise NotFoundError("run not found")
        if current in RUN_TERMINAL:
            raise InvalidStateTransition(
                "run is terminal; no further events may be appended", details={"run_id": run_id}
            )
    allocated = await session.execute(
        update(Run)
        .where(Run.id == run_id)
        .values(event_seq=Run.event_seq + 1)
        .returning(Run.event_seq)
        .execution_options(synchronize_session=False)
    )
    seq = allocated.scalar_one_or_none()
    if seq is None:
        raise NotFoundError("run not found")
    run_event = RunEvent(
        run_id=run_id,
        seq=int(seq),
        event_type=event_type,
        stage=stage,
        state=state,
        payload_sanitized=sanitize_payload(payload or {}),
        occurred_at=utcnow(),
    )
    session.add(run_event)
    await session.flush()
    return run_event


async def list_events(session: AsyncSession, run_id: str, *, after: int = 0, limit: int = 100) -> list[RunEvent]:
    rows = await session.execute(
        select(RunEvent).where(RunEvent.run_id == run_id, RunEvent.seq > after).order_by(RunEvent.seq).limit(limit)
    )
    return list(rows.scalars().all())


# ------------------------------------------------------------------------------------------ transitions
async def transition(
    session: AsyncSession,
    run_id: str,
    target: RunStatus,
    *,
    reason: str | None = None,
    stage: Stage | None = None,
    expected_version: int | None = None,
    verdict: Verdict | None = None,
    waiting_reason: str | None = None,
    pending_approval_id: str | None = None,
    actor: str | None = None,
) -> Run:
    """Validated status transition with events, terminal bookkeeping and outbox messages."""
    run = await get_run(session, run_id, lock=True)
    if expected_version is not None and run.version != expected_version:
        raise VersionConflictError(
            "run was modified concurrently", details={"expected": expected_version, "actual": run.version}
        )
    previous = run.status
    check_run_transition(previous, target)
    now = utcnow()
    run.status = target
    if run.started_at is None and target not in (RunStatus.QUEUED, RunStatus.CANCELLED):
        run.started_at = now
    if target in RUN_PAUSED:
        run.waiting_reason = sanitize_text(waiting_reason or reason or target.value)
        run.pending_approval_id = pending_approval_id
        run.lease_owner = None
        run.lease_until = None
        run.claim_token = None
    elif previous in RUN_PAUSED:
        run.waiting_reason = None
        run.pending_approval_id = None
    if target == RunStatus.CANCELLING and run.cancel_requested_at is None:
        run.cancel_requested_at = now
    if target in RUN_TERMINAL:
        if verdict is not None:
            run.verdict = verdict
        if run.verdict is None:
            default = _DEFAULT_TERMINAL_VERDICT.get(target)
            if default is None:
                raise ValidationFailedError(
                    "a run can only complete with a verdict; call set_outcome first",
                    details={"run_id": run_id},
                )
            run.verdict = default
        run.finished_at = now
        run.lease_owner = None
        run.lease_until = None
        run.claim_token = None
    elif verdict is not None:
        run.verdict = verdict
    await session.flush()

    event_stage = stage or _STATUS_STAGE.get(target)
    await append_event(
        session,
        run_id,
        RunEventType.STATUS_CHANGED,
        stage=event_stage,
        state=target,
        payload={"from": previous.value, "to": target.value, "reason": reason, "actor": actor},
        allow_terminal=True,
    )
    if target == RunStatus.WAITING_APPROVAL and pending_approval_id:
        await append_event(
            session,
            run_id,
            RunEventType.APPROVAL_REQUIRED,
            stage=Stage.APPROVE,
            state=target,
            payload={"approval_id": pending_approval_id},
        )
    if target == RunStatus.WAITING_INPUT:
        await append_event(
            session,
            run_id,
            RunEventType.INPUT_REQUIRED,
            stage=event_stage,
            state=target,
            payload={"reason": waiting_reason or reason},
        )
    if target == RunStatus.CANCELLING:
        await outbox.add(
            session,
            event_type="run.cancel",
            aggregate_type="run",
            aggregate_id=run_id,
            dedup_key=f"run.cancel:{run_id}",
            project_id=run.project_id,
            payload={"run_id": run_id},
        )
    if target in RUN_TERMINAL:
        await append_event(
            session,
            run_id,
            RunEventType.RUN_TERMINAL,
            stage=Stage.CLEANUP,
            state=target,
            payload={"status": target.value, "verdict": run.verdict.value if run.verdict else None},
            allow_terminal=True,
        )
        await outbox.add(
            session,
            event_type="run.terminal",
            aggregate_type="run",
            aggregate_id=run_id,
            dedup_key=f"run.terminal:{run_id}",
            project_id=run.project_id,
            payload={"run_id": run_id, "status": target.value},
        )
        await _update_case_after_terminal(session, run)
    return run


async def _update_case_after_terminal(session: AsyncSession, run: Run) -> None:
    case = await session.get(Case, run.case_id)
    if case is None or case.state in (CaseState.DELETING, CaseState.DELETED):
        return
    if case.latest_run_id not in (None, run.id):
        return
    case.latest_run_id = run.id
    case.latest_verdict = run.verdict
    case.state = CaseState.NEEDS_INPUT if run.verdict == Verdict.NEEDS_INPUT else CaseState.READY
    await session.flush()


async def update_progress(
    session: AsyncSession,
    run_id: str,
    *,
    stage: Stage,
    done: int,
    total: int | None = None,
    message: str | None = None,
) -> Run:
    run = await get_run(session, run_id, lock=True)
    _ensure_mutable(run, "progress update")
    run.progress_stage = stage
    run.progress_done = max(0, done)
    run.progress_total = total
    run.progress_message = sanitize_text(message) if message else None
    await session.flush()
    await append_event(
        session,
        run_id,
        RunEventType.STAGE_PROGRESS,
        stage=stage,
        state=run.status,
        payload={"done": run.progress_done, "total": total, "message": run.progress_message},
    )
    return run


async def stage_started(session: AsyncSession, run_id: str, stage: Stage, *, detail: str | None = None) -> RunEvent:
    run = await get_run(session, run_id)
    _ensure_mutable(run, "stage event")
    run.progress_stage = stage
    run.progress_done = 0
    run.progress_total = None
    run.progress_message = sanitize_text(detail) if detail else None
    await session.flush()
    return await append_event(
        session, run_id, RunEventType.STAGE_STARTED, stage=stage, state=run.status, payload={"detail": detail}
    )


# ------------------------------------------------------------------------------------------ usage
async def reserve_usage(session: AsyncSession, run_id: str, metric: str, amount: float = 1.0) -> UsageReservation:
    """Atomic compare-and-reserve before an operation starts (NFR-07, NFR-14)."""
    if amount < 0:
        raise ValidationFailedError("reservation amount must be non-negative")
    status = (await session.execute(select(Run.status).where(Run.id == run_id))).scalar_one_or_none()
    if status is None:
        raise NotFoundError("run not found")
    if status in RUN_TERMINAL:
        raise InvalidStateTransition("run is terminal; no usage can be reserved", details={"run_id": run_id})
    result = await session.execute(
        update(UsageCounter)
        .where(
            UsageCounter.run_id == run_id,
            UsageCounter.metric == metric,
            or_(UsageCounter.limit_value.is_(None), UsageCounter.used + amount <= UsageCounter.limit_value),
        )
        .values(used=UsageCounter.used + amount, updated_at=utcnow())
        .returning(UsageCounter.used, UsageCounter.limit_value)
        .execution_options(synchronize_session=False)
    )
    row = result.first()
    if row is not None:
        return UsageReservation(run_id, metric, float(row[0]), None if row[1] is None else float(row[1]))
    counter = (
        await session.execute(
            select(UsageCounter)
            .where(UsageCounter.run_id == run_id, UsageCounter.metric == metric)
            .execution_options(populate_existing=True)
        )
    ).scalar_one_or_none()
    if counter is None:
        raise ValidationFailedError(f"unknown usage metric '{metric}'", details={"metric": metric})
    raise BudgetExhaustedError(
        f"budget exhausted for {metric}",
        details={"metric": metric, "used": counter.used, "limit": counter.limit_value, "requested": amount},
    )


async def release_usage(session: AsyncSession, run_id: str, metric: str, amount: float) -> None:
    """Return an unused part of a reservation (e.g. estimated tokens larger than actual usage)."""
    if amount < 0:
        raise ValidationFailedError("release amount must be non-negative")
    remaining = UsageCounter.used - amount
    await session.execute(
        update(UsageCounter)
        .where(UsageCounter.run_id == run_id, UsageCounter.metric == metric)
        .values(used=case((remaining < 0, 0.0), else_=remaining), updated_at=utcnow())
        .execution_options(synchronize_session=False)
    )


async def usage_snapshot(session: AsyncSession, run_id: str) -> dict[str, tuple[float, float | None]]:
    return (await usage_snapshots(session, [run_id])).get(run_id, {})


async def usage_snapshots(
    session: AsyncSession, run_ids: Sequence[str]
) -> dict[str, dict[str, tuple[float, float | None]]]:
    """Usage counters of several runs in one query (list pages must not query once per run)."""
    snapshots: dict[str, dict[str, tuple[float, float | None]]] = {run_id: {} for run_id in run_ids}
    if not snapshots:
        return snapshots
    rows = await session.execute(
        select(UsageCounter.run_id, UsageCounter.metric, UsageCounter.used, UsageCounter.limit_value).where(
            UsageCounter.run_id.in_(list(snapshots))
        )
    )
    for run_id, metric, used, limit in rows.all():
        snapshots[run_id][metric] = (float(used), None if limit is None else float(limit))
    return snapshots


# ------------------------------------------------------------------------------------------ evidence
async def record_oracle_run(
    session: AsyncSession,
    run_id: str,
    result: OracleResult,
    *,
    logical_key: str | None = None,
    candidate_id: str | None = None,
    result_ref: str | None = None,
    started_at: datetime | None = None,
) -> OracleRun:
    """Idempotently record one oracle invocation (unique per run + logical key)."""
    run = await get_run(session, run_id)
    _ensure_mutable(run, "oracle result")
    if result.run_id != run_id:
        raise ValidationFailedError("oracle result belongs to a different run")
    key = logical_key or (
        f"oracle:{result.candidate_hash or 'none'}:{result.run_index}:{'neg' if result.is_negative_control else 'pos'}"
    )
    payload = result.model_dump(mode="json")
    existing = (
        await session.execute(select(OracleRun).where(OracleRun.run_id == run_id, OracleRun.logical_key == key))
    ).scalar_one_or_none()
    if existing is not None:
        if content_hash(existing.result) == content_hash(payload):
            return existing
        raise IdempotencyConflictError(
            "a different oracle result was already recorded for this logical invocation",
            details={"logical_key": key},
        )
    record = OracleRun(
        id=new_id(),
        run_id=run_id,
        candidate_id=candidate_id,
        logical_key=key,
        replay_idx=result.run_index,
        outcome=result.outcome,
        is_negative_control=result.is_negative_control,
        signature=result.observed_signature.model_dump(mode="json") if result.observed_signature else None,
        result=payload,
        result_ref=result_ref,
        started_at=started_at,
        duration_ms=result.duration_ms,
    )
    session.add(record)
    await session.flush()
    await append_event(
        session,
        run_id,
        RunEventType.ORACLE_COMPLETED,
        stage=run.progress_stage,
        state=run.status,
        payload={
            "oracle_run_id": record.id,
            "outcome": result.outcome.value,
            "run_index": result.run_index,
            "is_negative_control": result.is_negative_control,
            "candidate_hash": result.candidate_hash,
        },
    )
    return record


async def record_dataset_spec(
    session: AsyncSession,
    run_id: str,
    *,
    schema_hash: str,
    seed: int,
    generation_mode: DataMode,
    generator_version: str,
    schema_artifact_id: str | None = None,
    constraints_artifact_id: str | None = None,
) -> DatasetSpecRecord:
    """Immutable dataset spec; recording the same spec twice returns the existing row."""
    run = await get_run(session, run_id)
    _ensure_mutable(run, "dataset spec")
    existing = (
        await session.execute(
            select(DatasetSpecRecord).where(
                DatasetSpecRecord.run_id == run_id,
                DatasetSpecRecord.schema_hash == schema_hash,
                DatasetSpecRecord.seed == seed,
                DatasetSpecRecord.generation_mode == generation_mode,
                DatasetSpecRecord.generator_version == generator_version,
            )
        )
    ).scalar_one_or_none()
    if existing is not None:
        return existing
    spec = DatasetSpecRecord(
        id=new_id(),
        run_id=run_id,
        schema_hash=schema_hash,
        seed=seed,
        generation_mode=generation_mode,
        generator_version=generator_version,
        schema_artifact_id=schema_artifact_id,
        constraints_artifact_id=constraints_artifact_id,
    )
    session.add(spec)
    await session.flush()
    return spec


async def record_candidate(
    session: AsyncSession,
    run_id: str,
    metrics: CandidateMetrics,
    *,
    dataset_spec_id: str | None = None,
    fixture_ref: str | None = None,
    objective: float | None = None,
    parent_id: str | None = None,
) -> Candidate:
    """Idempotent candidate record (unique dataset spec + hash). Accepted candidates never flip back."""
    run = await get_run(session, run_id)
    _ensure_mutable(run, "candidate")
    if dataset_spec_id is None:
        dataset_spec_id = (
            await session.execute(
                select(DatasetSpecRecord.id)
                .where(DatasetSpecRecord.run_id == run_id)
                .order_by(DatasetSpecRecord.created_at.desc(), DatasetSpecRecord.id.desc())
                .limit(1)
            )
        ).scalar_one_or_none()
        if dataset_spec_id is None:
            raise ValidationFailedError("record_dataset_spec must be called before candidates are recorded")
    else:
        spec = await session.get(DatasetSpecRecord, dataset_spec_id)
        if spec is None or spec.run_id != run_id:
            raise NotFoundError("dataset spec not found for this run")
    existing = (
        await session.execute(
            select(Candidate).where(
                Candidate.dataset_spec_id == dataset_spec_id, Candidate.candidate_hash == metrics.candidate_hash
            )
        )
    ).scalar_one_or_none()
    changed = False
    if existing is not None:
        if existing.accepted and not metrics.accepted:
            raise InvalidStateTransition(
                "an accepted candidate cannot be un-accepted", details={"candidate_id": existing.id}
            )
        if metrics.oracle_outcome is not None and existing.oracle_state != metrics.oracle_outcome:
            existing.oracle_state = metrics.oracle_outcome
            changed = True
        if metrics.accepted and not existing.accepted:
            existing.accepted = True
            changed = True
        candidate = existing
    else:
        candidate = Candidate(
            id=new_id(),
            dataset_spec_id=dataset_spec_id,
            run_id=run_id,
            parent_id=parent_id,
            candidate_hash=metrics.candidate_hash,
            parent_hash=metrics.parent_hash,
            fixture_ref=fixture_ref,
            origin=metrics.origin,
            row_count=metrics.row_count,
            bytes=metrics.bytes,
            objective=objective,
            constraint_state=metrics.constraint_state,
            oracle_state=metrics.oracle_outcome,
            accepted=metrics.accepted,
            cache_hit=metrics.cache_hit,
        )
        session.add(candidate)
        changed = True
    await session.flush()
    if changed:
        await append_event(
            session,
            run_id,
            RunEventType.CANDIDATE_EVALUATED,
            stage=run.progress_stage,
            state=run.status,
            payload={
                "candidate_id": candidate.id,
                "candidate_hash": candidate.candidate_hash,
                "origin": candidate.origin,
                "row_count": candidate.row_count,
                "constraint_state": candidate.constraint_state,
                "oracle_outcome": candidate.oracle_state,
                "accepted": candidate.accepted,
            },
        )
    return candidate


async def record_dataset_report(
    session: AsyncSession, run_id: str, report: DatasetReport, *, graph: dict[str, Any] | None = None
) -> DatasetReportRecord:
    """Store the FR-35 dataset report and a metadata-only table/relation graph (never raw values)."""
    run = await get_run(session, run_id)
    _ensure_mutable(run, "dataset report")
    record = await session.get(DatasetReportRecord, run_id)
    payload = report.model_dump(mode="json")
    if record is None:
        record = DatasetReportRecord(run_id=run_id, report=payload, graph=sanitize_payload(graph or {}))
        session.add(record)
    else:
        record.report = payload
        if graph is not None:
            record.graph = sanitize_payload(graph)
    await session.flush()
    return record


async def record_reference_signature(session: AsyncSession, run_id: str, reference: ReferenceSignature) -> Run:
    run = await get_run(session, run_id, lock=True)
    _ensure_mutable(run, "reference signature")
    run.reference_signature = reference.model_dump(mode="json")
    await session.flush()
    return run


def _check_verdict_evidence(run: Run, verdict: Verdict, verification: VerificationSummary | None) -> None:
    if verification is not None and verification.verdict != verdict:
        raise ValidationFailedError(
            "verdict must equal the verification summary verdict (the oracle is the only judge)",
            details={"verdict": verdict.value, "verification_verdict": verification.verdict.value},
        )
    if verdict == Verdict.VERIFIED_REPRODUCTION:
        if verification is None:
            raise ValidationFailedError("VERIFIED_REPRODUCTION requires a verification summary")
        if (
            verification.negative_control != "PASS"
            or verification.matched_replays < 3
            or verification.total_replays < verification.matched_replays
        ):
            raise ValidationFailedError(
                "VERIFIED_REPRODUCTION requires >= 3 matched independent replays and a passing negative control",
                details={
                    "matched_replays": verification.matched_replays,
                    "negative_control": verification.negative_control,
                },
            )
        if run.reference_signature is None:
            raise ValidationFailedError("VERIFIED_REPRODUCTION requires a recorded reference signature")


async def set_outcome(
    session: AsyncSession,
    run_id: str,
    *,
    verdict: Verdict,
    verification: VerificationSummary | None = None,
    root_cause: RootCauseAssessment | None = None,
    fix_verdict: FixVerdict | None = None,
    export_gate: ExportGate | None = None,
    report: dict[str, Any] | None = None,
    reference_signature: ReferenceSignature | None = None,
) -> Run:
    """Record verdict axes and report fields before the terminal transition (terminal runs are immutable)."""
    run = await get_run(session, run_id, lock=True)
    _ensure_mutable(run, "outcome")
    if reference_signature is not None:
        run.reference_signature = reference_signature.model_dump(mode="json")
    _check_verdict_evidence(run, verdict, verification)
    run.verdict = verdict
    if verification is not None:
        run.verification = verification.model_dump(mode="json")
    if root_cause is not None:
        run.root_cause = root_cause
    if fix_verdict is not None:
        run.fix_verdict = fix_verdict
    if export_gate is not None:
        run.export_gate = export_gate
    if report is not None:
        merged = dict(run.report or {})
        merged.update(sanitize_payload(report))
        run.report = merged
    await session.flush()
    return run


# ------------------------------------------------------------------------------------------ user actions
async def request_cancel(session: AsyncSession, run_id: str, *, actor: str, reason: str | None = None) -> Run:
    """Idempotent cancellation: QUEUED/DRAFT runs are cancelled directly, active runs go to CANCELLING."""
    run = await get_run(session, run_id, lock=True)
    if run.status in (RunStatus.CANCELLED, RunStatus.CANCELLING):
        return run
    if run.status in RUN_TERMINAL:
        raise InvalidStateTransition(
            f"run already finished with status {run.status}", details={"run_id": run_id, "status": run.status.value}
        )
    unleased = run.lease_until is None or run.lease_until < utcnow()
    if run.status in (RunStatus.QUEUED, RunStatus.DRAFT) and unleased:
        return await transition(session, run_id, RunStatus.CANCELLED, reason=reason or "cancelled by user", actor=actor)
    return await transition(session, run_id, RunStatus.CANCELLING, reason=reason or "cancel requested", actor=actor)


RESUME_EVENT = "run.resume"


async def current_pause_seq(session: AsyncSession, run_id: str) -> int | None:
    """Seq of the status change that moved the run into its current ``WAITING_INPUT`` pause.

    Only ``STATUS_CHANGED`` events count: approvals bound to the run also write events while it waits
    (with ``state=WAITING_INPUT``), and they must not make a pending resume look stale."""
    return (
        await session.execute(
            select(func.max(RunEvent.seq)).where(
                RunEvent.run_id == run_id,
                RunEvent.event_type == RunEventType.STATUS_CHANGED,
                RunEvent.state == RunStatus.WAITING_INPUT,
            )
        )
    ).scalar_one_or_none()


async def request_resume(session: AsyncSession, run_id: str, *, actor: str, reason: str = "") -> OutboxMessage:
    """Queue ``run.resume`` for a ``WAITING_INPUT`` run (the worker moves it back to work).

    One message per pause: the dedup key carries the sequence number of the event that paused the run, so
    repeating the request is idempotent and a later pause can be resumed again.
    """
    run = await get_run(session, run_id, lock=True)
    if run.status != RunStatus.WAITING_INPUT:
        raise InvalidStateTransition(
            f"only runs waiting for input can be resumed (status {run.status})",
            details={"run_id": run_id, "status": run.status.value},
        )
    pause_seq = await current_pause_seq(session, run_id)
    return await outbox.add(
        session,
        event_type=RESUME_EVENT,
        aggregate_type="run",
        aggregate_id=run_id,
        dedup_key=f"{RESUME_EVENT}:{run_id}:{int(pause_seq or 0)}",
        project_id=run.project_id,
        payload={
            "run_id": run_id,
            "case_id": run.case_id,
            "requested_by": actor,
            "pause_seq": int(pause_seq or 0),
            "reason": sanitize_text(reason, max_len=500),
        },
    )


RETRYABLE_STATUSES: frozenset[RunStatus] = frozenset(
    {RunStatus.FAILED, RunStatus.CANCELLED, RunStatus.BUDGET_EXHAUSTED, RunStatus.POLICY_DENIED}
)


async def retry(
    session: AsyncSession,
    run_id: str,
    *,
    actor: str,
    reason: str,
    idempotency_key: str,
) -> EnqueueResult:
    """New attempt (new run, same immutable run spec) of a failed/cancelled/exhausted run."""
    run = await get_run(session, run_id)
    if run.status not in RETRYABLE_STATUSES:
        raise InvalidStateTransition(
            f"only failed, cancelled, budget-exhausted or policy-denied runs can be retried (status {run.status})",
            details={"run_id": run_id, "status": run.status.value},
        )
    spec = await session.get(RunSpec, run.run_spec_id)
    if spec is None:
        raise NotFoundError("run spec not found")
    budgets = Budgets.model_validate(spec.params.get("budgets") or {})
    params = {"retry_of": run.id, "run_spec_id": spec.id, "reason": sanitize_text(reason)}
    return await enqueue(
        session,
        project_id=run.project_id,
        case_id=run.case_id,
        created_by=actor,
        kind=run.kind,
        idempotency_key=idempotency_key,
        params=params,
        profile=run.profile,
        data_mode=run.data_mode,
        budgets=budgets,
        source_id=spec.source_id,
        plan_id=spec.plan_id,
        parent_run_id=run.id,
        capsule_id=run.capsule_id,
        attempt_no=run.attempt_no + 1,
        run_spec_id=spec.id,
    )


async def queue_depth(session: AsyncSession) -> int:
    return int(
        (
            await session.execute(select(func.count()).select_from(Run).where(Run.status == RunStatus.QUEUED))
        ).scalar_one()
    )
