"""Adapter manifest validation and plugin trust (FP-24, TH-07).

``POST /adapters/validate`` checks a manifest against this BugClone version (protocol + compatibility range),
the host features of the API host, and - when an adapter of that name is installed - the local plugin trust
policy, evaluated on distribution metadata only: plugin code is never imported by the API. An allow-listed
but unpinned third-party distribution needs an ``INSTALL_ADAPTER`` approval; an APPROVED decision records an
``adapter_installations`` row that workers pass to ``AdapterRegistry(install_approvals=...)``.
"""

from __future__ import annotations

import asyncio
from collections.abc import Callable, Iterable
from importlib.metadata import EntryPoint, entry_points
from pathlib import Path
from typing import Any

from pydantic import Field
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from bugclone_adapter_sdk import (
    ENTRY_POINT_GROUP,
    AdapterLifecycleError,
    TrustDecision,
    TrustPolicy,
    check_compatibility,
    check_host_requirements,
    detect_host_features,
    evaluate_distribution,
)
from bugclone_adapter_sdk.trust import canonical_distribution_name
from bugclone_api.db.models import AdapterInstallation, Approval
from bugclone_api.services import approvals
from bugclone_domain.canonical import content_hash
from bugclone_domain.enums import ApprovalStatus, ApprovalType, SupportLevel
from bugclone_domain.errors import BackendUnavailableError
from bugclone_domain.ids import new_id
from bugclone_domain.models.api import AdapterOut
from bugclone_domain.models.approvals import ApprovalScope
from bugclone_domain.models.platform import AdapterManifest, CapabilityReport

INSTALL_ACTION = "install_adapter"
TRUST_POLICY_FILES = ("trust-policy.yaml", "trust-policy.yml", "trust-policy.json")

EntryPointSource = Callable[[], Iterable[EntryPoint]]


class AdapterValidationOut(AdapterOut):
    """``AdapterOut`` plus the evidence behind ``level`` (extra fields; contract gap noted in the README)."""

    distribution: str | None = None
    distribution_version: str | None = None
    trust_verdict: str | None = None
    trust_reason: str | None = None
    approval_id: str | None = None
    problems: list[str] = Field(default_factory=list)
    reports: list[CapabilityReport] = Field(default_factory=list)


def load_trust_policy(path: Path | None, home: Path) -> TrustPolicy:
    """Explicit file, else ``<home>/adapters/trust-policy.{yaml,json}``, else built-ins only."""
    candidates = [path] if path is not None else [home / "adapters" / name for name in TRUST_POLICY_FILES]
    for candidate in candidates:
        if candidate is not None and candidate.is_file():
            try:
                return TrustPolicy.load(candidate)
            except AdapterLifecycleError as exc:
                raise BackendUnavailableError(
                    "the adapter trust policy file is invalid",
                    details={
                        "file": candidate.name,
                        "problem": exc.message[:300],
                        "remediation": "fix the policy file",
                    },
                ) from None
    if path is not None:
        raise BackendUnavailableError(
            "the configured adapter trust policy file does not exist",
            details={"remediation": "create it or unset BUGCLONE_ADAPTER_TRUST_POLICY"},
        )
    return TrustPolicy()


def _find_entry_point(name: str, source: EntryPointSource | None) -> EntryPoint | None:
    eps = source() if source is not None else entry_points(group=ENTRY_POINT_GROUP)
    return next((ep for ep in eps if ep.name == name), None)


async def approved_distributions(session: AsyncSession, project_id: str | None) -> set[str]:
    rows = (
        await session.execute(select(AdapterInstallation).where(AdapterInstallation.status == "APPROVED"))
    ).scalars()
    approved: set[str] = set()
    for row in rows:
        info = row.manifest or {}
        projects = info.get("approved_projects") or []
        if project_id is None or project_id in projects:
            distribution = info.get("distribution")
            if isinstance(distribution, str):
                approved.add(canonical_distribution_name(distribution))
    return approved


def install_scope(project_id: str, manifest: AdapterManifest, decision: TrustDecision) -> ApprovalScope:
    target = f"adapter:{decision.distribution}=={decision.version or 'unknown'}"
    return ApprovalScope(
        approval_type=ApprovalType.INSTALL_ADAPTER,
        project_id=project_id,
        spec_hash=content_hash(
            {
                "distribution": decision.distribution,
                "version": decision.version,
                "digest": decision.digest,
                "adapter": manifest.name,
                "kind": manifest.kind,
            }
        ),
        action=INSTALL_ACTION,
        destinations=[target],
        expected_effect=(
            f"Allow BugClone workers to load the unpinned third-party adapter {manifest.name} from {target} "
            "for this project (plugin code runs with worker privileges)"
        ),
    )


async def validate(
    session: AsyncSession,
    *,
    manifest: AdapterManifest,
    policy: TrustPolicy,
    project_id: str | None,
    requested_by: str,
    ttl_seconds: int,
    entry_point_source: EntryPointSource | None = None,
    host_features: frozenset[str] | None = None,
) -> AdapterValidationOut:
    problems = [f"{p.code}: {p.message}" for p in check_compatibility(manifest)]
    host = host_features if host_features is not None else await asyncio.to_thread(detect_host_features)
    host_problems = check_host_requirements(manifest, host)
    problems.extend(f"{p.code}: {p.message}" for p in host_problems)
    reports = [
        CapabilityReport(
            component=f"adapter:{manifest.name}",
            level=SupportLevel.BLOCKED if problems else SupportLevel.SUPPORTED,
            detail="; ".join(problems)[:1000] if problems else f"{manifest.kind} adapter {manifest.version}",
            remediation=host_problems[0].remediation if host_problems else None,
            version=manifest.version,
        )
    ]
    ep = await asyncio.to_thread(_find_entry_point, manifest.name, entry_point_source)
    if ep is None:
        level = SupportLevel.BLOCKED if problems else SupportLevel.SUPPORTED
        detail = (
            "manifest is valid; no adapter with this name is installed on the API host"
            if not problems
            else ("manifest is not usable on this host: " + "; ".join(problems))
        )
        return AdapterValidationOut(
            manifest=manifest.model_copy(update={"trusted": False}),
            installed=False,
            level=level,
            detail=detail[:1000],
            problems=problems,
            reports=reports,
        )
    approved = await approved_distributions(session, project_id)
    if ep.dist is None:
        decision = TrustDecision(
            distribution=None,
            verdict="rejected",
            allowed=False,
            trusted=False,
            reason="entry point without an owning distribution",
        )
    else:
        decision = await asyncio.to_thread(evaluate_distribution, ep.dist, policy, install_approvals=approved)
    if manifest.digest and decision.digest and manifest.digest.removeprefix("sha256:") != decision.digest:
        problems.append("digest_mismatch: declared digest does not match the installed distribution")
    approval_id: str | None = None
    if decision.verdict == "approval_required":
        if project_id is None:
            problems.append("approval_required: pass ?project_id= to request an INSTALL_ADAPTER approval")
        else:
            approval = await approvals.request(
                session,
                scope=install_scope(project_id, manifest, decision),
                requested_by=requested_by,
                ttl_seconds=ttl_seconds,
                reason=f"install adapter {manifest.name}",
            )
            approval_id = approval.id
            problems.append(f"approval_required: INSTALL_ADAPTER approval {approval.id} is pending")
    elif not decision.allowed:
        problems.append(f"permission_denied: {decision.reason}")
    if problems:
        level = SupportLevel.BLOCKED
    elif decision.trusted:
        level = SupportLevel.SUPPORTED
    else:
        level = SupportLevel.EXPERIMENTAL  # approved but unpinned: allowed, never "trusted"
    detail = "; ".join(problems) if problems else f"installed; {decision.reason}"
    return AdapterValidationOut(
        manifest=manifest.model_copy(update={"trusted": decision.trusted}),
        installed=True,
        level=level,
        detail=detail[:1000],
        distribution=decision.distribution,
        distribution_version=decision.version,
        trust_verdict=decision.verdict,
        trust_reason=decision.reason,
        approval_id=approval_id,
        problems=problems,
        reports=reports,
    )


async def on_approval_decided(session: AsyncSession, approval: Approval, *, actor_id: str) -> None:
    """Approval effect: an APPROVED INSTALL_ADAPTER records the per-project installation approval."""
    if approval.approval_type != ApprovalType.INSTALL_ADAPTER or approval.status != ApprovalStatus.APPROVED:
        return
    scope = approval.scope or {}
    destinations = scope.get("destinations") or []
    if not destinations or not str(destinations[0]).startswith("adapter:"):
        return
    distribution, _, version = str(destinations[0]).removeprefix("adapter:").partition("==")
    await approvals.validate_and_consume(
        session,
        approval_id=approval.id,
        expected_scope_hash=approval.scope_hash,
        approval_type=ApprovalType.INSTALL_ADAPTER,
    )
    kind = "plugin"
    name = canonical_distribution_name(distribution)[:64]
    row = (
        await session.execute(
            select(AdapterInstallation).where(
                AdapterInstallation.kind == kind,
                AdapterInstallation.name == name,
                AdapterInstallation.version == version[:64],
            )
        )
    ).scalar_one_or_none()
    if row is None:
        row = AdapterInstallation(
            id=new_id(),
            kind=kind,
            name=name,
            version=version[:64],
            manifest={"distribution": distribution, "approved_projects": [approval.project_id]},
            digest=None,
            trusted=False,
            status="APPROVED",
            installed_by=actor_id,
            approval_id=approval.id,
        )
        session.add(row)
    else:
        info: dict[str, Any] = dict(row.manifest or {})
        projects = sorted({*info.get("approved_projects", []), approval.project_id})
        row.manifest = {**info, "distribution": distribution, "approved_projects": projects}
        row.status = "APPROVED"
        row.approval_id = approval.id
    await session.flush()
