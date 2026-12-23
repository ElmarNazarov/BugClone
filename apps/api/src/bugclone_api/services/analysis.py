# SPDX-License-Identifier: Apache-2.0
"""Case analysis requests, analysis results and human-reviewed test plans (FR-08..FR-12, FR-19).

``request`` only records intent (Analysis PENDING + ``case.analyze`` outbox message); a worker runs the
deterministic/LLM analysis and calls ``record_result``. ``submit_plan`` validates a human-edited plan with
``bugclone_domain.compile.compile_executable_plan`` and asks for a ``LAUNCH_PLAN`` approval bound to the
plan's spec hash, so any edit after approval invalidates it (T-29).

Concurrency: the worker records its result while the user may already submit a plan or start a run.
Neither user command reads the analysis or depends on the case state the worker sets, so their
writes to those rows are single ``UPDATE`` statements that bump ``version`` without requiring the
version the request happened to read; the worker's own read-modify-write of the analysis row holds a
row lock (PostgreSQL). A stale ``expected_version`` on a case edit is still a ``VERSION_CONFLICT``.
"""

from __future__ import annotations

from typing import Literal, cast

from sqlalchemy import select, update
from sqlalchemy.ext.asyncio import AsyncSession

from bugclone_api.db.models import Analysis, Approval, Case, Hypothesis, Observation, TestPlanRecord
from bugclone_api.errors import IdempotencyConflictError
from bugclone_api.services import approvals, outbox
from bugclone_api.services import conflicts as conflict_service
from bugclone_api.services._common import sanitize_text
from bugclone_domain.canonical import content_hash
from bugclone_domain.compile import compile_executable_plan
from bugclone_domain.enums import ApprovalType, CaseState
from bugclone_domain.errors import ConflictError, NotFoundError, ValidationFailedError
from bugclone_domain.ids import new_id
from bugclone_domain.models.api import AnalysisOut
from bugclone_domain.models.approvals import ApprovalScope
from bugclone_domain.models.evidence import AnalysisResult, CodeReference, MissingInput
from bugclone_domain.models.evidence import Hypothesis as HypothesisModel
from bugclone_domain.models.evidence import Observation as ObservationModel
from bugclone_domain.models.oracle import TestPlan

PENDING = "PENDING"
RUNNING = "RUNNING"
DONE = "DONE"
FAILED = "FAILED"
OPEN_STATUSES = (PENDING, RUNNING)


async def latest(session: AsyncSession, case_id: str, *, fresh: bool = False) -> Analysis | None:
    """The case's latest analysis; ``fresh`` re-reads a row this session already holds (a worker may have
    recorded the result since)."""
    stmt = select(Analysis).where(Analysis.case_id == case_id).order_by(Analysis.created_at.desc(), Analysis.id.desc())
    if fresh:
        stmt = stmt.execution_options(populate_existing=True)
    return (await session.execute(stmt)).scalars().first()


async def request(session: AsyncSession, *, case: Case, requested_by: str) -> tuple[Analysis, bool]:
    """Queue an analysis; an open (PENDING/RUNNING) analysis is reused. Returns ``(analysis, created)``."""
    if case.state in (CaseState.DELETING, CaseState.DELETED):
        raise ConflictError(f"case is {case.state.value}")
    current = await latest(session, case.id)
    if current is not None and current.status in OPEN_STATUSES:
        return current, False
    analysis = Analysis(id=new_id(), case_id=case.id, status=PENDING, requested_by=requested_by)
    session.add(analysis)
    await session.flush()
    await outbox.add(
        session,
        event_type="case.analyze",
        aggregate_type="case",
        aggregate_id=case.id,
        dedup_key=f"case.analyze:{analysis.id}",
        project_id=case.project_id,
        payload={"case_id": case.id, "analysis_id": analysis.id},
    )
    return analysis, True


async def record_result(
    session: AsyncSession, *, analysis_id: str, result: AnalysisResult, run_id: str | None = None
) -> Analysis:
    """Persist a worker's analysis result (observations/hypotheses are append-only rows)."""
    analysis = await session.get(Analysis, analysis_id, populate_existing=True, with_for_update=row_lock(session))
    if analysis is None:
        raise NotFoundError("analysis not found")
    if analysis.case_id != result.case_id:
        raise ValidationFailedError("analysis result belongs to a different case")
    if analysis.status == DONE:
        return analysis
    for obs in result.observations:
        session.add(
            Observation(
                id=new_id(),
                case_id=analysis.case_id,
                run_id=run_id,
                source_artifact_id=obs.source_artifact_id,
                locator=obs.locator.model_dump(mode="json") if obs.locator else None,
                fact_kind=obs.fact_kind,
                text_sanitized=sanitize_text(obs.text_sanitized, max_len=4000),
                confidence_class=obs.confidence_class,
                extractor=obs.extractor[:100],
                data=obs.data,
            )
        )
    for hyp in result.hypotheses:
        session.add(
            Hypothesis(
                id=new_id(),
                case_id=analysis.case_id,
                run_id=run_id or hyp.run_id,
                statement=sanitize_text(hyp.statement, max_len=2000),
                evidence_refs=list(hyp.evidence_refs),
                predicted_signal=sanitize_text(hyp.predicted_signal, max_len=2000),
                test_plan_ref=hyp.test_plan_ref,
                state=hyp.state,
            )
        )
    analysis.status = DONE
    analysis.run_id = run_id
    analysis.verdict_hint = result.verdict_hint
    analysis.missing_inputs = [m.model_dump(mode="json") for m in result.missing_inputs]
    analysis.code_refs = [c.model_dump(mode="json") for c in result.code_refs]
    analysis.warnings = [sanitize_text(w) for w in result.warnings]
    analysis.conflicts = conflict_service.encode(conflict_service.from_result(result))
    # A plan the user submitted while the analysis ran stays linked unless the analysis proposes one.
    analysis.plan_id = result.proposed_plan_id or analysis.plan_id
    await session.flush()
    blocking = any(m.blocking for m in result.missing_inputs)
    await _settle_case(session, analysis.case_id, CaseState.NEEDS_INPUT if blocking else CaseState.READY)
    return analysis


#: Case states an analysis result may move between; a started run, a closed or deleted case keep theirs.
ANALYSIS_SETTLES = (CaseState.DRAFT, CaseState.NEEDS_INPUT, CaseState.READY)


async def _settle_case(session: AsyncSession, case_id: str, state: CaseState) -> None:
    """Move the case to ``state`` if it is still in an analysis state (one conditional UPDATE).

    A run started meanwhile already moved the case to IN_PROGRESS; that write wins without either side
    failing on the version the other bumped.
    """
    await session.execute(
        update(Case)
        .where(Case.id == case_id, Case.state.in_(ANALYSIS_SETTLES), Case.state != state)
        .values(state=state, version=Case.version + 1)
        .execution_options(synchronize_session="fetch")
    )


async def _link_plan(session: AsyncSession, case_id: str, plan_record_id: str) -> None:
    """Point the case's latest analysis at a submitted plan.

    A blind write (the submission never reads the analysis), so it must not fail because the worker
    recorded the analysis result after this request read the row: one UPDATE that bumps the version
    without requiring the old one.
    """
    analysis_id = (
        await session.execute(
            select(Analysis.id)
            .where(Analysis.case_id == case_id)
            .order_by(Analysis.created_at.desc(), Analysis.id.desc())
            .limit(1)
        )
    ).scalar_one_or_none()
    if analysis_id is None:
        return
    await session.execute(
        update(Analysis)
        .where(Analysis.id == analysis_id)
        .values(plan_id=plan_record_id, version=Analysis.version + 1)
        .execution_options(synchronize_session="fetch")
    )


def row_lock(session: AsyncSession) -> bool:
    """Row locks on PostgreSQL; SQLite serializes writers."""
    return session.bind is not None and session.bind.dialect.name == "postgresql"


async def mark_failed(session: AsyncSession, *, analysis_id: str, error: str) -> Analysis:
    analysis = await session.get(Analysis, analysis_id, populate_existing=True, with_for_update=row_lock(session))
    if analysis is None:
        raise NotFoundError("analysis not found")
    analysis.status = FAILED
    analysis.warnings = [*analysis.warnings, sanitize_text(error)]
    await session.flush()
    return analysis


def plan_scope(case: Case, plan: TestPlan) -> ApprovalScope:
    if plan.device is not None:
        # FP-18..20: the plan runs on a device host; the approved object (spec_hash) covers the device profile and
        # the pinned case and control build digests.
        device = plan.device
        return ApprovalScope(
            approval_type=ApprovalType.LAUNCH_PLAN,
            project_id=case.project_id,
            case_id=case.id,
            spec_hash=plan.spec_hash(),
            action="launch_plan",
            materials=[plan.plan_id, device.case_build.sha256, device.control_build.sha256],
            destinations=[f"device-host:{device.profile.platform}"],
            expected_effect=(
                f"run the reviewed oracle plan in fresh {device.profile.platform} device sessions with the pinned "
                "case build (baseline and replays) and control build (negative control)"
            ),
        )
    return ApprovalScope(
        approval_type=ApprovalType.LAUNCH_PLAN,
        project_id=case.project_id,
        case_id=case.id,
        spec_hash=plan.spec_hash(),
        action="launch_plan",
        materials=[plan.plan_id],
        destinations=["local-sandbox"],
        expected_effect="run the reviewed oracle plan against a sandboxed copy of the application",
    )


async def submit_plan(
    session: AsyncSession,
    *,
    case: Case,
    plan: TestPlan,
    submitted_by: str,
    ttl_seconds: int,
) -> tuple[TestPlanRecord, Approval]:
    if plan.case_id != case.id:
        raise ValidationFailedError("plan.case_id must match the case", details={"case_id": case.id})
    if case.state in (CaseState.DELETING, CaseState.DELETED):
        raise ConflictError(f"case is {case.state.value}")
    compiled_spec, _executable = compile_executable_plan(plan.oracle)
    normalized = plan.model_copy(update={"oracle": compiled_spec})
    spec_hash = normalized.spec_hash()
    existing = (
        await session.execute(
            select(TestPlanRecord).where(TestPlanRecord.case_id == case.id, TestPlanRecord.plan_key == plan.plan_id)
        )
    ).scalar_one_or_none()
    if existing is not None and existing.spec_hash != spec_hash:
        raise IdempotencyConflictError(
            "a different plan with this plan_id already exists; submit edits under a new plan_id",
            details={"plan_id": plan.plan_id},
        )
    approval = await approvals.request(
        session,
        scope=plan_scope(case, normalized),
        requested_by=submitted_by,
        ttl_seconds=ttl_seconds,
        reason=f"launch reviewed test plan {plan.plan_id}",
    )
    if existing is None:
        existing = TestPlanRecord(
            id=new_id(),
            case_id=case.id,
            project_id=case.project_id,
            plan_key=plan.plan_id,
            plan=normalized.model_dump(mode="json"),
            spec_hash=spec_hash,
            app_spec_hash=normalized.app_spec_hash,
            planner=normalized.provenance.planner,
            approval_id=approval.id,
            created_by=submitted_by,
        )
        session.add(existing)
    else:
        existing.approval_id = approval.id
    await session.flush()
    await _link_plan(session, case.id, existing.id)
    return existing, approval


async def latest_plan(session: AsyncSession, case_id: str) -> TestPlanRecord | None:
    return (
        (
            await session.execute(
                select(TestPlanRecord)
                .where(TestPlanRecord.case_id == case_id)
                .order_by(TestPlanRecord.created_at.desc(), TestPlanRecord.id.desc())
            )
        )
        .scalars()
        .first()
    )


async def get_plan(session: AsyncSession, case: Case, plan_id: str) -> TestPlanRecord:
    record = (
        (
            await session.execute(
                select(TestPlanRecord).where(
                    TestPlanRecord.case_id == case.id,
                    (TestPlanRecord.id == plan_id) | (TestPlanRecord.plan_key == plan_id),
                )
            )
        )
        .scalars()
        .first()
    )
    if record is None:
        raise NotFoundError("plan not found")
    return record


def plan_hash(record: TestPlanRecord) -> str:
    return content_hash(record.plan)


def observation_out(row: Observation) -> ObservationModel:
    return ObservationModel.model_validate(
        {
            "id": row.id,
            "case_id": row.case_id,
            "source_artifact_id": row.source_artifact_id,
            "locator": row.locator,
            "fact_kind": row.fact_kind,
            "text_sanitized": row.text_sanitized,
            "confidence_class": row.confidence_class,
            "extractor": row.extractor,
            "data": row.data,
        }
    )


def hypothesis_out(row: Hypothesis) -> HypothesisModel:
    return HypothesisModel(
        id=row.id,
        case_id=row.case_id,
        run_id=row.run_id,
        statement=row.statement,
        evidence_refs=list(row.evidence_refs),
        predicted_signal=row.predicted_signal,
        test_plan_ref=row.test_plan_ref,
        state=row.state,
        created_at=row.created_at,
    )


async def observations_for(session: AsyncSession, case_id: str, limit: int = 500) -> list[Observation]:
    return list(
        (
            await session.execute(
                select(Observation).where(Observation.case_id == case_id).order_by(Observation.id).limit(limit)
            )
        )
        .scalars()
        .all()
    )


async def hypotheses_for(session: AsyncSession, case_id: str, limit: int = 500) -> list[Hypothesis]:
    return list(
        (
            await session.execute(
                select(Hypothesis).where(Hypothesis.case_id == case_id).order_by(Hypothesis.id).limit(limit)
            )
        )
        .scalars()
        .all()
    )


async def to_out(session: AsyncSession, case: Case) -> AnalysisOut:
    analysis = await latest(session, case.id, fresh=True)
    plan_record = await latest_plan(session, case.id)
    warnings = list(analysis.warnings) if analysis else []
    if analysis is not None and analysis.status in OPEN_STATUSES:
        warnings.append(f"analysis {analysis.status.lower()}; poll again for results")
    if analysis is None:
        warnings.append("no analysis requested yet; POST /cases/{id}/analyze")
    plan = TestPlan.model_validate(plan_record.plan) if plan_record else None
    observations = await observations_for(session, case.id)
    return AnalysisOut(
        case_id=case.id,
        observations=[observation_out(o) for o in observations],
        hypotheses=[hypothesis_out(h) for h in await hypotheses_for(session, case.id)],
        missing_inputs=[MissingInput.model_validate(m) for m in (analysis.missing_inputs if analysis else [])],
        code_refs=[CodeReference.model_validate(c) for c in (analysis.code_refs if analysis else [])],
        plan=plan,
        plan_approval_id=plan_record.approval_id if plan_record else None,
        verdict_hint=analysis.verdict_hint if analysis else "NEEDS_INPUT",
        warnings=warnings,
        status=_status(analysis),
        conflicts=conflict_service.current(analysis, observations),
    )


def _status(analysis: Analysis | None) -> Literal["PENDING", "RUNNING", "DONE", "FAILED"] | None:
    if analysis is None:
        return None
    status = analysis.status
    if status in (PENDING, RUNNING, DONE, FAILED):
        return cast(Literal["PENDING", "RUNNING", "DONE", "FAILED"], status)
    return None
