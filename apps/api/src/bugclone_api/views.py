"""ORM row -> public DTO conversion (``bugclone_domain.models.api``) plus local response models.

Local models exist only where the shared contract has no DTO (listed under "Contract gaps" in the README).
"""

from __future__ import annotations

from datetime import datetime
from typing import Any

from pydantic import Field
from sqlalchemy.ext.asyncio import AsyncSession

from bugclone_api.db.models import (
    Approval,
    Artifact,
    AuditEvent,
    AuditExport,
    Case,
    Membership,
    Principal,
    Project,
    Run,
    RunEvent,
    ServiceToken,
    Source,
)
from bugclone_api.rbac import parse_scopes
from bugclone_api.services import approvals as approval_service
from bugclone_api.services import runs as run_service
from bugclone_domain.enums import Role, Scope
from bugclone_domain.models.api import (
    ApprovalOut,
    ArtifactOut,
    ArtifactScan,
    AuditEventOut,
    BudgetUsage,
    CaseOut,
    MemberOut,
    PrincipalOut,
    ProjectOut,
    RunEventOut,
    RunOut,
    RunProgress,
    SourceOut,
    TokenOut,
)
from bugclone_domain.models.approvals import ApprovalScope
from bugclone_domain.models.common import Budgets, LenientModel
from bugclone_domain.models.policy import ProjectPolicy
from bugclone_domain.state import RUN_TERMINAL


class MeOut(PrincipalOut):
    """``GET /me``: PrincipalOut + roles (contract gap: no shared DTO for the role listing)."""

    system_roles: list[str] = Field(default_factory=list)
    project_roles: dict[str, Role] = Field(default_factory=dict)
    token_scopes: list[Scope] = Field(default_factory=list)
    token_project_ids: list[str] | None = None
    is_bootstrap_admin: bool = False
    auth_method: str = "token"


class AuditExportOut(LenientModel):
    """``POST /projects/{id}/audit-exports`` response (contract gap: not in bugclone_domain)."""

    id: str
    project_id: str
    status: str
    artifact_id: str | None = None
    event_count: int = 0
    head_hash: str | None = None
    chain_verified: bool = False
    since: datetime | None = None
    until: datetime | None = None
    created_at: datetime


def etag(version: int) -> str:
    return f'"{version}"'


def principal_out(principal: Principal) -> PrincipalOut:
    return PrincipalOut(
        id=principal.id,
        kind=principal.kind,
        subject=principal.subject,
        display_name=principal.display_name,
        disabled=principal.disabled_at is not None,
    )


def token_out(token: ServiceToken, plaintext: str | None = None) -> TokenOut:
    return TokenOut(
        id=token.id,
        principal_id=token.principal_id,
        name=token.name,
        scopes=sorted(parse_scopes(token.scopes), key=lambda s: s.value),
        expires_at=token.expires_at,
        revoked_at=token.revoked_at,
        token=plaintext,
    )


def project_out(project: Project, my_role: Role | None = None) -> ProjectOut:
    return ProjectOut(
        id=project.id,
        slug=project.slug,
        name=project.name,
        status=project.status,
        policy_version=project.policy_version,
        policy=ProjectPolicy.model_validate(project.policy),
        owner_id=project.owner_id,
        created_at=project.created_at,
        version=project.version,
        my_role=my_role,
    )


def member_out(membership: Membership, display_name: str | None = None) -> MemberOut:
    return MemberOut(
        project_id=membership.project_id,
        principal_id=membership.principal_id,
        role=membership.role,
        additional_scopes=sorted(parse_scopes(membership.additional_scopes), key=lambda s: s.value),
        display_name=display_name,
    )


def source_out(source: Source) -> SourceOut:
    return SourceOut(
        id=source.id,
        project_id=source.project_id,
        kind=source.kind,
        repo_uri_redacted=source.repo_uri_redacted,
        commit_sha=source.commit_sha,
        subdir=source.subdir,
        snapshot_artifact_id=source.snapshot_artifact_id,
        snapshot_sha256=source.snapshot_sha256,
        adapter_id=source.adapter_id,
        license_note=source.license_note,
        created_at=source.created_at,
    )


def artifact_out(artifact: Artifact) -> ArtifactOut:
    scan = dict(artifact.scan or {})
    return ArtifactOut(
        id=artifact.id,
        project_id=artifact.project_id,
        sha256=artifact.sha256,
        media_type=artifact.media_type,
        bytes=artifact.bytes,
        role=artifact.role,
        classification=artifact.classification,
        status=artifact.status,
        uploader_id=artifact.uploader_id,
        original_name=artifact.original_name,
        created_at=artifact.created_at,
        retention_at=artifact.retention_at,
        scan=ArtifactScan.model_validate(scan),
        sanitized_artifact_id=artifact.sanitized_artifact_id,
    )


def case_out(case: Case, artifact_count: int = 0) -> CaseOut:
    return CaseOut.model_validate(
        {
            "id": case.id,
            "project_id": case.project_id,
            "title": case.title,
            "description_sanitized": case.description_sanitized,
            "category": case.category,
            "expected": case.expected,
            "observed": case.observed,
            "source_id": case.source_id,
            "run_profile": case.run_profile,
            "data_mode": case.data_mode,
            "budgets": Budgets.model_validate(case.budgets),
            "external_provider_allowed": case.external_provider_allowed,
            "state": case.state,
            "created_by": case.created_by,
            "created_at": case.created_at,
            "updated_at": case.updated_at,
            "version": case.version,
            "latest_run_id": case.latest_run_id,
            "latest_verdict": case.latest_verdict,
            "artifact_count": artifact_count,
        }
    )


def _budget_usage(usage: dict[str, tuple[float, float | None]]) -> BudgetUsage:
    def used(metric: str) -> float:
        return usage.get(metric, (0.0, None))[0]

    def limit(metric: str, default: int) -> int:
        value = usage.get(metric, (0.0, None))[1]
        return int(value) if value is not None else default

    defaults = BudgetUsage()
    return BudgetUsage(
        wall_seconds_used=used(run_service.USAGE_WALL_SECONDS),
        wall_seconds_limit=limit(run_service.USAGE_WALL_SECONDS, defaults.wall_seconds_limit),
        candidate_runs=int(used(run_service.USAGE_CANDIDATES)),
        candidate_limit=limit(run_service.USAGE_CANDIDATES, defaults.candidate_limit),
        llm_calls=int(used(run_service.USAGE_LLM_CALLS)),
        llm_call_limit=limit(run_service.USAGE_LLM_CALLS, defaults.llm_call_limit),
        tokens=int(used(run_service.USAGE_TOKENS)),
        token_limit=limit(run_service.USAGE_TOKENS, defaults.token_limit),
    )


async def run_out(session: AsyncSession, run: Run) -> RunOut:
    usage = await run_service.usage_snapshot(session, run.id)
    terminal = run.status in RUN_TERMINAL
    return RunOut(
        id=run.id,
        case_id=run.case_id,
        project_id=run.project_id,
        kind=run.kind,
        status=run.status,
        verdict=run.verdict,
        root_cause=run.root_cause,
        fix_verdict=run.fix_verdict,
        export_gate=run.export_gate,
        workflow_id=run.workflow_id,
        run_spec_id=run.run_spec_id,
        parent_run_id=run.parent_run_id,
        capsule_id=run.capsule_id,
        attempt_no=run.attempt_no,
        created_by=run.created_by,
        created_at=run.created_at,
        started_at=run.started_at,
        finished_at=run.finished_at,
        progress=RunProgress(
            stage=run.progress_stage, done=run.progress_done, total=run.progress_total, message=run.progress_message
        ),
        budget=_budget_usage(usage),
        waiting_reason=run.waiting_reason,
        pending_approval_id=run.pending_approval_id,
        version=run.version,
        next_poll_seconds=0 if terminal else 3,
    )


def event_out(event: RunEvent) -> RunEventOut:
    return RunEventOut(
        run_id=event.run_id,
        seq=event.seq,
        event_type=event.event_type,
        stage=event.stage,
        state=event.state,
        payload=dict(event.payload_sanitized or {}),
        occurred_at=event.occurred_at,
    )


def approval_out(approval: Approval, web_url: str | None = None) -> ApprovalOut:
    return ApprovalOut(
        id=approval.id,
        project_id=approval.project_id,
        case_id=approval.case_id,
        run_id=approval.run_id,
        approval_type=approval.approval_type,
        scope=ApprovalScope.model_validate(approval.scope),
        scope_hash=approval.scope_hash,
        status=approval_service.effective_status(approval),
        requested_by=approval.requested_by,
        approved_by=approval.approved_by,
        single_use=approval.single_use,
        created_at=approval.created_at,
        expires_at=approval.expires_at,
        decided_at=approval.decided_at,
        consumed_at=approval.consumed_at,
        reason=approval.reason,
        review_url=f"{web_url.rstrip('/')}/approvals/{approval.id}" if web_url else None,
    )


def audit_out(event: AuditEvent) -> AuditEventOut:
    outcome: Any = event.outcome if event.outcome in ("allowed", "denied", "error") else "error"
    return AuditEventOut(
        id=event.id,
        project_id=event.project_id,
        principal_id=event.principal_id,
        operation=event.operation,
        subject_ref=event.subject_ref,
        outcome=outcome,
        request_id=event.request_id,
        occurred_at=event.occurred_at,
        metadata=dict(event.metadata_sanitized or {}),
    )


def audit_export_out(export: AuditExport) -> AuditExportOut:
    return AuditExportOut(
        id=export.id,
        project_id=export.project_id,
        status=export.status,
        artifact_id=export.artifact_id,
        event_count=export.event_count,
        head_hash=export.head_hash,
        chain_verified=export.chain_verified,
        since=export.since,
        until=export.until,
        created_at=export.created_at,
    )
