# SPDX-License-Identifier: Apache-2.0
"""Capability report and installed adapters (FR-45, FP-01). Honest BLOCKED/unsupported entries."""

from __future__ import annotations

import asyncio

from fastapi import APIRouter, Depends
from sqlalchemy import select

from bugclone_api.auth import Ctx, get_ctx
from bugclone_api.db.models import AdapterInstallation, CapabilityProfile
from bugclone_api.snapshots import git_available
from bugclone_domain.enums import SupportLevel
from bugclone_domain.models.api import AdapterOut, CapabilitiesOut
from bugclone_domain.models.platform import AdapterManifest, CapabilityReport
from bugclone_domain.version import TOOL_VERSION

router = APIRouter(tags=["capabilities"])


async def _media_tool_reports(ctx: Ctx) -> list[CapabilityReport]:
    """Optional media tools on the API host (ffprobe enriches video validation); probed once, cached."""
    reporter = ctx.state.ports.media_tools
    if reporter is None:
        return []
    try:
        reports = await asyncio.to_thread(reporter)
    except Exception as exc:  # probing must never break the capability endpoint
        return [
            CapabilityReport(
                component="media-tools",
                level=SupportLevel.BLOCKED,
                detail=f"media tool probe failed: {type(exc).__name__}",
                remediation="check the bugclone-media installation on the API host",
            )
        ]
    return [r.model_copy(update={"component": f"media-tools:{r.component}"}) for r in reports]


async def _api_reports(ctx: Ctx) -> list[CapabilityReport]:
    settings = ctx.settings
    reports = list(ctx.state.ports.capability_reports())
    reports.extend(await _media_tool_reports(ctx))
    reports.append(
        CapabilityReport(
            component="metadata-db",
            level=SupportLevel.SUPPORTED if ctx.state.migrations_ok else SupportLevel.BLOCKED,
            detail=f"{ctx.state.db.dialect} schema {'up to date' if ctx.state.migrations_ok else 'not migrated'}",
            remediation=None if ctx.state.migrations_ok else "run 'bugclone-api bootstrap' or enable auto-migrate",
        )
    )
    reports.append(
        CapabilityReport(
            component="git-snapshots",
            level=SupportLevel.SUPPORTED if git_available() else SupportLevel.BLOCKED,
            detail="local git_revision sources are snapshotted from git objects without running repository code"
            if git_available()
            else "git executable not found on the API host",
            remediation=None if git_available() else "install git to register local repositories",
        )
    )
    reports.append(
        CapabilityReport(
            component="oidc",
            level=SupportLevel.SUPPORTED if settings.oidc_enabled else SupportLevel.UNSUPPORTED,
            detail="OIDC JWT authentication configured" if settings.oidc_enabled else "OIDC not configured",
            remediation=None
            if settings.oidc_enabled
            else "set BUGCLONE_OIDC_ISSUER, BUGCLONE_OIDC_AUDIENCE and BUGCLONE_OIDC_JWKS_URL for team mode",
        )
    )
    reports.append(
        CapabilityReport(
            component="workflow-backend",
            level=SupportLevel.SUPPORTED,
            detail=f"runs are dispatched through the transactional outbox ({settings.workflow_backend} backend)",
        )
    )
    return reports


@router.get("/capabilities", response_model=CapabilitiesOut)
async def capabilities(ctx: Ctx = Depends(get_ctx)) -> CapabilitiesOut:
    """API-side checks plus the latest component reports written by workers (``capability_profiles``)."""
    components = await _api_reports(ctx)
    seen = {c.component for c in components}
    rows = (await ctx.session.execute(select(CapabilityProfile).order_by(CapabilityProfile.component))).scalars()
    for row in rows:
        if row.component in seen:
            continue
        components.append(
            CapabilityReport(
                component=row.component,
                level=row.level,
                detail=row.detail,
                remediation=row.remediation,
                version=row.component_version,
            )
        )
    return CapabilitiesOut(tool_version=TOOL_VERSION, components=components)


@router.get("/adapters", response_model=list[AdapterOut])
async def adapters(ctx: Ctx = Depends(get_ctx)) -> list[AdapterOut]:
    rows = (
        await ctx.session.execute(
            select(AdapterInstallation).order_by(AdapterInstallation.kind, AdapterInstallation.name)
        )
    ).scalars()
    out: list[AdapterOut] = []
    for row in rows:
        try:
            manifest = AdapterManifest.model_validate(row.manifest)
        except ValueError:
            continue
        level = SupportLevel.SUPPORTED if row.status == "INSTALLED" else SupportLevel.BLOCKED
        out.append(
            AdapterOut(
                manifest=manifest,
                installed=row.status == "INSTALLED",
                level=level,
                detail=f"status {row.status}; trusted={row.trusted}",
            )
        )
    return out
