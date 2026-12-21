# SPDX-License-Identifier: Apache-2.0
"""Experiments (Master §11, FP-13): queued flakiness / fault / cross-browser / event-order / differential
experiments on a case. Executed by the orchestrator (``experiment.start``); results are read here."""

from __future__ import annotations

from fastapi import APIRouter, Depends, Query
from fastapi.responses import JSONResponse
from sqlalchemy import select

from bugclone_api.auth import Ctx, get_ctx
from bugclone_api.db.models import Experiment
from bugclone_api.pagination import paginate
from bugclone_api.routers._common import CursorQuery, LimitQuery
from bugclone_api.services import access, experiments
from bugclone_domain.enums import RunStatus, Scope
from bugclone_domain.models.api import ExperimentCreate, ExperimentOut, Page

router = APIRouter(tags=["experiments"])


async def _require_experiment(ctx: Ctx, experiment_id: str, scope: Scope, *, for_write: bool = False) -> Experiment:
    experiment = await ctx.session.get(Experiment, experiment_id)
    if experiment is None:
        raise access.not_found("experiment")
    await access.require_case(ctx.session, ctx.principal, experiment.case_id, scope, for_write=for_write)
    return experiment


@router.post("/cases/{case_id}/experiments", response_model=ExperimentOut, status_code=202)
async def create_experiment(case_id: str, body: ExperimentCreate, ctx: Ctx = Depends(get_ctx)) -> JSONResponse:
    """Developer+ (``run:write``). Idempotent on ``idempotency_key``; nothing runs until a worker picks it up."""
    case, project_access = await access.require_case(
        ctx.session, ctx.principal, case_id, Scope.RUN_WRITE, for_write=True
    )
    experiment, created = await experiments.create(
        ctx.session, project=project_access.project, case=case, created_by=ctx.principal.id, request=body
    )
    if created:
        await ctx.audit(
            "experiment.create",
            project_id=case.project_id,
            subject_ref=f"experiment:{experiment.id}",
            metadata={"case_id": case.id, "kind": body.kind, "attempts": body.attempts},
        )
        await ctx.commit()
    out = await experiments.experiment_out(ctx.session, experiment)
    return JSONResponse(
        status_code=202 if created else 200,
        content=out.model_dump(mode="json"),
        headers={"Location": f"/api/v1/experiments/{experiment.id}"},
    )


@router.get("/cases/{case_id}/experiments", response_model=Page[ExperimentOut])
async def list_experiments(
    case_id: str,
    status: RunStatus | None = Query(None),
    limit: int = LimitQuery,
    cursor: str | None = CursorQuery,
    ctx: Ctx = Depends(get_ctx),
) -> Page[ExperimentOut]:
    case, _ = await access.require_case(ctx.session, ctx.principal, case_id, Scope.RUN_READ)
    stmt = select(Experiment).where(Experiment.case_id == case.id)
    if status is not None:
        stmt = stmt.where(Experiment.status == status)
    rows, next_cursor = await paginate(ctx.session, stmt, Experiment.id, limit=limit, cursor=cursor)
    items = [await experiments.experiment_out(ctx.session, row) for row in rows]
    return Page[ExperimentOut](items=items, next_cursor=next_cursor)


@router.get("/experiments/{experiment_id}", response_model=ExperimentOut)
async def get_experiment(experiment_id: str, ctx: Ctx = Depends(get_ctx)) -> ExperimentOut:
    experiment = await _require_experiment(ctx, experiment_id, Scope.RUN_READ)
    return await experiments.experiment_out(ctx.session, experiment)


@router.post("/experiments/{experiment_id}/cancel", response_model=ExperimentOut)
async def cancel_experiment(experiment_id: str, ctx: Ctx = Depends(get_ctx)) -> ExperimentOut:
    experiment = await _require_experiment(ctx, experiment_id, Scope.RUN_WRITE, for_write=True)
    experiment = await experiments.cancel(ctx.session, experiment)
    await ctx.audit(
        "experiment.cancel",
        project_id=experiment.project_id,
        subject_ref=f"experiment:{experiment.id}",
        metadata={"status": experiment.status.value},
    )
    await ctx.commit()
    return await experiments.experiment_out(ctx.session, experiment)
