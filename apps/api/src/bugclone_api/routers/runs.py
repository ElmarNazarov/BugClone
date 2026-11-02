"""Runs: status, event stream (SSE + JSON polling), cancel/retry, results and capsule requests."""

from __future__ import annotations

import asyncio
import time
from collections.abc import AsyncIterator
from typing import Any

from fastapi import APIRouter, Depends, Header, Query, Request
from fastapi.responses import JSONResponse
from sqlalchemy import select
from sse_starlette.sse import EventSourceResponse

from bugclone_api.auth import Ctx, credential_still_valid, get_ctx
from bugclone_api.db.models import Candidate, DatasetReportRecord, OracleRun, Run, RunSpec
from bugclone_api.errors import InvalidRequestError
from bugclone_api.pagination import paginate
from bugclone_api.principal import AuthPrincipal
from bugclone_api.routers._common import CursorQuery, LimitQuery
from bugclone_api.services import access, analysis, capsules, runs
from bugclone_api.state import AppState
from bugclone_api.views import event_out, run_out
from bugclone_domain.enums import RunEventType, RunKind, RunStatus, Scope
from bugclone_domain.errors import BugCloneError, ConflictError, NotFoundError
from bugclone_domain.models.api import (
    CandidateOut,
    CapsuleCreate,
    CapsuleOut,
    DatasetOut,
    Page,
    ReportOut,
    RunEventOut,
    RunOut,
    RunRetry,
)
from bugclone_domain.models.dataset import DatasetReport
from bugclone_domain.models.oracle import OracleResult, VerificationSummary
from bugclone_domain.state import RUN_TERMINAL

router = APIRouter(tags=["runs"])

SSE_BATCH = 200
MAX_CANDIDATES_IN_DATASET = 1000


@router.get("/projects/{project_id}/runs", response_model=Page[RunOut])
async def list_project_runs(
    project_id: str,
    status: RunStatus | None = Query(None),
    kind: RunKind | None = Query(None),
    limit: int = LimitQuery,
    cursor: str | None = CursorQuery,
    ctx: Ctx = Depends(get_ctx),
) -> Page[RunOut]:
    """Runs of every case of a project, newest first (web UI run list)."""
    await access.require_project(ctx.session, ctx.principal, project_id, Scope.RUN_READ)
    stmt = select(Run).where(Run.project_id == project_id)
    if status is not None:
        stmt = stmt.where(Run.status == status)
    if kind is not None:
        stmt = stmt.where(Run.kind == kind)
    rows, next_cursor = await paginate(ctx.session, stmt, Run.id, limit=limit, cursor=cursor)
    return Page[RunOut](items=[await run_out(ctx.session, r) for r in rows], next_cursor=next_cursor)


@router.get("/runs/{run_id}", response_model=RunOut)
async def get_run(run_id: str, ctx: Ctx = Depends(get_ctx)) -> RunOut:
    run, _ = await access.require_run(ctx.session, ctx.principal, run_id, Scope.RUN_READ)
    return await run_out(ctx.session, run)


def _start_seq(after: int | None, last_event_id: str | None) -> int:
    if after is not None:
        return after
    if last_event_id is None or last_event_id.strip() == "":
        return 0
    value = last_event_id.strip()
    if not value.isdigit():
        raise InvalidRequestError("Last-Event-ID must be the numeric sequence of the last received event")
    return int(value)


async def _still_allowed(state: AppState, principal: AuthPrincipal, run_id: str) -> bool:
    try:
        async with state.db.session() as session:
            if not await credential_still_valid(session, principal):
                return False
            await access.require_run(session, principal, run_id, Scope.RUN_READ)
            return True
    except BugCloneError:
        return False


async def _event_stream(
    request: Request, state: AppState, principal: AuthPrincipal, run_id: str, start: int
) -> AsyncIterator[dict[str, Any]]:
    settings = state.settings
    last_seq = start
    started = time.monotonic()
    last_check = started
    while True:
        async with state.db.session() as session:
            events = [event_out(e) for e in await runs.list_events(session, run_id, after=last_seq, limit=SSE_BATCH)]
            status = (await session.execute(select(Run.status).where(Run.id == run_id))).scalar_one_or_none()
        for out in events:
            last_seq = out.seq
            yield {"id": str(out.seq), "event": out.event_type.value, "data": out.model_dump_json()}
            if out.event_type == RunEventType.RUN_TERMINAL:
                return
        if status is None:
            return
        if status in RUN_TERMINAL and not events:
            return
        if len(events) == SSE_BATCH:
            continue
        now = time.monotonic()
        if now - started > settings.sse_max_seconds:
            return
        if now - last_check > settings.sse_authz_recheck_seconds:
            last_check = now
            if not await _still_allowed(state, principal, run_id):
                return
        if await request.is_disconnected():
            return
        await asyncio.sleep(settings.sse_poll_interval_seconds)


@router.get(
    "/runs/{run_id}/events",
    response_model=Page[RunEventOut],
    responses={200: {"content": {"text/event-stream": {}}, "description": "SSE stream (Accept: text/event-stream)"}},
)
async def run_events(
    run_id: str,
    request: Request,
    after: int | None = Query(None, ge=0, description="Return events with seq > after"),
    limit: int = Query(100, ge=1, le=1000),
    last_event_id: str | None = Header(None, alias="Last-Event-ID"),
    ctx: Ctx = Depends(get_ctx),
) -> Any:
    """SSE with ``Last-Event-ID`` resume when ``Accept: text/event-stream``; otherwise JSON polling."""
    await access.require_run(ctx.session, ctx.principal, run_id, Scope.RUN_READ)
    start = _start_seq(after, last_event_id)
    if "text/event-stream" not in request.headers.get("accept", ""):
        events = await runs.list_events(ctx.session, run_id, after=start, limit=limit + 1)
        more = len(events) > limit
        events = events[:limit]
        page = Page[RunEventOut](
            items=[event_out(e) for e in events], next_cursor=str(events[-1].seq) if more and events else None
        )
        return JSONResponse(content=page.model_dump(mode="json"))
    return EventSourceResponse(
        _event_stream(request, ctx.state, ctx.principal, run_id, start),
        ping=ctx.settings.sse_ping_seconds,
        headers={"Cache-Control": "no-store", "X-Accel-Buffering": "no"},
    )


@router.post("/runs/{run_id}/cancel", response_model=RunOut)
async def cancel_run(run_id: str, ctx: Ctx = Depends(get_ctx)) -> RunOut:
    run, _ = await access.require_run(ctx.session, ctx.principal, run_id, Scope.RUN_WRITE)
    run = await runs.request_cancel(ctx.session, run.id, actor=ctx.principal.id, reason="cancelled via API")
    await ctx.audit("run.cancel", project_id=run.project_id, subject_ref=f"run:{run.id}")
    await ctx.commit()
    return await run_out(ctx.session, run)


@router.post("/runs/{run_id}/retry", response_model=RunOut, status_code=202)
async def retry_run(run_id: str, body: RunRetry, ctx: Ctx = Depends(get_ctx)) -> RunOut:
    run, _ = await access.require_run(ctx.session, ctx.principal, run_id, Scope.RUN_WRITE, for_write=True)
    result = await runs.retry(
        ctx.session, run.id, actor=ctx.principal.id, reason=body.reason, idempotency_key=body.idempotency_key
    )
    if result.created:
        await ctx.audit(
            "run.retry",
            project_id=run.project_id,
            subject_ref=f"run:{result.run.id}",
            metadata={"retry_of": run.id, "attempt_no": result.run.attempt_no},
        )
    await ctx.commit()
    return await run_out(ctx.session, result.run)


@router.get("/runs/{run_id}/datasets", response_model=DatasetOut)
async def run_dataset(run_id: str, ctx: Ctx = Depends(get_ctx)) -> DatasetOut:
    run, _ = await access.require_run(ctx.session, ctx.principal, run_id, Scope.RUN_READ)
    record = await ctx.session.get(DatasetReportRecord, run.id)
    if record is None:
        raise NotFoundError("dataset report not available for this run yet")
    rows = (
        await ctx.session.execute(
            select(Candidate).where(Candidate.run_id == run.id).order_by(Candidate.id).limit(MAX_CANDIDATES_IN_DATASET)
        )
    ).scalars()
    candidates = [
        CandidateOut(
            id=c.id,
            candidate_hash=c.candidate_hash,
            parent_hash=c.parent_hash,
            origin=c.origin,
            row_count=c.row_count,
            bytes=c.bytes,
            constraint_state=c.constraint_state,
            oracle_outcome=c.oracle_state,
            accepted=c.accepted,
        )
        for c in rows
    ]
    return DatasetOut(
        run_id=run.id, report=DatasetReport.model_validate(record.report), graph=record.graph, candidates=candidates
    )


@router.get("/runs/{run_id}/oracle-results", response_model=Page[OracleResult])
async def run_oracle_results(
    run_id: str, limit: int = LimitQuery, cursor: str | None = CursorQuery, ctx: Ctx = Depends(get_ctx)
) -> Page[OracleResult]:
    run, _ = await access.require_run(ctx.session, ctx.principal, run_id, Scope.RUN_READ)
    stmt = select(OracleRun).where(OracleRun.run_id == run.id)
    rows, next_cursor = await paginate(ctx.session, stmt, OracleRun.id, limit=limit, cursor=cursor, descending=False)
    return Page[OracleResult](items=[OracleResult.model_validate(r.result) for r in rows], next_cursor=next_cursor)


@router.get("/runs/{run_id}/report", response_model=ReportOut)
async def run_report(run_id: str, ctx: Ctx = Depends(get_ctx)) -> ReportOut:
    run, _ = await access.require_run(ctx.session, ctx.principal, run_id, Scope.RUN_READ)
    if run.status not in RUN_TERMINAL:
        raise ConflictError("the report is available once the run is terminal", details={"status": run.status.value})
    report: dict[str, Any] = dict(run.report or {})
    dataset_record = await ctx.session.get(DatasetReportRecord, run.id)
    oracle_rows = (
        await ctx.session.execute(select(OracleRun).where(OracleRun.run_id == run.id).order_by(OracleRun.id).limit(200))
    ).scalars()
    observations = [analysis.observation_out(o) for o in await analysis.observations_for(ctx.session, run.case_id)]
    hypotheses = [analysis.hypothesis_out(h) for h in await analysis.hypotheses_for(ctx.session, run.case_id)]
    out = await run_out(ctx.session, run)
    verdict_text = run.verdict.value if run.verdict else "NOT_EVALUATED"
    spec = await ctx.session.get(RunSpec, run.run_spec_id)
    plan_id = spec.plan_id if spec is not None else None
    return ReportOut(
        run_id=run.id,
        case_id=run.case_id,
        kind=run.kind,
        status=run.status,
        verdict=run.verdict,
        root_cause=run.root_cause,
        fix_verdict=run.fix_verdict,
        export_gate=run.export_gate,
        summary=str(report.get("summary") or f"Run finished with status {run.status.value}, verdict {verdict_text}."),
        verification=VerificationSummary.model_validate(run.verification or {}),
        dataset=DatasetReport.model_validate(dataset_record.report) if dataset_record else None,
        oracle_results=[OracleResult.model_validate(r.result) for r in oracle_rows],
        observations=observations,
        hypotheses=hypotheses,
        evidence_refs=[str(ref) for ref in report.get("evidence_refs", [])][:200],
        limitations=[str(item) for item in report.get("limitations", [])][:100],
        privacy_report=dict(report.get("privacy_report") or {}),
        budget=out.budget,
        reference_signature_id=(run.reference_signature or {}).get("signature_id") if run.reference_signature else None,
        plan_id=plan_id,
    )


@router.post("/runs/{run_id}/capsules", response_model=CapsuleOut, status_code=202)
async def request_capsule(run_id: str, body: CapsuleCreate, ctx: Ctx = Depends(get_ctx)) -> CapsuleOut:
    run, project_access = await access.require_run(
        ctx.session, ctx.principal, run_id, Scope.EXPORT_REQUEST, for_write=True
    )
    capsule, created = await capsules.request(
        ctx.session, run=run, project=project_access.project, created_by=ctx.principal.id, body=body
    )
    if created:
        await ctx.audit(
            "capsule.request",
            project_id=run.project_id,
            subject_ref=f"capsule:{capsule.id}",
            metadata={"run_id": run.id, "variant": capsule.variant.value},
        )
    await ctx.commit()
    return capsules.to_out(capsule)
