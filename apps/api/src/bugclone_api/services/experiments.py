# SPDX-License-Identifier: Apache-2.0
"""Experiments (Master §11, FP-13): repeated / perturbed executions of a reproduced case (flakiness rate,
fault injection, cross-browser, event order, differential, version variants). The API validates and queues
``experiment.start``; the orchestrator runs the attempts and reports them back with
:func:`record_attempt` / :func:`finish`, which keep the stored ``ExperimentResult`` authoritative."""

from __future__ import annotations

import json
from collections.abc import Sequence
from typing import Any, cast

from pydantic import ValidationError
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from bugclone_api.db.models import Case, Experiment, ExperimentAttempt, Project
from bugclone_api.errors import IdempotencyConflictError
from bugclone_api.services import outbox
from bugclone_api.services._common import sanitize_text, utcnow
from bugclone_domain.canonical import content_hash
from bugclone_domain.enums import RunStatus
from bugclone_domain.errors import ConflictError, NotFoundError, PolicyDeniedError, ValidationFailedError
from bugclone_domain.ids import new_id
from bugclone_domain.models.api import ExperimentCreate, ExperimentOut
from bugclone_domain.models.faults import DuplicateScenario, FailureScenario, FaultProfile
from bugclone_domain.models.platform import AttemptSummary, ExperimentResult
from bugclone_domain.models.policy import ProjectPolicy
from bugclone_domain.state import RUN_TERMINAL

START_EVENT = "experiment.start"
CANCEL_EVENT = "experiment.cancel"
MAX_ACTIVE_PER_CASE = 5
MAX_FAULT_PROFILE_BYTES = 16 * 1024
ACTIVE_STATUSES = frozenset(set(RunStatus) - RUN_TERMINAL - {RunStatus.DRAFT})
FINAL_STATUSES = frozenset({RunStatus.COMPLETED, RunStatus.FAILED, RunStatus.BUDGET_EXHAUSTED, RunStatus.POLICY_DENIED})


def _fault_errors(exc: ValidationError) -> list[dict[str, Any]]:
    # Locations and messages only: the submitted values are never echoed back.
    return [
        {"loc": ["fault_profile", *(str(part) for part in err.get("loc", ()))], "msg": str(err.get("msg", ""))[:300]}
        for err in exc.errors()[:20]
    ]


def _check_fault_semantics(profile: FaultProfile) -> None:
    """Scenarios the model accepts but that cannot mean anything (typed 422, ``details.rule``)."""
    for index, scenario in enumerate(profile.scenarios):
        if isinstance(scenario, FailureScenario | DuplicateScenario) and scenario.rate == 0:
            raise ValidationFailedError(
                f"scenarios[{index}]: a {scenario.kind} scenario with rate 0 never applies",
                details={"rule": "zero_rate", "scenario_index": index},
            )


def fault_of(request: ExperimentCreate) -> FaultProfile | None:
    """The typed fault profile of a ``fault_injection`` request (contracts 0.11 §8): ``fault``, or the
    free-form ``fault_profile`` validated against :class:`FaultProfile` (422 when it does not conform).

    Duplicate delivery of non-idempotent methods is only possible when ``only_methods`` lists them
    explicitly (the default is GET/PUT/DELETE); protocol rules (a ``tcp`` profile allows only delay and
    reset/timeout failures without filters) come from the model."""
    if request.kind != "fault_injection":
        if request.fault_profile:
            raise ValidationFailedError("fault_profile is only valid for fault_injection experiments")
        return None
    if request.fault is not None:
        profile = request.fault
    elif not request.fault_profile:
        raise ValidationFailedError("fault_injection experiments need a fault profile (fault or fault_profile)")
    else:
        if len(json.dumps(request.fault_profile, default=str)) > MAX_FAULT_PROFILE_BYTES:
            raise ValidationFailedError("fault_profile is too large", details={"max_bytes": MAX_FAULT_PROFILE_BYTES})
        try:
            profile = FaultProfile.model_validate(request.fault_profile)
        except ValidationError as exc:
            raise ValidationFailedError(
                "fault_profile does not conform to FaultProfile", details={"errors": _fault_errors(exc)}
            ) from exc
    _check_fault_semantics(profile)
    return profile


def validate_request(request: ExperimentCreate) -> FaultProfile | None:
    """Kind-specific rules the DTO cannot express (422 ``VALIDATION_FAILED``); returns the typed fault
    profile of a ``fault_injection`` request."""
    if request.seeds and len(request.seeds) > request.attempts:
        raise ValidationFailedError("more seeds than attempts", details={"seeds": len(request.seeds)})
    if len(set(request.seeds)) != len(request.seeds):
        raise ValidationFailedError("seeds must be unique")
    if any(seed < 0 or seed > 2**63 - 1 for seed in request.seeds):
        raise ValidationFailedError("seeds must be non-negative 64-bit integers")
    if len(set(request.browsers)) != len(request.browsers):
        raise ValidationFailedError("browsers must be unique")
    if request.kind == "cross_browser" and len(request.browsers) < 2:
        raise ValidationFailedError("cross_browser experiments need at least two browsers")
    if request.kind != "cross_browser" and len(request.browsers) > 1:
        raise ValidationFailedError("only cross_browser experiments may list several browsers")
    return fault_of(request)


async def create(
    session: AsyncSession, *, project: Project, case: Case, created_by: str, request: ExperimentCreate
) -> tuple[Experiment, bool]:
    """Idempotent on (project, ``idempotency_key``); returns ``(experiment, created)``."""
    spec = request.model_dump(mode="json", exclude={"idempotency_key"})
    req_hash = content_hash({"case_id": case.id, "spec": spec})
    existing = (
        await session.execute(
            select(Experiment).where(
                Experiment.project_id == project.id, Experiment.idempotency_key == request.idempotency_key
            )
        )
    ).scalar_one_or_none()
    if existing is not None:
        if existing.request_hash == req_hash:
            return existing, False
        raise IdempotencyConflictError(
            "idempotency key was already used for a different experiment", details={"experiment_id": existing.id}
        )
    fault = validate_request(request)
    policy = ProjectPolicy.model_validate(project.policy)
    if case.run_profile not in policy.allowed_profiles:
        raise PolicyDeniedError(f"run profile {case.run_profile.value} is not allowed by the project policy")
    active = await session.scalar(
        select(func.count())
        .select_from(Experiment)
        .where(Experiment.case_id == case.id, Experiment.status.in_(ACTIVE_STATUSES))
    )
    if (active or 0) >= MAX_ACTIVE_PER_CASE:
        raise ConflictError(
            "too many active experiments for this case; wait or cancel one",
            details={"active": int(active or 0), "limit": MAX_ACTIVE_PER_CASE},
        )
    experiment = Experiment(
        id=new_id(),
        project_id=project.id,
        case_id=case.id,
        kind=request.kind,
        status=RunStatus.QUEUED,
        spec=spec,
        result=None,
        idempotency_key=request.idempotency_key,
        request_hash=req_hash,
        created_by=created_by,
    )
    session.add(experiment)
    await session.flush()
    await outbox.add(
        session,
        event_type=START_EVENT,
        aggregate_type="experiment",
        aggregate_id=experiment.id,
        project_id=project.id,
        payload={
            "experiment_id": experiment.id,
            "project_id": project.id,
            "case_id": case.id,
            "kind": request.kind,
            "attempts": request.attempts,
            "spec": spec,
            # The validated, typed fault profile (one form for executors, whichever field the client used).
            **(
                {"fault": fault.model_dump(mode="json"), "fault_fingerprint": fault.fingerprint()}
                if fault is not None
                else {}
            ),
        },
    )
    return experiment, True


async def get(session: AsyncSession, experiment_id: str) -> Experiment:
    experiment = await session.get(Experiment, experiment_id)
    if experiment is None:
        raise NotFoundError("experiment not found")
    return experiment


async def attempts_of(session: AsyncSession, experiment_id: str) -> Sequence[ExperimentAttempt]:
    return (
        (
            await session.execute(
                select(ExperimentAttempt)
                .where(ExperimentAttempt.experiment_id == experiment_id)
                .order_by(ExperimentAttempt.attempt)
            )
        )
        .scalars()
        .all()
    )


async def cancel(session: AsyncSession, experiment: Experiment) -> Experiment:
    if experiment.status in RUN_TERMINAL:
        raise ConflictError("experiment is already finished", details={"status": experiment.status.value})
    was_queued = experiment.status == RunStatus.QUEUED
    experiment.status = RunStatus.CANCELLED if was_queued else RunStatus.CANCELLING
    if was_queued:
        experiment.finished_at = utcnow()
    await session.flush()
    await outbox.add(
        session,
        event_type=CANCEL_EVENT,
        aggregate_type="experiment",
        aggregate_id=experiment.id,
        project_id=experiment.project_id,
        payload={"experiment_id": experiment.id, "project_id": experiment.project_id},
    )
    return experiment


# ------------------------------------------------------------------------------------------ worker side
async def mark_running(session: AsyncSession, experiment_id: str) -> Experiment:
    """Worker: QUEUED -> SEARCHING (a cancelled experiment stays cancelled; caller must stop)."""
    experiment = await get(session, experiment_id)
    if experiment.status in RUN_TERMINAL or experiment.status == RunStatus.CANCELLING:
        return experiment
    experiment.status = RunStatus.SEARCHING
    await session.flush()
    return experiment


async def record_attempt(
    session: AsyncSession, experiment_id: str, attempt: AttemptSummary, *, run_id: str | None = None
) -> ExperimentAttempt:
    """Worker: store one attempt (idempotent on ``(experiment, attempt)``)."""
    experiment = await get(session, experiment_id)
    attempts = int(experiment.spec.get("attempts", 0))
    if attempt.attempt < 1 or attempt.attempt > attempts:
        raise ValidationFailedError("attempt number out of range", details={"attempts": attempts})
    existing = (
        await session.execute(
            select(ExperimentAttempt).where(
                ExperimentAttempt.experiment_id == experiment_id, ExperimentAttempt.attempt == attempt.attempt
            )
        )
    ).scalar_one_or_none()
    if existing is not None:
        return existing
    row = ExperimentAttempt(
        id=new_id(),
        experiment_id=experiment_id,
        attempt=attempt.attempt,
        run_id=run_id,
        seed=attempt.seed,
        outcome=sanitize_text(attempt.outcome, max_len=32),
        duration_ms=max(0, attempt.duration_ms),
        evidence_refs=[str(ref)[:300] for ref in attempt.evidence_refs[:50]],
        parameters=dict(attempt.parameters),
    )
    session.add(row)
    await session.flush()
    return row


async def finish(
    session: AsyncSession, experiment_id: str, result: ExperimentResult, *, status: RunStatus = RunStatus.COMPLETED
) -> Experiment:
    """Worker: store the final result. The stored attempts are authoritative for counts."""
    if status not in FINAL_STATUSES and status != RunStatus.CANCELLED:
        raise ValidationFailedError("experiment can only finish in a terminal status")
    experiment = await get(session, experiment_id)
    if experiment.status in RUN_TERMINAL:
        return experiment
    if result.experiment_id != experiment.id or result.case_id != experiment.case_id:
        raise ValidationFailedError("result does not belong to this experiment")
    rows = await attempts_of(session, experiment_id)
    summaries = [_attempt_summary(r) for r in rows]
    stored = result.model_copy(
        update={
            "attempts": summaries or result.attempts,
            "sample_count": len(summaries) if summaries else result.sample_count,
        }
    )
    experiment.result = stored.model_dump(mode="json")
    experiment.status = status
    experiment.finished_at = utcnow()
    await session.flush()
    return experiment


def _attempt_summary(row: ExperimentAttempt) -> AttemptSummary:
    return AttemptSummary(
        attempt=row.attempt,
        seed=row.seed,
        outcome=row.outcome,
        duration_ms=row.duration_ms,
        evidence_refs=list(row.evidence_refs or []),
        parameters=dict(row.parameters or {}),
    )


async def experiment_out(session: AsyncSession, experiment: Experiment) -> ExperimentOut:
    result: ExperimentResult | None = None
    if experiment.result:
        result = ExperimentResult.model_validate(experiment.result)
    else:
        rows = await attempts_of(session, experiment.id)
        if rows:
            # Partial progress while running: attempts so far, no verdict yet.
            result = ExperimentResult(
                experiment_id=experiment.id,
                case_id=experiment.case_id,
                run_ids=[r.run_id for r in rows if r.run_id],
                kind=cast(Any, experiment.kind),
                profile_fingerprint="",
                strict_verdict="PENDING",
                attempts=[_attempt_summary(r) for r in rows],
                sample_count=len(rows),
                parameters=_parameters(experiment.spec),
            )
    attempts = (experiment.spec or {}).get("attempts")
    return ExperimentOut(
        id=experiment.id,
        case_id=experiment.case_id,
        status=experiment.status,
        result=result,
        created_at=experiment.created_at,
        project_id=experiment.project_id,
        kind=experiment.kind,
        attempts=attempts if isinstance(attempts, int) and attempts >= 1 else None,
        finished_at=experiment.finished_at,
    )


def _parameters(spec: dict[str, Any]) -> dict[str, Any]:
    return {k: spec[k] for k in ("attempts", "seeds", "browsers") if k in spec}
