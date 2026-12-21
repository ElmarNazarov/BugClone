# SPDX-License-Identifier: Apache-2.0
"""Autonomous discovery: campaigns, coverage, findings, review, reproduction handoff, schedules (§21, guide §7).

Scopes ``discovery:read`` / ``discovery:write``; objects of projects the caller cannot see answer 404
(non-disclosure). Campaign starts are approval-gated for non-human principals and risky strategies;
decided approvals are applied lazily on read. The worker is driven through outbox events.
"""

from __future__ import annotations

from typing import Literal

from fastapi import APIRouter, Depends, Query, Response
from fastapi.responses import JSONResponse
from sqlalchemy import select

from bugclone_api.auth import Ctx, get_ctx
from bugclone_api.db.models import CampaignSchedule, DiscoveryCampaign, DiscoveryFinding
from bugclone_api.pagination import paginate
from bugclone_api.routers._common import CursorQuery, LimitQuery
from bugclone_api.services import access
from bugclone_api.services import discovery as svc
from bugclone_api.views import etag
from bugclone_domain.enums import CampaignStatus, FindingStatus, Scope
from bugclone_domain.errors import ForbiddenError
from bugclone_domain.models.api import (
    CampaignCreate,
    CampaignOut,
    CoverageOut,
    FindingOut,
    FindingReproduce,
    FindingReproduceOut,
    FindingReview,
    Page,
    ScheduleCreate,
    ScheduleOut,
)

router = APIRouter(tags=["discovery"])


async def _campaign(ctx: Ctx, campaign_id: str, scope: Scope, *, for_write: bool = False) -> DiscoveryCampaign:
    campaign = await ctx.session.get(DiscoveryCampaign, campaign_id, populate_existing=True)
    if campaign is None:
        raise access.not_found("campaign")
    await access.require_project(
        ctx.session, ctx.principal, campaign.project_id, scope, what="campaign", for_write=for_write
    )
    return campaign


async def _finding(ctx: Ctx, finding_id: str, scope: Scope, *, for_write: bool = False) -> DiscoveryFinding:
    finding = await ctx.session.get(DiscoveryFinding, finding_id, populate_existing=True)
    if finding is None:
        raise access.not_found("finding")
    await access.require_project(
        ctx.session, ctx.principal, finding.project_id, scope, what="finding", for_write=for_write
    )
    return finding


async def _reconciled_out(ctx: Ctx, campaign: DiscoveryCampaign) -> CampaignOut:
    if await svc.reconcile_campaign(ctx.session, campaign):
        await ctx.audit(
            "discovery.campaign.approval_applied",
            project_id=campaign.project_id,
            subject_ref=f"campaign:{campaign.id}",
            metadata={"status": campaign.status.value},
        )
        await ctx.commit()
    return await svc.campaign_out(ctx.session, campaign)


# ------------------------------------------------------------------------------------------ campaigns
@router.post("/projects/{project_id}/discovery/campaigns", response_model=CampaignOut, status_code=201)
async def create_campaign(project_id: str, body: CampaignCreate, ctx: Ctx = Depends(get_ctx)) -> JSONResponse:
    project_access = await access.require_project(
        ctx.session, ctx.principal, project_id, Scope.DISCOVERY_WRITE, for_write=True
    )
    campaign, created, approval = await svc.create_campaign(
        ctx.session,
        project=project_access.project,
        principal=ctx.principal,
        request=body,
        approval_ttl_seconds=ctx.settings.approval_ttl_seconds,
    )
    if created:
        await ctx.audit(
            "discovery.campaign.create",
            project_id=project_id,
            subject_ref=f"campaign:{campaign.id}",
            metadata={
                "status": campaign.status.value,
                "strategies": [s.value for s in body.spec.strategies],
                "approval_id": approval.id if approval is not None else None,
            },
        )
        await ctx.commit()
    out = await svc.campaign_out(ctx.session, campaign)
    return JSONResponse(
        status_code=201 if created else 200,
        content=out.model_dump(mode="json"),
        headers={"Location": f"/api/v1/discovery/campaigns/{campaign.id}"},
    )


@router.get("/projects/{project_id}/discovery/campaigns", response_model=Page[CampaignOut])
async def list_campaigns(
    project_id: str,
    status: CampaignStatus | None = Query(None),
    limit: int = LimitQuery,
    cursor: str | None = CursorQuery,
    ctx: Ctx = Depends(get_ctx),
) -> Page[CampaignOut]:
    await access.require_project(ctx.session, ctx.principal, project_id, Scope.DISCOVERY_READ)
    stmt = select(DiscoveryCampaign).where(DiscoveryCampaign.project_id == project_id)
    if status is not None:
        stmt = stmt.where(DiscoveryCampaign.status == status)
    rows, next_cursor = await paginate(ctx.session, stmt, DiscoveryCampaign.id, limit=limit, cursor=cursor)
    items = [await _reconciled_out(ctx, c) for c in rows]
    return Page[CampaignOut](items=items, next_cursor=next_cursor)


@router.get("/discovery/campaigns/{campaign_id}", response_model=CampaignOut)
async def get_campaign(campaign_id: str, response: Response, ctx: Ctx = Depends(get_ctx)) -> CampaignOut:
    campaign = await _campaign(ctx, campaign_id, Scope.DISCOVERY_READ)
    out = await _reconciled_out(ctx, campaign)
    response.headers["ETag"] = etag(campaign.version)
    return out


async def _control(ctx: Ctx, campaign_id: str, action: Literal["pause", "resume", "cancel"]) -> CampaignOut:
    campaign = await _campaign(ctx, campaign_id, Scope.DISCOVERY_WRITE, for_write=action != "cancel")
    before = campaign.status
    campaign = await svc.control_campaign(ctx.session, campaign, action)
    await ctx.audit(
        f"discovery.campaign.{action}",
        project_id=campaign.project_id,
        subject_ref=f"campaign:{campaign.id}",
        metadata={"from": before.value, "to": campaign.status.value},
    )
    await ctx.commit()
    return await svc.campaign_out(ctx.session, campaign)


@router.post("/discovery/campaigns/{campaign_id}/pause", response_model=CampaignOut, status_code=202)
async def pause_campaign(campaign_id: str, ctx: Ctx = Depends(get_ctx)) -> CampaignOut:
    return await _control(ctx, campaign_id, "pause")


@router.post("/discovery/campaigns/{campaign_id}/resume", response_model=CampaignOut, status_code=202)
async def resume_campaign(campaign_id: str, ctx: Ctx = Depends(get_ctx)) -> CampaignOut:
    return await _control(ctx, campaign_id, "resume")


@router.post("/discovery/campaigns/{campaign_id}/cancel", response_model=CampaignOut, status_code=202)
async def cancel_campaign(campaign_id: str, ctx: Ctx = Depends(get_ctx)) -> CampaignOut:
    return await _control(ctx, campaign_id, "cancel")


@router.get("/discovery/campaigns/{campaign_id}/coverage", response_model=CoverageOut)
async def campaign_coverage(campaign_id: str, ctx: Ctx = Depends(get_ctx)) -> CoverageOut:
    campaign = await _campaign(ctx, campaign_id, Scope.DISCOVERY_READ)
    return await svc.coverage_report(ctx.session, campaign)


@router.get("/discovery/campaigns/{campaign_id}/findings", response_model=Page[FindingOut])
async def campaign_findings(
    campaign_id: str,
    status: FindingStatus | None = Query(None),
    severity: Literal["low", "medium", "high", "critical"] | None = Query(None),
    limit: int = LimitQuery,
    cursor: str | None = CursorQuery,
    ctx: Ctx = Depends(get_ctx),
) -> Page[FindingOut]:
    campaign = await _campaign(ctx, campaign_id, Scope.DISCOVERY_READ)
    stmt = select(DiscoveryFinding).where(DiscoveryFinding.campaign_id == campaign.id)
    if status is not None:
        stmt = stmt.where(DiscoveryFinding.status == status)
    if severity is not None:
        stmt = stmt.where(DiscoveryFinding.severity == severity)
    rows, next_cursor = await paginate(ctx.session, stmt, DiscoveryFinding.id, limit=limit, cursor=cursor)
    changed = False
    for row in rows:
        changed = await svc.sync_finding(ctx.session, row) or changed
    if changed:
        await ctx.commit()
    return Page[FindingOut](items=[svc.finding_out(r) for r in rows], next_cursor=next_cursor)


# ------------------------------------------------------------------------------------------ findings
@router.get("/discovery/findings/{finding_id}", response_model=FindingOut)
async def get_finding(finding_id: str, response: Response, ctx: Ctx = Depends(get_ctx)) -> FindingOut:
    finding = await _finding(ctx, finding_id, Scope.DISCOVERY_READ)
    if await svc.sync_finding(ctx.session, finding):
        await ctx.commit()
    response.headers["ETag"] = etag(finding.version)
    return svc.finding_out(finding)


@router.post("/discovery/findings/{finding_id}/review", response_model=FindingOut)
async def review_finding(finding_id: str, body: FindingReview, ctx: Ctx = Depends(get_ctx)) -> FindingOut:
    finding = await _finding(ctx, finding_id, Scope.DISCOVERY_WRITE, for_write=True)
    if not ctx.principal.is_human:
        raise ForbiddenError("finding review is a human triage decision")
    before = finding.status
    changed = await svc.review_finding(ctx.session, finding, body, reviewer=ctx.principal.id)
    await ctx.audit(
        "discovery.finding.review",
        project_id=finding.project_id,
        subject_ref=f"finding:{finding.id}",
        metadata={
            "decision": body.decision,
            "from": before.value,
            "to": finding.status.value,
            "split_into": [f.id for f in changed[1:]],
        },
    )
    await ctx.commit()
    return svc.finding_out(finding)


@router.post("/discovery/findings/{finding_id}/reproduce", response_model=FindingReproduceOut, status_code=202)
async def reproduce_finding(
    finding_id: str, body: FindingReproduce, ctx: Ctx = Depends(get_ctx)
) -> FindingReproduceOut:
    finding = await _finding(ctx, finding_id, Scope.DISCOVERY_WRITE, for_write=True)
    project_access = await access.require_project(
        ctx.session, ctx.principal, finding.project_id, Scope.CASE_WRITE, what="finding", for_write=True
    )
    handoff = await svc.reproduce_finding(
        ctx.session,
        finding,
        project=project_access.project,
        requested_by=ctx.principal.id,
        idempotency_key=body.idempotency_key,
        approval_ttl_seconds=ctx.settings.approval_ttl_seconds,
        redactor=ctx.state.ports.redact_text,
    )
    if handoff.created:
        await ctx.audit(
            "discovery.finding.reproduce",
            project_id=finding.project_id,
            subject_ref=f"finding:{finding.id}",
            metadata={
                "case_id": handoff.case_id,
                "plan_id": handoff.plan_id,
                "approval_id": handoff.approval.id if handoff.approval is not None else None,
            },
        )
        await ctx.commit()
    return svc.reproduce_out(handoff)


# ------------------------------------------------------------------------------------------ schedules
@router.get("/projects/{project_id}/discovery/schedules", response_model=Page[ScheduleOut])
async def list_schedules(
    project_id: str, limit: int = LimitQuery, cursor: str | None = CursorQuery, ctx: Ctx = Depends(get_ctx)
) -> Page[ScheduleOut]:
    await access.require_project(ctx.session, ctx.principal, project_id, Scope.DISCOVERY_READ)
    stmt = select(CampaignSchedule).where(CampaignSchedule.project_id == project_id)
    rows, next_cursor = await paginate(ctx.session, stmt, CampaignSchedule.id, limit=limit, cursor=cursor)
    changed = False
    for row in rows:
        changed = await svc.reconcile_schedule(ctx.session, row) or changed
    if changed:
        await ctx.commit()
    return Page[ScheduleOut](items=[svc.schedule_out(r) for r in rows], next_cursor=next_cursor)


@router.post("/projects/{project_id}/discovery/schedules", response_model=ScheduleOut, status_code=201)
async def create_schedule(project_id: str, body: ScheduleCreate, ctx: Ctx = Depends(get_ctx)) -> ScheduleOut:
    project_access = await access.require_project(
        ctx.session, ctx.principal, project_id, Scope.DISCOVERY_WRITE, for_write=True
    )
    row, approval = await svc.create_schedule(
        ctx.session,
        project=project_access.project,
        request=body,
        owner_id=ctx.principal.id,
        approval_ttl_seconds=ctx.settings.approval_ttl_seconds,
    )
    await ctx.audit(
        "discovery.schedule.create",
        project_id=project_id,
        subject_ref=f"schedule:{row.id}",
        metadata={"cron": row.cron, "approval_id": approval.id, "enabled": row.enabled},
    )
    await ctx.commit()
    return svc.schedule_out(row)
