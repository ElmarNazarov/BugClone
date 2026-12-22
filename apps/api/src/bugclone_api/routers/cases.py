# SPDX-License-Identifier: Apache-2.0
"""Cases, case evidence, analysis, plans, runs and approvals of a case (FR-02..FR-12, FR-19, FR-39)."""

from __future__ import annotations

from fastapi import APIRouter, Depends, Query, Response
from fastapi.responses import JSONResponse
from sqlalchemy import select

from bugclone_api.auth import Ctx, get_ctx
from bugclone_api.db.models import Approval, Artifact, Case, CaseArtifact, Hypothesis, Observation, Run
from bugclone_api.pagination import paginate
from bugclone_api.ports import TextRedactor
from bugclone_api.routers._common import CursorQuery, LimitQuery
from bugclone_api.services import access, analysis, approvals, cases, runs
from bugclone_api.services import conflicts as conflict_service
from bugclone_api.views import approval_out, artifact_out, case_out, etag, run_out, runs_out
from bugclone_domain.enums import ApprovalStatus, ApprovalType, CaseState, DataMode, Scope
from bugclone_domain.errors import ForbiddenError, NotFoundError, PolicyDeniedError, ValidationFailedError
from bugclone_domain.models.api import (
    AnalysisOut,
    ApprovalOut,
    CaseArtifactOut,
    CaseAttach,
    CaseCreate,
    CaseOut,
    CasePatch,
    ConflictResolutionCreate,
    ConflictResolutionOut,
    Page,
    PlanSubmit,
    RunCreate,
    RunOut,
)
from bugclone_domain.models.common import Budgets
from bugclone_domain.models.evidence import Hypothesis as HypothesisModel
from bugclone_domain.models.evidence import Observation as ObservationModel
from bugclone_domain.models.policy import ProjectPolicy

router = APIRouter(tags=["cases"])


def _redactor(ctx: Ctx) -> TextRedactor:
    return ctx.state.ports.redact_text


@router.post("/projects/{project_id}/cases", response_model=CaseOut, status_code=201)
async def create_case(project_id: str, body: CaseCreate, ctx: Ctx = Depends(get_ctx)) -> JSONResponse:
    project_access = await access.require_project(
        ctx.session, ctx.principal, project_id, Scope.CASE_WRITE, for_write=True
    )
    case, created = await cases.create(
        ctx.session,
        project=project_access.project,
        created_by=ctx.principal.id,
        request=body,
        redactor=_redactor(ctx),
    )
    if created:
        await ctx.audit(
            "case.create",
            project_id=project_id,
            subject_ref=f"case:{case.id}",
            metadata={"redaction_count": case.redaction_count, "category": case.category.value},
        )
        await ctx.commit()
    count = await cases.artifact_count(ctx.session, case.id)
    return JSONResponse(
        status_code=201 if created else 200,
        content=case_out(case, count).model_dump(mode="json"),
        headers={"ETag": etag(case.version), "Location": f"/api/v1/cases/{case.id}"},
    )


@router.get("/projects/{project_id}/cases", response_model=Page[CaseOut])
async def list_cases(
    project_id: str,
    state: CaseState | None = Query(None),
    limit: int = LimitQuery,
    cursor: str | None = CursorQuery,
    ctx: Ctx = Depends(get_ctx),
) -> Page[CaseOut]:
    await access.require_project(ctx.session, ctx.principal, project_id, Scope.CASE_READ)
    stmt = select(Case).where(Case.project_id == project_id, Case.state != CaseState.DELETED)
    if state is not None:
        stmt = stmt.where(Case.state == state)
    rows, next_cursor = await paginate(ctx.session, stmt, Case.id, limit=limit, cursor=cursor)
    counts = await cases.artifact_counts(ctx.session, [c.id for c in rows])
    items = [case_out(c, counts[c.id]) for c in rows]
    return Page[CaseOut](items=items, next_cursor=next_cursor)


@router.get("/cases/{case_id}", response_model=CaseOut)
async def get_case(case_id: str, response: Response, ctx: Ctx = Depends(get_ctx)) -> CaseOut:
    case, _ = await access.require_case(ctx.session, ctx.principal, case_id, Scope.CASE_READ)
    response.headers["ETag"] = etag(case.version)
    return case_out(case, await cases.artifact_count(ctx.session, case.id))


@router.patch("/cases/{case_id}", response_model=CaseOut)
async def patch_case(case_id: str, body: CasePatch, response: Response, ctx: Ctx = Depends(get_ctx)) -> CaseOut:
    case, _ = await access.require_case(ctx.session, ctx.principal, case_id, Scope.CASE_WRITE, for_write=True)
    case = await cases.patch(ctx.session, case, body, redactor=_redactor(ctx))
    await ctx.audit(
        "case.update",
        project_id=case.project_id,
        subject_ref=f"case:{case.id}",
        metadata={"fields": sorted(body.model_fields_set - {"expected_version"})},
    )
    await ctx.commit()
    response.headers["ETag"] = etag(case.version)
    return case_out(case, await cases.artifact_count(ctx.session, case.id))


@router.delete("/cases/{case_id}", response_model=ApprovalOut, status_code=202)
async def delete_case(case_id: str, ctx: Ctx = Depends(get_ctx)) -> ApprovalOut:
    case, _ = await access.require_case(ctx.session, ctx.principal, case_id, Scope.PROJECT_ADMIN)
    if case.state in (CaseState.DELETING, CaseState.DELETED):
        raise NotFoundError("case not found")
    approval = await approvals.request(
        ctx.session,
        scope=cases.delete_scope(case),
        requested_by=ctx.principal.id,
        ttl_seconds=ctx.settings.approval_ttl_seconds,
        reason="delete case",
    )
    await ctx.audit(
        "case.delete.requested",
        project_id=case.project_id,
        subject_ref=f"case:{case.id}",
        metadata={"approval_id": approval.id},
    )
    await ctx.commit()
    return approval_out(approval, ctx.settings.web_url)


# ------------------------------------------------------------------------------------------ evidence
@router.post("/cases/{case_id}/artifacts", response_model=CaseArtifactOut, status_code=201)
async def attach_artifact(case_id: str, body: CaseAttach, ctx: Ctx = Depends(get_ctx)) -> JSONResponse:
    case, project_access = await access.require_case(
        ctx.session, ctx.principal, case_id, Scope.CASE_WRITE, for_write=True
    )
    if not project_access.has(Scope.ARTIFACT_READ):
        raise access.forbidden(Scope.ARTIFACT_READ, audit_project_id=case.project_id)
    policy = ProjectPolicy.model_validate(project_access.project.policy)
    link, artifact, created = await cases.attach(
        ctx.session, case=case, request=body, attached_by=ctx.principal.id, policy=policy
    )
    if created:
        await ctx.audit(
            "case.artifact.attach",
            project_id=case.project_id,
            subject_ref=f"case:{case.id}",
            metadata={"artifact_id": artifact.id, "role": body.role.value},
        )
        await ctx.commit()
    out = CaseArtifactOut(case_id=case.id, artifact=artifact_out(artifact), role=link.role)
    return JSONResponse(status_code=201 if created else 200, content=out.model_dump(mode="json"))


@router.get("/cases/{case_id}/artifacts", response_model=Page[CaseArtifactOut])
async def list_case_artifacts(
    case_id: str, limit: int = LimitQuery, cursor: str | None = CursorQuery, ctx: Ctx = Depends(get_ctx)
) -> Page[CaseArtifactOut]:
    case, _ = await access.require_case(ctx.session, ctx.principal, case_id, Scope.CASE_READ)
    stmt = select(CaseArtifact).where(CaseArtifact.case_id == case.id)
    rows, next_cursor = await paginate(ctx.session, stmt, CaseArtifact.id, limit=limit, cursor=cursor, descending=False)
    artifacts_by_id = {
        a.id: a
        for a in (
            await ctx.session.execute(select(Artifact).where(Artifact.id.in_([r.artifact_id for r in rows])))
        ).scalars()
    }
    items = [
        CaseArtifactOut(case_id=case.id, artifact=artifact_out(artifacts_by_id[r.artifact_id]), role=r.role)
        for r in rows
        if r.artifact_id in artifacts_by_id
    ]
    return Page[CaseArtifactOut](items=items, next_cursor=next_cursor)


@router.post("/cases/{case_id}/analyze", response_model=AnalysisOut, status_code=202)
async def analyze_case(case_id: str, ctx: Ctx = Depends(get_ctx)) -> AnalysisOut:
    case, _ = await access.require_case(ctx.session, ctx.principal, case_id, Scope.CASE_WRITE, for_write=True)
    record, created = await analysis.request(ctx.session, case=case, requested_by=ctx.principal.id)
    if created:
        await ctx.audit(
            "case.analyze",
            project_id=case.project_id,
            subject_ref=f"case:{case.id}",
            metadata={"analysis_id": record.id},
        )
    await ctx.commit()
    return await analysis.to_out(ctx.session, case)


@router.get("/cases/{case_id}/analysis", response_model=AnalysisOut)
async def get_analysis(case_id: str, ctx: Ctx = Depends(get_ctx)) -> AnalysisOut:
    case, _ = await access.require_case(ctx.session, ctx.principal, case_id, Scope.CASE_READ)
    return await analysis.to_out(ctx.session, case)


@router.post(
    "/cases/{case_id}/conflicts/{conflict_id}/resolution", response_model=ConflictResolutionOut, status_code=201
)
async def resolve_conflict(
    case_id: str, conflict_id: str, body: ConflictResolutionCreate, response: Response, ctx: Ctx = Depends(get_ctx)
) -> ConflictResolutionOut:
    """A human records which evidence to trust (FT-06). Stored as a REPORTED observation the next analysis
    uses; it never sets a verdict. Service principals and agents are refused (403)."""
    case, _ = await access.require_case(ctx.session, ctx.principal, case_id, Scope.CASE_WRITE, for_write=True)
    if not ctx.principal.is_human:
        raise ForbiddenError("only a human can resolve conflicting evidence")
    out, created = await conflict_service.resolve(
        ctx.session,
        case=case,
        analysis=await analysis.latest(ctx.session, case.id),
        conflict_id=conflict_id,
        body=body,
        author=ctx.principal.id,
        redactor=_redactor(ctx),
    )
    if created:
        await ctx.audit(
            "case.conflict.resolve",
            project_id=case.project_id,
            subject_ref=f"case:{case.id}",
            metadata={"conflict_id": out.conflict_id, "trusted": out.trusted, "observation_id": out.id},
        )
        await ctx.commit()
    else:
        response.status_code = 200
    return out


@router.get("/cases/{case_id}/observations", response_model=Page[ObservationModel])
async def list_observations(
    case_id: str, limit: int = LimitQuery, cursor: str | None = CursorQuery, ctx: Ctx = Depends(get_ctx)
) -> Page[ObservationModel]:
    case, _ = await access.require_case(ctx.session, ctx.principal, case_id, Scope.CASE_READ)
    stmt = select(Observation).where(Observation.case_id == case.id)
    rows, next_cursor = await paginate(ctx.session, stmt, Observation.id, limit=limit, cursor=cursor, descending=False)
    return Page[ObservationModel](items=[analysis.observation_out(o) for o in rows], next_cursor=next_cursor)


@router.get("/cases/{case_id}/hypotheses", response_model=Page[HypothesisModel])
async def list_hypotheses(
    case_id: str, limit: int = LimitQuery, cursor: str | None = CursorQuery, ctx: Ctx = Depends(get_ctx)
) -> Page[HypothesisModel]:
    case, _ = await access.require_case(ctx.session, ctx.principal, case_id, Scope.CASE_READ)
    stmt = select(Hypothesis).where(Hypothesis.case_id == case.id)
    rows, next_cursor = await paginate(ctx.session, stmt, Hypothesis.id, limit=limit, cursor=cursor, descending=False)
    return Page[HypothesisModel](items=[analysis.hypothesis_out(h) for h in rows], next_cursor=next_cursor)


@router.post("/cases/{case_id}/plans", response_model=AnalysisOut, status_code=201)
async def submit_plan(case_id: str, body: PlanSubmit, ctx: Ctx = Depends(get_ctx)) -> AnalysisOut:
    case, _ = await access.require_case(ctx.session, ctx.principal, case_id, Scope.CASE_WRITE, for_write=True)
    record, approval = await analysis.submit_plan(
        ctx.session,
        case=case,
        plan=body.plan,
        submitted_by=ctx.principal.id,
        ttl_seconds=ctx.settings.approval_ttl_seconds,
    )
    await ctx.audit(
        "case.plan.submit",
        project_id=case.project_id,
        subject_ref=f"case:{case.id}",
        metadata={"plan_id": record.plan_key, "spec_hash": record.spec_hash, "approval_id": approval.id},
    )
    await ctx.commit()
    out = await analysis.to_out(ctx.session, case)
    return out.model_copy(update={"plan_approval_id": approval.id})


# ------------------------------------------------------------------------------------------ runs
@router.post("/cases/{case_id}/runs", response_model=RunOut, status_code=202)
async def create_run(case_id: str, body: RunCreate, ctx: Ctx = Depends(get_ctx)) -> RunOut:
    case, project_access = await access.require_case(
        ctx.session, ctx.principal, case_id, Scope.RUN_WRITE, for_write=True
    )
    if case.state in (CaseState.DELETING, CaseState.DELETED, CaseState.CLOSED):
        raise ValidationFailedError(f"case is {case.state.value}; runs cannot be started")
    policy = ProjectPolicy.model_validate(project_access.project.policy)
    profile = body.profile or case.run_profile
    if profile not in policy.allowed_profiles:
        raise PolicyDeniedError(f"profile {profile.value} is not allowed by the project policy")
    if policy.require_hardened and profile.value == "local_trusted":
        raise PolicyDeniedError("project policy requires a hardened isolation profile")
    data_mode = body.data_mode or case.data_mode
    if data_mode == DataMode.APPROVED_REFERENCE_REDUCTION:
        if not body.reference_dataset_artifact_id:
            raise ValidationFailedError("approved_reference_reduction requires reference_dataset_artifact_id")
        reference = await ctx.session.get(Artifact, body.reference_dataset_artifact_id)
        if reference is None or reference.project_id != case.project_id:
            raise NotFoundError("artifact not found")
    plan_record_id = None
    if body.plan_id:
        plan_record_id = (await analysis.get_plan(ctx.session, case, body.plan_id)).id
    budgets = body.budgets or Budgets.model_validate(case.budgets)
    params = {
        "plan_id": plan_record_id,
        "reference_dataset_artifact_id": body.reference_dataset_artifact_id,
        "reason": body.reason,
        "source_id": case.source_id,
    }
    result = await runs.enqueue(
        ctx.session,
        project_id=case.project_id,
        case_id=case.id,
        created_by=ctx.principal.id,
        kind=body.kind,
        idempotency_key=body.idempotency_key,
        params=params,
        profile=profile,
        data_mode=data_mode,
        budgets=budgets,
        source_id=case.source_id,
        plan_id=plan_record_id,
    )
    if result.created:
        await ctx.audit(
            "run.create",
            project_id=case.project_id,
            subject_ref=f"run:{result.run.id}",
            metadata={"kind": body.kind.value, "profile": profile.value, "data_mode": data_mode.value},
        )
    await ctx.commit()
    return await run_out(ctx.session, result.run)


@router.get("/cases/{case_id}/runs", response_model=Page[RunOut])
async def list_case_runs(
    case_id: str, limit: int = LimitQuery, cursor: str | None = CursorQuery, ctx: Ctx = Depends(get_ctx)
) -> Page[RunOut]:
    case, _ = await access.require_case(ctx.session, ctx.principal, case_id, Scope.RUN_READ)
    stmt = select(Run).where(Run.case_id == case.id)
    rows, next_cursor = await paginate(ctx.session, stmt, Run.id, limit=limit, cursor=cursor)
    return Page[RunOut](items=await runs_out(ctx.session, rows), next_cursor=next_cursor)


@router.get("/cases/{case_id}/approvals", response_model=Page[ApprovalOut])
async def list_case_approvals(
    case_id: str,
    status: ApprovalStatus | None = Query(None, description="Effective status (expiry applied)"),
    approval_type: ApprovalType | None = Query(None),
    limit: int = LimitQuery,
    cursor: str | None = CursorQuery,
    ctx: Ctx = Depends(get_ctx),
) -> Page[ApprovalOut]:
    """Approvals of the case and of its runs, newest first; ``status`` filters on the effective status."""
    case, _ = await access.require_case(ctx.session, ctx.principal, case_id, Scope.CASE_READ)
    run_ids = select(Run.id).where(Run.case_id == case.id)
    stmt = select(Approval).where((Approval.case_id == case.id) | (Approval.run_id.in_(run_ids)))
    if status is not None:
        stmt = stmt.where(approvals.effective_status_clause(status))
    if approval_type is not None:
        stmt = stmt.where(Approval.approval_type == approval_type)
    rows, next_cursor = await paginate(ctx.session, stmt, Approval.id, limit=limit, cursor=cursor)
    return Page[ApprovalOut](items=[approval_out(a, ctx.settings.web_url) for a in rows], next_cursor=next_cursor)
