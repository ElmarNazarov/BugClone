# SPDX-License-Identifier: Apache-2.0
"""Autonomous discovery persistence and lifecycle (§21, BD-01..BD-24).

API side: campaigns (create with approval gating, lazy approval reconciliation, pause/resume/cancel
through the ``bugclone_domain.state`` campaign transitions), coverage, findings (dedup rows, review,
reproduction handoff), invariant registry and schedules. Worker side: episode/action/state/transition/
finding/coverage persistence used by ``bugclone_discovery.worker``. Services never commit.

The discovery engine package is imported lazily: the API stays importable without it, and endpoints
that need it (reproduction handoff, cron validation) answer BACKEND_UNAVAILABLE with remediation.
"""

from __future__ import annotations

import importlib
import re
from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from datetime import datetime, timedelta
from types import ModuleType
from typing import Any

from sqlalchemy import func, select
from sqlalchemy.exc import IntegrityError as SAIntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from bugclone_api.db.models import (
    Approval,
    CampaignApproval,
    CampaignSchedule,
    Capsule,
    CoverageSnapshot,
    DiscoveryAction,
    DiscoveryCampaign,
    DiscoveryEpisode,
    DiscoveryFinding,
    DiscoveryState,
    DiscoveryTransition,
    FindingOccurrence,
    InvariantSpecRecord,
    Project,
    Run,
    RunSpec,
    Source,
)
from bugclone_api.errors import IdempotencyConflictError
from bugclone_api.ports import TextRedactor
from bugclone_api.principal import AuthPrincipal
from bugclone_api.services import analysis, approvals, cases, outbox
from bugclone_api.services._common import sanitize_text, utcnow
from bugclone_domain.canonical import content_hash
from bugclone_domain.enums import (
    ApprovalStatus,
    ApprovalType,
    CampaignStatus,
    CaseCategory,
    DiscoveryCapability,
    DiscoveryStrategy,
    FindingStatus,
    InvariantProvenance,
    InvariantReviewStatus,
    PrincipalKind,
    RunKind,
    RunStatus,
    Verdict,
)
from bugclone_domain.errors import (
    BackendUnavailableError,
    ConflictError,
    NotFoundError,
    ValidationFailedError,
)
from bugclone_domain.ids import new_id
from bugclone_domain.models.api import (
    CampaignCreate,
    CampaignOut,
    CaseCreate,
    CoverageOut,
    FindingOut,
    FindingReproduceOut,
    FindingReview,
    InvariantCreate,
    InvariantOut,
    ScheduleCreate,
    ScheduleOut,
)
from bugclone_domain.models.approvals import ApprovalScope
from bugclone_domain.models.case import PredicateText
from bugclone_domain.models.discovery import CoverageMetric, CoverageReport, DiscoverySpec, InvariantSpec
from bugclone_domain.models.oracle import VerificationSummary
from bugclone_domain.state import CAMPAIGN_TERMINAL, check_campaign_transition

START_EVENT = "discovery.campaign.start"
CONTROL_EVENT = "discovery.campaign.control"
REPRODUCE_EVENT = "discovery.finding.reproduce"

REPORTED_STATUSES = frozenset(
    {
        FindingStatus.CANDIDATE,
        FindingStatus.NEEDS_ORACLE_REVIEW,
        FindingStatus.VERIFIED_DEFECT,
        FindingStatus.FLAKY,
        FindingStatus.OBSERVATION,
        FindingStatus.INCONCLUSIVE,
    }
)
REPRODUCIBLE_STATUSES = frozenset(
    {FindingStatus.CANDIDATE, FindingStatus.NEEDS_ORACLE_REVIEW, FindingStatus.FLAKY, FindingStatus.INCONCLUSIVE}
)
RUNNING_STATUSES = frozenset(
    {CampaignStatus.PROVISIONING, CampaignStatus.EXPLORING, CampaignStatus.TRIAGING, CampaignStatus.VERIFYING}
)
IDLE_STATUSES = frozenset(
    {
        CampaignStatus.DRAFT,
        CampaignStatus.VALIDATING,
        CampaignStatus.WAITING_APPROVAL,
        CampaignStatus.WAITING_INPUT,
        CampaignStatus.QUEUED,
        CampaignStatus.PAUSED,
    }
)
APPROVAL_STRATEGIES = frozenset({DiscoveryStrategy.AI_GUIDED})
APPROVAL_CAPABILITIES = frozenset({DiscoveryCapability.FAULT_SCENARIOS, DiscoveryCapability.DEVICE_ACTIONS})
MAX_OCCURRENCE_ROWS = 50
SUMMARY_METRIC = "summary"


def discovery_engine(module: str = "") -> ModuleType:
    """Lazy import of the discovery engine package (``bugclone_discovery``)."""
    name = "bugclone_discovery" + (f".{module}" if module else "")
    try:
        return importlib.import_module(name)
    except ImportError as exc:
        raise BackendUnavailableError(
            "the discovery engine package is not installed",
            details={"remediation": "install bugclone-discovery (uv sync --all-packages)"},
        ) from exc


# ============================================================================== campaigns (API)
def campaign_request_hash(spec: DiscoverySpec) -> str:
    return spec.spec_hash()


def needs_start_approval(principal: AuthPrincipal, spec: DiscoverySpec) -> list[str]:
    """Reasons a campaign start needs an explicit START_DISCOVERY approval (empty: none)."""
    reasons: list[str] = []
    if not principal.is_human:
        reasons.append("requested by a non-human principal")
    reasons += [f"strategy {s.value} requires approval" for s in spec.strategies if s in APPROVAL_STRATEGIES]
    reasons += [
        f"capability {c.value} requires approval" for c in spec.allowed_capabilities if c in APPROVAL_CAPABILITIES
    ]
    return reasons


async def _project_source(session: AsyncSession, project_id: str, source_id: str) -> Source:
    source = await session.get(Source, source_id)
    if source is None or source.project_id != project_id:
        raise NotFoundError("source not found")
    if source.snapshot_artifact_id is None:
        raise ValidationFailedError(
            "the campaign source has no stored snapshot",
            details={"remediation": "register the source with a git or workspace snapshot before discovery"},
        )
    return source


def start_scope(campaign: DiscoveryCampaign, *, action: str = "start_campaign") -> ApprovalScope:
    return ApprovalScope(
        approval_type=ApprovalType.START_DISCOVERY,
        project_id=campaign.project_id,
        spec_hash=campaign.spec_hash,
        action=action,
        materials=[campaign.id, campaign.spec_ref or ""],
        destinations=["local-sandbox"],
        expected_effect="explore a sandboxed copy of the application with synthetic data within the approved budget",
    )


async def _queue(session: AsyncSession, campaign: DiscoveryCampaign) -> None:
    campaign.status = check_campaign_transition(campaign.status, CampaignStatus.QUEUED)
    campaign.pending_approval_id = None
    await outbox.add(
        session,
        event_type=START_EVENT,
        aggregate_type="discovery_campaign",
        aggregate_id=campaign.id,
        dedup_key=f"{START_EVENT}:{campaign.id}:{campaign.version}",
        project_id=campaign.project_id,
        payload={"campaign_id": campaign.id},
    )


async def create_campaign(
    session: AsyncSession,
    *,
    project: Project,
    principal: AuthPrincipal,
    request: CampaignCreate,
    approval_ttl_seconds: int,
    preapproved_by_schedule: str | None = None,
) -> tuple[DiscoveryCampaign, bool, Approval | None]:
    """Create a campaign: DRAFT -> VALIDATING -> WAITING_APPROVAL | QUEUED (BD-24, §21.8)."""
    spec = request.spec
    if spec.project_id != project.id:
        raise ValidationFailedError("spec.project_id must match the project of the request")
    req_hash = campaign_request_hash(spec)
    existing = (
        await session.execute(
            select(DiscoveryCampaign).where(
                DiscoveryCampaign.project_id == project.id,
                DiscoveryCampaign.idempotency_key == request.idempotency_key,
            )
        )
    ).scalar_one_or_none()
    if existing is not None:
        if existing.request_hash != req_hash:
            raise IdempotencyConflictError(
                "idempotency key was already used for a different campaign", details={"campaign_id": existing.id}
            )
        approval = await session.get(Approval, existing.pending_approval_id) if existing.pending_approval_id else None
        return existing, False, approval
    source = await _project_source(session, project.id, spec.source_ref)
    revision = source.commit_sha or source.snapshot_sha256 or source.id
    campaign = DiscoveryCampaign(
        id=new_id(),
        project_id=project.id,
        immutable_revision=revision[:200],
        spec=spec.model_dump(mode="json"),
        spec_hash=req_hash,
        spec_ref=f"source:{source.id}",
        profile=spec.profile[:100],
        scope_ref=None,
        policy_id=(spec.policy_ref or f"project-policy-v{(project.policy or {}).get('policy_version', 1)}")[:100],
        status=CampaignStatus.DRAFT,
        budget=spec.budget.model_dump(mode="json"),
        seed=spec.seed,
        idempotency_key=request.idempotency_key,
        request_hash=req_hash,
        episodes_done=0,
        actions_done=0,
        created_by=principal.id,
    )
    session.add(campaign)
    await session.flush()
    campaign.status = check_campaign_transition(campaign.status, CampaignStatus.VALIDATING)
    approval: Approval | None = None
    reasons = [] if preapproved_by_schedule else needs_start_approval(principal, spec)
    if reasons:
        approval = await approvals.request(
            session,
            scope=start_scope(campaign),
            requested_by=principal.id,
            ttl_seconds=approval_ttl_seconds,
            reason="start discovery campaign: " + "; ".join(reasons),
        )
        campaign.status = check_campaign_transition(campaign.status, CampaignStatus.WAITING_APPROVAL)
        campaign.pending_approval_id = approval.id
        session.add(
            CampaignApproval(
                id=new_id(),
                campaign_id=campaign.id,
                project_id=project.id,
                job_class="campaign_start",
                owner_id=principal.id,
                approval_id=approval.id,
                audit_ref=None,
                resource_limits=spec.budget.model_dump(mode="json"),
                expires_at=approval.expires_at,
            )
        )
    else:
        if preapproved_by_schedule:
            campaign.scope_ref = f"schedule:{preapproved_by_schedule}"[:200]
        await _queue(session, campaign)
    await session.flush()
    return campaign, True, approval


async def get_campaign(session: AsyncSession, campaign_id: str, *, lock: bool = False) -> DiscoveryCampaign:
    stmt = select(DiscoveryCampaign).where(DiscoveryCampaign.id == campaign_id)
    if lock:
        stmt = stmt.with_for_update()
    campaign = (await session.execute(stmt.execution_options(populate_existing=True))).scalar_one_or_none()
    if campaign is None:
        raise NotFoundError("campaign not found")
    return campaign


_WAIT_REASONS = {
    ApprovalType.START_DISCOVERY: "start approval",
    ApprovalType.ENABLE_DEPENDENCY_EGRESS: "dependency egress approval",
}


async def reconcile_campaign(session: AsyncSession, campaign: DiscoveryCampaign) -> bool:
    """Apply the decided approval a WAITING_APPROVAL campaign waits on (lazily on read, and on
    ``approval.decided``): approved -> QUEUED with a new start event (the worker resumes from durable
    progress), rejected/expired/superseded -> POLICY_DENIED. Works for the START_DISCOVERY approval of a
    new campaign and the ENABLE_DEPENDENCY_EGRESS approval of a running one alike."""
    if campaign.status != CampaignStatus.WAITING_APPROVAL or campaign.pending_approval_id is None:
        return False
    approval = await session.get(Approval, campaign.pending_approval_id)
    status = approvals.effective_status(approval) if approval is not None else ApprovalStatus.EXPIRED
    if status == ApprovalStatus.PENDING:
        return False
    if status in (ApprovalStatus.APPROVED, ApprovalStatus.CONSUMED):
        await _queue(session, campaign)
    else:
        what = _WAIT_REASONS.get(approval.approval_type, "approval") if approval is not None else "approval"
        campaign.status = check_campaign_transition(campaign.status, CampaignStatus.POLICY_DENIED)
        campaign.stop_reason = f"{what} {status.value.lower()}"
        if approval is not None and approval.approval_type == ApprovalType.ENABLE_DEPENDENCY_EGRESS:
            campaign.stop_reason += (
                "; remediation: pre-build the application images offline or approve ENABLE_DEPENDENCY_EGRESS"
                " for this application spec, then start a new campaign"
            )
        campaign.finished_at = utcnow()
        campaign.pending_approval_id = None
    await session.flush()
    return True


#: Campaign statuses from which a running campaign may stop to wait for dependency egress (§11).
EGRESS_WAIT_FROM = frozenset({CampaignStatus.QUEUED, CampaignStatus.PROVISIONING})
_APP_SPEC_HASH = re.compile(r"^(?:sha256:)?[0-9a-f]{64}$")


def egress_scope(project_id: str, app_spec_hash: str) -> ApprovalScope:
    """Project-scoped ENABLE_DEPENDENCY_EGRESS for the image builds of one AppSpec (no campaign or case in
    the scope, so every campaign of the project with the same AppSpec reuses one approval)."""
    return ApprovalScope(
        approval_type=ApprovalType.ENABLE_DEPENDENCY_EGRESS,
        project_id=project_id,
        spec_hash=app_spec_hash,
        action="enable_dependency_egress",
        materials=[],
        destinations=["package-registries"],
        expected_effect="image builds of this application spec may download dependencies; execution stays offline",
    )


async def request_dependency_egress(
    session: AsyncSession,
    campaign: DiscoveryCampaign,
    *,
    app_spec_hash: str,
    reason: str,
    requested_by: str | None = None,
    ttl_seconds: int = approvals.DEFAULT_TTL_SECONDS,
) -> Approval:
    """INTERFACES 3: the offline image build of ``campaign`` failed; ask a human for build egress.

    An APPROVED (unexpired) egress approval for the same ``app_spec_hash`` in the project is returned
    as is and the campaign keeps running (no second approval). Otherwise the campaign moves to
    WAITING_APPROVAL (from QUEUED or PROVISIONING) and waits on a new or the already pending
    project-scoped approval; ``approval.decided`` (:func:`reconcile_approval`) queues it again or denies
    it. The approval covers the build step only, never execution. Services never commit."""
    if not _APP_SPEC_HASH.fullmatch(app_spec_hash):
        raise ValidationFailedError("app_spec_hash must be a sha256 digest (sha256:<64 hex>)")
    scope = egress_scope(campaign.project_id, app_spec_hash)
    existing = await approvals.find_reusable(
        session,
        project_id=campaign.project_id,
        scope_hash=scope.scope_hash(),
        approval_type=ApprovalType.ENABLE_DEPENDENCY_EGRESS,
    )
    if existing is not None and approvals.effective_status(existing) == ApprovalStatus.APPROVED:
        return existing
    if campaign.status == CampaignStatus.WAITING_APPROVAL:
        current = await session.get(Approval, campaign.pending_approval_id) if campaign.pending_approval_id else None
        if current is not None and current.scope_hash == scope.scope_hash():
            return current  # repeated request while waiting on the same approval
        raise ConflictError(
            "the campaign already waits on another approval",
            details={"campaign_id": campaign.id, "approval_id": campaign.pending_approval_id},
        )
    if campaign.status not in EGRESS_WAIT_FROM:
        raise ConflictError(
            f"a campaign in status {campaign.status.value} cannot wait for dependency egress",
            details={"campaign_id": campaign.id, "status": campaign.status.value},
        )
    approval = existing or await approvals.request(
        session,
        scope=scope,
        requested_by=requested_by or campaign.created_by,
        ttl_seconds=ttl_seconds,
        reason=f"discovery campaign {campaign.id}: {reason}" if reason else f"discovery campaign {campaign.id}",
    )
    campaign.status = check_campaign_transition(campaign.status, CampaignStatus.WAITING_APPROVAL)
    campaign.pending_approval_id = approval.id
    campaign.stop_reason = "waiting for dependency egress approval"
    session.add(
        CampaignApproval(
            id=new_id(),
            campaign_id=campaign.id,
            project_id=campaign.project_id,
            job_class="dependency_egress",
            owner_id=campaign.created_by,
            approval_id=approval.id,
            audit_ref=None,
            resource_limits=dict(campaign.budget or {}),
            expires_at=approval.expires_at,
        )
    )
    await session.flush()
    return approval


async def _summary_row(session: AsyncSession, campaign_id: str) -> CoverageSnapshot | None:
    return (
        await session.execute(
            select(CoverageSnapshot)
            .where(CoverageSnapshot.campaign_id == campaign_id, CoverageSnapshot.metric_kind == SUMMARY_METRIC)
            .order_by(CoverageSnapshot.created_at.desc(), CoverageSnapshot.id.desc())
            .limit(1)
        )
    ).scalar_one_or_none()


async def latest_coverage_rows(session: AsyncSession, campaign_id: str) -> list[CoverageSnapshot]:
    summary = await _summary_row(session, campaign_id)
    if summary is None:
        return []
    rows = (
        await session.execute(
            select(CoverageSnapshot).where(
                CoverageSnapshot.campaign_id == campaign_id, CoverageSnapshot.created_at == summary.created_at
            )
        )
    ).scalars()
    return list(rows)


def _decode_summary(rows: Iterable[CoverageSnapshot]) -> dict[str, list[str]]:
    out: dict[str, list[str]] = {"unvisited": [], "unsupported": [], "note": [], "cell": [], "perm": [], "state": []}
    for row in rows:
        if row.metric_kind != SUMMARY_METRIC:
            continue
        for item in row.exclusions or []:
            kind, _, value = str(item).partition(":")
            if kind in out:
                out[kind].append(value)
    return out


def _summary_lists(rows: Iterable[CoverageSnapshot]) -> dict[str, list[str]]:
    """``unvisited`` / ``unsupported`` / ``note`` of the latest batch: the 0003 columns of the summary row,
    or the ``kind:value`` exclusions encoding of rows written before them."""
    rows = list(rows)
    decoded = _decode_summary(rows)
    for row in rows:
        if row.metric_kind != SUMMARY_METRIC:
            continue
        if row.unvisited is not None:
            decoded["unvisited"] = [str(v) for v in row.unvisited]
        if row.unsupported is not None:
            decoded["unsupported"] = [str(v) for v in row.unsupported]
        if row.notes is not None:
            decoded["note"] = [str(v) for v in row.notes]
    return decoded


async def coverage_report(session: AsyncSession, campaign: DiscoveryCampaign) -> CoverageOut:
    rows = await latest_coverage_rows(session, campaign.id)
    summary = _summary_lists(rows)
    metrics = [
        CoverageMetric(
            metric_kind=row.metric_kind,  # type: ignore[arg-type]
            numerator=row.numerator,
            denominator=row.denominator,
            source=row.source,  # type: ignore[arg-type]
            universe_version=row.universe_version,
            exclusions=list(row.exclusions or []),
        )
        for row in sorted(rows, key=lambda r: r.metric_kind)
        if row.metric_kind != SUMMARY_METRIC
    ]
    notes = summary["note"] or (["no coverage recorded yet"] if not rows else [])
    return CoverageOut(
        campaign_id=campaign.id,
        metrics=metrics,
        unvisited=summary["unvisited"],
        unsupported=summary["unsupported"],
        notes=notes,
    )


async def campaign_out(session: AsyncSession, campaign: DiscoveryCampaign) -> CampaignOut:
    counts = dict(
        (
            await session.execute(
                select(DiscoveryFinding.status, func.count())
                .where(DiscoveryFinding.campaign_id == campaign.id)
                .group_by(DiscoveryFinding.status)
            )
        ).all()
    )
    reported = sum(n for s, n in counts.items() if s in REPORTED_STATUSES)
    coverage_summary: dict[str, Any] = {}
    for row in await latest_coverage_rows(session, campaign.id):
        if row.metric_kind != SUMMARY_METRIC:
            coverage_summary[row.metric_kind] = {"numerator": row.numerator, "denominator": row.denominator}
    pending_type: ApprovalType | None = None
    if campaign.pending_approval_id is not None:
        pending_type = (
            await session.execute(select(Approval.approval_type).where(Approval.id == campaign.pending_approval_id))
        ).scalar_one_or_none()
    return CampaignOut(
        id=campaign.id,
        project_id=campaign.project_id,
        status=campaign.status,
        spec=DiscoverySpec.model_validate(campaign.spec),
        spec_hash=campaign.spec_hash,
        created_by=campaign.created_by,
        created_at=campaign.created_at,
        started_at=campaign.started_at,
        finished_at=campaign.finished_at,
        episodes_done=campaign.episodes_done,
        actions_done=campaign.actions_done,
        findings_count=reported,
        verified_findings=int(counts.get(FindingStatus.VERIFIED_DEFECT, 0)),
        stop_reason=campaign.stop_reason,
        pending_approval_id=campaign.pending_approval_id,
        coverage_summary=coverage_summary,
        pending_approval_type=pending_type,
        llm_calls=campaign.llm_calls,
    )


async def control_campaign(session: AsyncSession, campaign: DiscoveryCampaign, action: str) -> DiscoveryCampaign:
    """pause | resume | cancel through the campaign state machine; the worker is told via the outbox."""
    await reconcile_campaign(session, campaign)
    status = campaign.status
    if action == "pause":
        if status == CampaignStatus.PAUSED:
            return campaign
        campaign.status = check_campaign_transition(status, CampaignStatus.PAUSED)
        campaign.stop_reason = "paused by request"
    elif action == "resume":
        if status in (CampaignStatus.QUEUED, *RUNNING_STATUSES):
            return campaign
        campaign.status = check_campaign_transition(status, CampaignStatus.QUEUED)
        campaign.stop_reason = None
    elif action == "cancel":
        if status in (CampaignStatus.CANCELLED, CampaignStatus.CANCELLING):
            return campaign
        if status == CampaignStatus.DRAFT:
            campaign.status = check_campaign_transition(status, CampaignStatus.CANCELLED)
        else:
            campaign.status = check_campaign_transition(status, CampaignStatus.CANCELLING)
            if status in IDLE_STATUSES:
                campaign.status = check_campaign_transition(campaign.status, CampaignStatus.CANCELLED)
        if campaign.status == CampaignStatus.CANCELLED:
            campaign.finished_at = utcnow()
        campaign.stop_reason = "cancelled by request"
        campaign.pending_approval_id = None
    else:
        raise ValidationFailedError("unknown control action", details={"action": action[:20]})
    await session.flush()
    await outbox.add(
        session,
        event_type=CONTROL_EVENT,
        aggregate_type="discovery_campaign",
        aggregate_id=campaign.id,
        dedup_key=f"{CONTROL_EVENT}:{campaign.id}:{action}:{campaign.version}",
        project_id=campaign.project_id,
        payload={"campaign_id": campaign.id, "action": action},
    )
    return campaign


# ============================================================================== findings (API)
def finding_out(row: DiscoveryFinding) -> FindingOut:
    spec = row.spec or {}
    first = spec.get("first_occurrence") or {}
    actions = [a for a in first.get("actions") or [] if isinstance(a, Mapping)]
    evidence = [r for r in (row.first_evidence_ref, row.last_evidence_ref) if r]
    return FindingOut(
        id=row.id,
        campaign_id=row.campaign_id,
        fingerprint=row.fingerprint,
        invariant_id=row.invariant_ref,
        invariant_version=row.invariant_version,
        status=row.status,
        expected=row.expected,
        actual=row.actual,
        occurrence_count=row.occurrence_count,
        severity=row.severity,
        case_id=row.case_id,
        capsule_id=row.capsule_id,
        duplicate_of=row.duplicate_of,
        confidence=row.confidence,
        evidence_refs=list(dict.fromkeys(evidence)),
        actions=[dict(a) for a in actions[:200]],
        first_seen_at=row.first_seen_at,
        last_seen_at=row.last_seen_at,
        reproduction_run_id=_reproduction(row).get("run_id"),
    )


def _reproduction(row: DiscoveryFinding) -> dict[str, Any]:
    value = (row.spec or {}).get("reproduction")
    return dict(value) if isinstance(value, Mapping) else {}


async def get_finding(session: AsyncSession, finding_id: str) -> DiscoveryFinding:
    finding = await session.get(DiscoveryFinding, finding_id, populate_existing=True)
    if finding is None:
        raise NotFoundError("finding not found")
    return finding


_VERDICT_STATUS = {
    Verdict.VERIFIED_REPRODUCTION: FindingStatus.VERIFIED_DEFECT,
    Verdict.FLAKY: FindingStatus.FLAKY,
    Verdict.INCONCLUSIVE: FindingStatus.INCONCLUSIVE,
    Verdict.NO_REPRODUCTION: FindingStatus.INCONCLUSIVE,
}


def _strict_evidence(run: Run) -> bool:
    """The run's own evidence for VERIFIED_DEFECT (§21 DT-13): a recorded reference signature and a
    stored verification of >= 3 independent matching replays with a passing negative control."""
    if not run.reference_signature or not run.verification:
        return False
    try:
        summary = VerificationSummary.model_validate(run.verification)
    except ValueError:
        return False
    return bool(
        summary.verdict == Verdict.VERIFIED_REPRODUCTION
        and summary.negative_control == "PASS"
        and summary.matched_replays >= 3
        and summary.total_replays >= summary.matched_replays
    )


async def _rule_allows_strict(session: AsyncSession, finding: DiscoveryFinding) -> bool:
    """Whether the finding's rule may produce ``VERIFIED_DEFECT`` (DT-07, Master §21.9).

    The rule must have been strict-capable when the campaign evaluated it, and a registry rule must be
    APPROVED now (a proposal, a rejected or a superseded version never verifies a defect)."""
    if (finding.spec or {}).get("strict_capable") is False:
        return False
    if finding.invariant_ref is None or finding.invariant_version is None:
        return True
    record = (
        await session.execute(
            select(InvariantSpecRecord).where(
                InvariantSpecRecord.project_id == finding.project_id,
                InvariantSpecRecord.invariant_id == finding.invariant_ref,
                InvariantSpecRecord.version == finding.invariant_version,
            )
        )
    ).scalar_one_or_none()
    return record is None or record.review_status == InvariantReviewStatus.APPROVED


async def sync_finding(session: AsyncSession, finding: DiscoveryFinding) -> bool:
    """Adopt the verdict of the linked verification run (on read and when the run ends).

    Only a COMPLETED ``DISCOVERY_VERIFY`` run of the finding's own case, enqueued for this finding,
    counts. ``VERIFIED_DEFECT`` additionally needs the run's strict evidence (reference signature,
    >= 3 matching replays, passing negative control): the deterministic oracle and verification gate
    decide, never discovery itself (Constitution I, BD-16)."""
    reproduction = (finding.spec or {}).get("reproduction") or {}
    run_id = reproduction.get("run_id")
    if not run_id or finding.status in (
        FindingStatus.DUPLICATE,
        FindingStatus.DISMISSED,
        FindingStatus.EXPECTED_BEHAVIOR,
    ):
        return False
    run = await session.get(Run, run_id)
    if run is None or run.verdict is None or run.status != RunStatus.COMPLETED:
        return False
    if run.kind != RunKind.DISCOVERY_VERIFY or run.case_id != finding.case_id:
        return False
    run_spec = await session.get(RunSpec, run.run_spec_id)
    if run_spec is None or (run_spec.params or {}).get("finding_id") != finding.id:
        return False
    target = _VERDICT_STATUS.get(run.verdict)
    if target is None:
        return False
    if target == finding.status:
        return target == FindingStatus.VERIFIED_DEFECT and await _link_capsule(session, finding, run)
    if target == FindingStatus.VERIFIED_DEFECT and not _strict_evidence(run):
        return False
    if target == FindingStatus.VERIFIED_DEFECT and not await _rule_allows_strict(session, finding):
        # DT-07: a rule a human has not approved never yields VERIFIED_DEFECT, whatever the replays show.
        target = FindingStatus.NEEDS_ORACLE_REVIEW
        reproduction = {**reproduction, "held_for_review": "invariant not approved for strict verification"}
        if finding.status == target and (finding.spec or {}).get("reproduction") == {
            **reproduction,
            "verdict": run.verdict.value,
        }:
            return False
    finding.status = target
    if target == FindingStatus.VERIFIED_DEFECT:
        finding.confidence = "strict"
        await _link_capsule(session, finding, run)
    finding.spec = {**(finding.spec or {}), "reproduction": {**reproduction, "verdict": run.verdict.value}}
    await session.flush()
    return True


async def _link_capsule(session: AsyncSession, finding: DiscoveryFinding, run: Run) -> bool:
    """BD-18: a VERIFIED_DEFECT finding carries the capsule its verification run packaged (reduced
    fixture, recorded sequence, oracle and verification), so the finding replays and exports through the
    ordinary capsule gates. Only a built, unrevoked capsule of that very run is linked; a run whose
    privacy gate blocked packaging links nothing. Returns whether the link changed."""
    if finding.capsule_id is not None:
        return False
    named = (run.report or {}).get("capsule_id") if isinstance(run.report, Mapping) else None
    query = select(Capsule).where(
        Capsule.run_id == run.id,
        Capsule.project_id == finding.project_id,
        Capsule.revoked_at.is_(None),
        Capsule.manifest_hash.is_not(None),
    )
    if isinstance(named, str) and named:
        query = query.where(Capsule.id == named)
    capsule = (await session.execute(query.order_by(Capsule.created_at).limit(1))).scalar_one_or_none()
    if capsule is None:
        return False
    finding.capsule_id = capsule.id
    await session.flush()
    return True


async def adopt_run_verdict(session: AsyncSession, run_id: str) -> DiscoveryFinding | None:
    """Worker side of :func:`sync_finding`: the finding a finished ``DISCOVERY_VERIFY`` run was
    enqueued for adopts its verdict (returns the finding when it changed)."""
    run = await session.get(Run, run_id)
    if run is None or run.kind != RunKind.DISCOVERY_VERIFY:
        return None
    run_spec = await session.get(RunSpec, run.run_spec_id)
    finding_id = (run_spec.params or {}).get("finding_id") if run_spec is not None else None
    if not isinstance(finding_id, str):
        return None
    finding = await session.get(DiscoveryFinding, finding_id, populate_existing=True)
    if finding is None:
        return None
    return finding if await sync_finding(session, finding) else None


async def reconcile_approval(session: AsyncSession, approval_id: str) -> tuple[list[str], list[str]]:
    """Apply one decided approval to the campaigns and schedules waiting on it (``approval.decided``).

    Returns ``(campaign ids, schedule ids)`` that changed. Campaigns go QUEUED (with their start event)
    or POLICY_DENIED exactly as the lazy read-side reconciliation does."""
    campaigns = (
        await session.execute(
            select(DiscoveryCampaign).where(
                DiscoveryCampaign.pending_approval_id == approval_id,
                DiscoveryCampaign.status == CampaignStatus.WAITING_APPROVAL,
            )
        )
    ).scalars()
    changed_campaigns = [c.id for c in list(campaigns) if await reconcile_campaign(session, c)]
    schedules = (
        await session.execute(select(CampaignSchedule).where(CampaignSchedule.approval_id == approval_id))
    ).scalars()
    changed_schedules = [row.id for row in list(schedules) if await reconcile_schedule(session, row)]
    return changed_campaigns, changed_schedules


async def review_finding(
    session: AsyncSession, finding: DiscoveryFinding, review: FindingReview, *, reviewer: str
) -> list[DiscoveryFinding]:
    """Human triage (BD-14). Returns the changed findings (two on ``split``)."""
    record = {"decision": review.decision, "by": reviewer, "at": utcnow().isoformat()}
    if review.comment:
        record["comment"] = sanitize_text(review.comment, max_len=2000)
    changed = [finding]
    if review.decision == "confirm_rule":
        if finding.status == FindingStatus.VERIFIED_DEFECT:
            raise ConflictError("the finding is already a verified defect")
        finding.status = FindingStatus.CANDIDATE
    elif review.decision == "expected_behavior":
        finding.status = FindingStatus.EXPECTED_BEHAVIOR
    elif review.decision == "dismiss":
        finding.status = FindingStatus.DISMISSED
    elif review.decision == "duplicate":
        if not review.duplicate_of or review.duplicate_of == finding.id:
            raise ValidationFailedError("duplicate requires duplicate_of naming another finding")
        target = await session.get(DiscoveryFinding, review.duplicate_of)
        if target is None or target.project_id != finding.project_id:
            raise NotFoundError("finding not found")
        finding.status = FindingStatus.DUPLICATE
        finding.duplicate_of = target.id
        target.occurrence_count += finding.occurrence_count
    else:  # split
        occurrences = list(
            (
                await session.execute(
                    select(FindingOccurrence)
                    .where(FindingOccurrence.finding_id == finding.id)
                    .order_by(FindingOccurrence.occurred_at, FindingOccurrence.id)
                )
            ).scalars()
        )
        if len(occurrences) < 2:
            raise ConflictError("a finding with a single occurrence cannot be split")
        siblings = (
            await session.execute(
                select(func.count()).where(
                    DiscoveryFinding.campaign_id == finding.campaign_id,
                    DiscoveryFinding.fingerprint.like(finding.fingerprint[:60] + ":split%"),
                )
            )
        ).scalar_one()
        moved = occurrences[1:]
        twin = DiscoveryFinding(
            id=new_id(),
            campaign_id=finding.campaign_id,
            project_id=finding.project_id,
            fingerprint=f"{finding.fingerprint[:60]}:split{siblings + 1}",
            grouping_key=finding.grouping_key,
            invariant_ref=finding.invariant_ref,
            invariant_version=finding.invariant_version,
            status=FindingStatus.NEEDS_ORACLE_REVIEW,
            expected=finding.expected,
            actual=finding.actual,
            occurrence_count=max(1, finding.occurrence_count - 1),
            first_evidence_ref=moved[0].evidence_ref,
            last_evidence_ref=moved[-1].evidence_ref,
            severity=finding.severity,
            confidence="observation",
            spec={**(finding.spec or {}), "first_occurrence": moved[0].context, "split_from": finding.id},
        )
        session.add(twin)
        await session.flush()
        for occ in moved:
            occ.finding_id = twin.id
        finding.occurrence_count = 1
        changed.append(twin)
    finding.spec = {**(finding.spec or {}), "review": record}
    await session.flush()
    return changed


@dataclass
class Handoff:
    finding: DiscoveryFinding
    case_id: str
    plan_id: str
    approval: Approval | None
    created: bool


async def reproduce_finding(
    session: AsyncSession,
    finding: DiscoveryFinding,
    *,
    project: Project,
    requested_by: str,
    idempotency_key: str,
    approval_ttl_seconds: int,
    redactor: TextRedactor,
) -> Handoff:
    """Finding -> case + reviewed TestPlan (planner ``discovery``) + ``discovery.finding.reproduce`` (BD-17)."""
    reproduction = dict((finding.spec or {}).get("reproduction") or {})
    if finding.case_id is not None and reproduction.get("plan_id"):
        approval = await session.get(Approval, reproduction["approval_id"]) if reproduction.get("approval_id") else None
        return Handoff(finding, finding.case_id, str(reproduction["plan_id"]), approval, False)
    if finding.status not in REPRODUCIBLE_STATUSES:
        raise ConflictError(
            f"findings in status {finding.status.value} are not handed off for reproduction",
            details={"status": finding.status.value},
        )
    handoff = discovery_engine("handoff")
    payload = dict(finding.spec or {})
    handoff.derive_oracle(payload)  # raises UnsupportedError for classification-only rules
    campaign = await get_campaign(session, finding.campaign_id)
    source_id = (campaign.spec_ref or "").removeprefix("source:") or None
    rule = str(payload.get("rule_kind") or "")
    title = f"Discovery: {finding.invariant_ref or rule} violated"
    if payload.get("operation_id"):
        title += f" after {payload['operation_id']}"
    case, _ = await cases.create(
        session,
        project=project,
        created_by=requested_by,
        request=CaseCreate(
            title=title[:300],
            description=(
                f"Autonomous discovery campaign {campaign.id} found a violation of "
                f"{finding.invariant_ref or rule} (finding {finding.id}, fingerprint {finding.fingerprint}). "
                "The recorded action sequence and the derived oracle are attached as the test plan."
            ),
            category=CaseCategory.DATA if rule in ("store", "idempotency") else CaseCategory.API,
            expected=PredicateText(kind="text", text=finding.expected[:2000] or "the invariant holds"),
            observed=PredicateText(kind="text", text=finding.actual[:2000] or "the invariant is violated"),
            source_id=source_id,
            idempotency_key=f"discovery-finding:{finding.id}",
        ),
        redactor=redactor,
    )
    plan_id = f"discovery-{finding.id}"[:64]
    plan = handoff.build_test_plan(plan_id=plan_id, case_id=case.id, payload=payload)
    record, approval = await analysis.submit_plan(
        session, case=case, plan=plan, submitted_by=requested_by, ttl_seconds=approval_ttl_seconds
    )
    finding.case_id = case.id
    finding.spec = {
        **payload,
        "reproduction": {
            "idempotency_key": idempotency_key[:200],
            "case_id": case.id,
            "plan_id": plan_id,
            "plan_record_id": record.id,
            "approval_id": approval.id,
            "requested_by": requested_by,
        },
    }
    await outbox.add(
        session,
        event_type=REPRODUCE_EVENT,
        aggregate_type="discovery_finding",
        aggregate_id=finding.id,
        dedup_key=f"{REPRODUCE_EVENT}:{finding.id}",
        project_id=finding.project_id,
        payload={"finding_id": finding.id, "case_id": case.id},
    )
    await session.flush()
    return Handoff(finding, case.id, plan_id, approval, True)


#: ``FindingReproduceOut.status`` values (an open string in the contract).
REPRODUCE_QUEUED = "QUEUED"
REPRODUCE_WAITING_APPROVAL = "WAITING_APPROVAL"
REPRODUCE_DEDUPLICATED = "DEDUPLICATED"


def reproduce_out(handoff: Handoff) -> FindingReproduceOut:
    """``POST /discovery/findings/{id}/reproduce`` answer (BD-17, contracts 0.11 §3).

    ``DEDUPLICATED`` when an earlier request already owns the case (``deduplicated`` true); otherwise
    ``WAITING_APPROVAL`` while the LAUNCH_PLAN approval of the reproduction plan is undecided and
    ``QUEUED`` once it is approved (the worker enqueues the verification run on the hand-off event;
    ``run_id`` is filled as soon as it did)."""
    reproduction = _reproduction(handoff.finding)
    approval = handoff.approval
    if not handoff.created:
        status = REPRODUCE_DEDUPLICATED
    elif approval is not None and approvals.effective_status(approval) == ApprovalStatus.PENDING:
        status = REPRODUCE_WAITING_APPROVAL
    else:
        status = REPRODUCE_QUEUED
    run_id = reproduction.get("run_id")
    return FindingReproduceOut(
        finding_id=handoff.finding.id,
        case_id=handoff.case_id,
        run_id=run_id if isinstance(run_id, str) else None,
        approval_id=approval.id if approval is not None else None,
        status=status,
        deduplicated=not handoff.created,
        plan_id=handoff.plan_id,
        finding=finding_out(handoff.finding),
    )


async def record_reproduction_run(session: AsyncSession, finding: DiscoveryFinding, run_id: str) -> None:
    reproduction = dict((finding.spec or {}).get("reproduction") or {})
    if reproduction.get("run_id") == run_id:
        return
    reproduction["run_id"] = run_id
    finding.spec = {**(finding.spec or {}), "reproduction": reproduction}
    await session.flush()


# ============================================================================== invariants (API)
def invariant_out(row: InvariantSpecRecord) -> InvariantOut:
    return InvariantOut(
        id=row.id,
        project_id=row.project_id,
        invariant_id=row.invariant_id,
        version=row.version,
        spec=InvariantSpec.model_validate(row.spec),
        review_status=row.review_status.value,
        created_by=row.created_by,
        created_at=row.created_at,
        approved_by=row.approved_by,
        approval_id=row.approval_id,
    )


def invariant_scope(project_id: str, spec: InvariantSpec) -> ApprovalScope:
    return ApprovalScope(
        approval_type=ApprovalType.APPROVE_INVARIANT,
        project_id=project_id,
        spec_hash=content_hash(spec),
        action="approve_invariant",
        materials=[f"{spec.invariant_id}@v{spec.version}"],
        destinations=["project-invariant-registry"],
        expected_effect="use this rule as an approved oracle for discovery findings",
    )


async def _registered_invariant(
    session: AsyncSession, project_id: str, stored: InvariantSpec
) -> tuple[InvariantSpecRecord, bool, Approval | None] | None:
    """The already registered record of this invariant version (idempotent registration), or None.
    The same version with different content is a conflict: a changed rule needs a new version."""
    existing = (
        await session.execute(
            select(InvariantSpecRecord).where(
                InvariantSpecRecord.project_id == project_id,
                InvariantSpecRecord.invariant_id == stored.invariant_id,
                InvariantSpecRecord.version == stored.version,
            )
        )
    ).scalar_one_or_none()
    if existing is None:
        return None
    if content_hash(
        InvariantSpec.model_validate(existing.spec).model_copy(update={"review_status": InvariantReviewStatus.PROPOSED})
    ) != content_hash(stored):
        raise IdempotencyConflictError(
            "this invariant version already exists with different content; register a new version",
            details={"invariant_id": stored.invariant_id, "version": stored.version},
        )
    approval = await session.get(Approval, existing.approval_id) if existing.approval_id else None
    return existing, False, approval


async def create_invariant(
    session: AsyncSession,
    *,
    project_id: str,
    request: InvariantCreate,
    created_by: str,
    approval_ttl_seconds: int,
) -> tuple[InvariantSpecRecord, bool, Approval | None]:
    """Register an invariant version. Approval is only ever granted through APPROVE_INVARIANT (BD-11)."""
    spec = request.spec
    stored = spec.model_copy(update={"review_status": InvariantReviewStatus.PROPOSED})
    known = await _registered_invariant(session, project_id, stored)
    if known is not None:
        return known
    wants_approval = spec.review_status == InvariantReviewStatus.APPROVED
    if wants_approval and spec.provenance == InvariantProvenance.AI_PROPOSED:
        raise ValidationFailedError(
            "AI-proposed invariants are registered as PROPOSED; a human re-submits them as USER_APPROVED to approve"
        )
    record = InvariantSpecRecord(
        id=new_id(),
        project_id=project_id,
        invariant_id=spec.invariant_id,
        version=spec.version,
        spec=stored.model_dump(mode="json"),
        provenance=spec.provenance,
        scope=spec.scope,
        review_status=InvariantReviewStatus.PROPOSED,
        created_by=created_by,
    )
    try:
        async with session.begin_nested():
            session.add(record)
            await session.flush()
    except SAIntegrityError:
        # A concurrent request registered the same version first (two campaigns of one project naming
        # one reviewed rule): answer with that record, exactly as a sequential retry would.
        known = await _registered_invariant(session, project_id, stored)
        if known is None:
            raise
        return known
    approval: Approval | None = None
    if wants_approval:
        approval = await approvals.request(
            session,
            scope=invariant_scope(project_id, stored),
            requested_by=created_by,
            ttl_seconds=approval_ttl_seconds,
            reason=f"approve invariant {spec.invariant_id} v{spec.version}",
        )
        record.approval_id = approval.id
    await session.flush()
    return record, True, approval


async def reconcile_invariant(session: AsyncSession, record: InvariantSpecRecord) -> bool:
    if record.review_status != InvariantReviewStatus.PROPOSED or record.approval_id is None:
        return False
    approval = await session.get(Approval, record.approval_id)
    status = approvals.effective_status(approval) if approval is not None else ApprovalStatus.EXPIRED
    if status == ApprovalStatus.PENDING:
        return False
    if status in (ApprovalStatus.APPROVED, ApprovalStatus.CONSUMED) and approval is not None:
        record.review_status = InvariantReviewStatus.APPROVED
        record.approved_by = approval.approved_by
    elif status == ApprovalStatus.REJECTED:
        record.review_status = InvariantReviewStatus.REJECTED
    else:
        record.approval_id = None
    if record.review_status == InvariantReviewStatus.APPROVED:
        spec = InvariantSpec.model_validate(record.spec)
        record.spec = spec.model_copy(update={"review_status": InvariantReviewStatus.APPROVED}).model_dump(mode="json")
        older = (
            await session.execute(
                select(InvariantSpecRecord).where(
                    InvariantSpecRecord.project_id == record.project_id,
                    InvariantSpecRecord.invariant_id == record.invariant_id,
                    InvariantSpecRecord.version < record.version,
                    InvariantSpecRecord.review_status == InvariantReviewStatus.APPROVED,
                )
            )
        ).scalars()
        for row in older:
            row.review_status = InvariantReviewStatus.SUPERSEDED
    await session.flush()
    return True


async def approved_invariants(session: AsyncSession, project_id: str) -> list[InvariantSpec]:
    rows = (
        await session.execute(
            select(InvariantSpecRecord).where(
                InvariantSpecRecord.project_id == project_id,
                InvariantSpecRecord.review_status.in_([InvariantReviewStatus.PROPOSED, InvariantReviewStatus.APPROVED]),
            )
        )
    ).scalars()
    out: list[InvariantSpec] = []
    for row in rows:
        await reconcile_invariant(session, row)
        if row.review_status == InvariantReviewStatus.APPROVED:
            out.append(InvariantSpec.model_validate(row.spec))
    return out


# ============================================================================== schedules (API)
def schedule_out(row: CampaignSchedule) -> ScheduleOut:
    return ScheduleOut(
        id=row.id,
        project_id=row.project_id,
        cron=row.cron,
        spec=DiscoverySpec.model_validate(row.spec),
        severity_threshold=row.severity_threshold,
        enabled=row.enabled,
        approval_status=row.approval_status,
        created_at=row.created_at,
        next_run_at=row.next_run_at,
    )


async def create_schedule(
    session: AsyncSession,
    *,
    project: Project,
    request: ScheduleCreate,
    owner_id: str,
    approval_ttl_seconds: int,
) -> tuple[CampaignSchedule, Approval]:
    """A schedule always needs an explicit START_DISCOVERY approval of its spec (BD-21)."""
    if request.spec.project_id != project.id:
        raise ValidationFailedError("spec.project_id must match the project of the request")
    await _project_source(session, project.id, request.spec.source_ref)
    schedules = discovery_engine("schedules")
    first = schedules.next_run(request.cron, utcnow())
    row = CampaignSchedule(
        id=new_id(),
        project_id=project.id,
        cron=" ".join(request.cron.split()),
        spec=request.spec.model_dump(mode="json"),
        severity_threshold=request.severity_threshold,
        enabled=request.enabled,
        owner_id=owner_id,
        approval_status=ApprovalStatus.PENDING,
        resource_limits=request.spec.budget.model_dump(mode="json"),
        next_run_at=first,
    )
    session.add(row)
    await session.flush()
    approval = await approvals.request(
        session,
        scope=ApprovalScope(
            approval_type=ApprovalType.START_DISCOVERY,
            project_id=project.id,
            spec_hash=request.spec.spec_hash(),
            action="schedule_campaigns",
            materials=[row.id, row.cron],
            destinations=["local-sandbox"],
            expected_effect="start discovery campaigns on this cron schedule within the approved budget",
        ),
        requested_by=owner_id,
        ttl_seconds=approval_ttl_seconds,
        reason=f"schedule discovery campaigns ({row.cron})",
    )
    row.approval_id = approval.id
    row.expires_at = None
    await session.flush()
    return row, approval


async def reconcile_schedule(session: AsyncSession, row: CampaignSchedule) -> bool:
    if row.approval_id is None or row.approval_status != ApprovalStatus.PENDING:
        return False
    approval = await session.get(Approval, row.approval_id)
    status = approvals.effective_status(approval) if approval is not None else ApprovalStatus.EXPIRED
    if status == ApprovalStatus.PENDING:
        return False
    row.approval_status = ApprovalStatus.APPROVED if status == ApprovalStatus.CONSUMED else status
    await session.flush()
    return True


async def fire_due_schedules(
    session: AsyncSession, *, now: datetime | None = None, approval_ttl_seconds: int = 3600
) -> list[DiscoveryCampaign]:
    """Create campaigns for approved, enabled schedules whose ``next_run_at`` has passed."""
    now = now or utcnow()
    schedules = discovery_engine("schedules")
    created: list[DiscoveryCampaign] = []
    rows = (
        await session.execute(
            select(CampaignSchedule).where(CampaignSchedule.enabled.is_(True), CampaignSchedule.next_run_at <= now)
        )
    ).scalars()
    for row in list(rows):
        await reconcile_schedule(session, row)
        if row.approval_status != ApprovalStatus.APPROVED:
            continue
        project = await session.get(Project, row.project_id)
        if project is None:
            continue
        due = row.next_run_at or now
        key = f"schedule:{row.id}:{due.strftime('%Y%m%dT%H%M')}"
        spec = DiscoverySpec.model_validate(row.spec)
        campaign, was_created, _ = await create_campaign(
            session,
            project=project,
            principal=_schedule_principal(row.owner_id),
            request=CampaignCreate(spec=spec, idempotency_key=key),
            approval_ttl_seconds=approval_ttl_seconds,
            preapproved_by_schedule=row.id,
        )
        row.last_run_at = now
        row.next_run_at = schedules.next_run(row.cron, max(now, due))
        if was_created:
            created.append(campaign)
    await session.flush()
    return created


def _schedule_principal(owner_id: str) -> AuthPrincipal:
    """The schedule owner acting through the approved schedule (the approval already covers the start)."""
    return AuthPrincipal(
        id=owner_id,
        kind=PrincipalKind.USER,
        subject=f"schedule-owner:{owner_id}",
        display_name="schedule owner",
        token_scopes=frozenset(),
        auth_method="system",
    )


# ============================================================================== worker persistence
async def begin_campaign(session: AsyncSession, campaign_id: str) -> DiscoveryCampaign | None:
    """QUEUED/PAUSED-resume -> PROVISIONING. Returns None when the campaign must not run now."""
    campaign = await get_campaign(session, campaign_id, lock=True)
    await reconcile_campaign(session, campaign)
    if campaign.status == CampaignStatus.CANCELLING:
        campaign.status = check_campaign_transition(campaign.status, CampaignStatus.CANCELLED)
        campaign.finished_at = utcnow()
        await session.flush()
        return None
    if campaign.status in RUNNING_STATUSES:
        # a previous worker died mid-campaign: resume from durable progress
        if campaign.status != CampaignStatus.PROVISIONING:
            campaign.status = check_campaign_transition(campaign.status, CampaignStatus.PAUSED)
            campaign.status = check_campaign_transition(campaign.status, CampaignStatus.PROVISIONING)
        await session.flush()
        return campaign
    if campaign.status != CampaignStatus.QUEUED:
        return None
    campaign.status = check_campaign_transition(campaign.status, CampaignStatus.PROVISIONING)
    campaign.started_at = campaign.started_at or utcnow()
    campaign.stop_reason = None
    if campaign.llm_calls is None:
        campaign.llm_calls = 0  # counting starts with the first worker; see add_llm_calls
    await session.flush()
    return campaign


async def add_llm_calls(session: AsyncSession, campaign_id: str, calls: int) -> int:
    """Worker side: add ``calls`` model calls to the campaign's counter (``CampaignOut.llm_calls``).
    The discovery engine's deterministic planner makes none; a bound model planner reports here."""
    if calls < 0:
        raise ValidationFailedError("calls must be >= 0")
    campaign = await get_campaign(session, campaign_id, lock=True)
    campaign.llm_calls = (campaign.llm_calls or 0) + calls
    await session.flush()
    return campaign.llm_calls


async def move_campaign(
    session: AsyncSession,
    campaign_id: str,
    target: CampaignStatus,
    *,
    stop_reason: str | None = None,
    allowed_from: Iterable[CampaignStatus] | None = None,
) -> DiscoveryCampaign:
    """Transition by the state machine; a concurrent pause/cancel wins (no transition is forced)."""
    campaign = await get_campaign(session, campaign_id, lock=True)
    if allowed_from is not None and campaign.status not in set(allowed_from):
        return campaign
    if campaign.status == target or campaign.status in CAMPAIGN_TERMINAL:
        return campaign
    campaign.status = check_campaign_transition(campaign.status, target)
    if stop_reason is not None:
        campaign.stop_reason = sanitize_text(stop_reason, max_len=500)
    if target in CAMPAIGN_TERMINAL:
        campaign.finished_at = utcnow()
    await session.flush()
    return campaign


async def campaign_status(session: AsyncSession, campaign_id: str) -> CampaignStatus:
    status = (
        await session.execute(select(DiscoveryCampaign.status).where(DiscoveryCampaign.id == campaign_id))
    ).scalar_one_or_none()
    if status is None:
        raise NotFoundError("campaign not found")
    return status


async def start_episode(
    session: AsyncSession,
    *,
    campaign_id: str,
    key: str,
    seed: int,
    actor_profile: str,
    runtime_id: str | None,
) -> DiscoveryEpisode | None:
    """Idempotent episode start: a completed episode is skipped; a stale one is retried as attempt+1."""
    rows = list(
        (
            await session.execute(
                select(DiscoveryEpisode)
                .where(DiscoveryEpisode.campaign_id == campaign_id, DiscoveryEpisode.episode_key == key)
                .order_by(DiscoveryEpisode.attempt.desc())
            )
        ).scalars()
    )
    if any(r.status in ("completed", "exhausted") for r in rows):
        return None
    for row in rows:
        if row.status == "running":
            row.status = "abandoned"
            row.finished_at = utcnow()
    episode = DiscoveryEpisode(
        id=new_id(),
        campaign_id=campaign_id,
        episode_key=key[:200],
        actor_profile=actor_profile[:64],
        seed=seed,
        attempt=(rows[0].attempt + 1) if rows else 1,
        runtime_id=(runtime_id or "")[:200] or None,
        action_count=0,
        scope_status="in_scope",
        status="running",
    )
    session.add(episode)
    await session.flush()
    return episode


async def finish_episode(
    session: AsyncSession, *, campaign_id: str, episode_id: str, status: str, action_count: int, counts_as_episode: bool
) -> None:
    episode = await session.get(DiscoveryEpisode, episode_id)
    if episode is None:
        return
    episode.status = status[:16]
    episode.action_count = action_count
    episode.finished_at = utcnow()
    if counts_as_episode and status in ("completed", "exhausted"):
        campaign = await get_campaign(session, campaign_id)
        campaign.episodes_done += 1
    await session.flush()


async def record_step(
    session: AsyncSession,
    *,
    campaign_id: str,
    episode_id: str,
    actions: Iterable[tuple[dict[str, Any], str]],
    states: Iterable[tuple[str, str | None, str | None, dict[str, Any]]],
    transitions: Iterable[dict[str, Any]],
    http_actions: int,
) -> None:
    """Accepted actions (in order), canonical states (visit counts) and transitions (counts)."""
    seq = (
        await session.execute(
            select(func.coalesce(func.max(DiscoveryAction.seq), 0)).where(DiscoveryAction.episode_id == episode_id)
        )
    ).scalar_one()
    for action, outcome in actions:
        seq += 1
        session.add(
            DiscoveryAction(
                id=new_id(),
                campaign_id=campaign_id,
                episode_id=episode_id,
                seq=seq,
                action=action,
                outcome=outcome[:32],
            )
        )
    for state_hash, role, route, summary in states:
        row = (
            await session.execute(
                select(DiscoveryState).where(
                    DiscoveryState.campaign_id == campaign_id, DiscoveryState.state_hash == state_hash[:80]
                )
            )
        ).scalar_one_or_none()
        if row is None:
            session.add(
                DiscoveryState(
                    id=new_id(),
                    campaign_id=campaign_id,
                    state_hash=state_hash[:80],
                    role=(role or None) and role[:64],
                    route=(route or None) and route[:300],
                    summary=summary,
                    visits=1,
                )
            )
        else:
            row.visits += 1
        await session.flush()
    for item in transitions:
        row = (
            await session.execute(
                select(DiscoveryTransition).where(
                    DiscoveryTransition.campaign_id == campaign_id,
                    DiscoveryTransition.from_state == item["from_state"],
                    DiscoveryTransition.to_state == item["to_state"],
                    DiscoveryTransition.action_handle == item["action_handle"][:200],
                    DiscoveryTransition.actor_id == item["actor_id"][:64],
                )
            )
        ).scalar_one_or_none()
        if row is None:
            session.add(
                DiscoveryTransition(
                    id=new_id(),
                    campaign_id=campaign_id,
                    from_state=item["from_state"],
                    to_state=item["to_state"],
                    role=(item.get("role") or None) and str(item["role"])[:64],
                    action_kind=str(item["action_kind"])[:16],
                    action_handle=item["action_handle"][:200],
                    actor_id=item["actor_id"][:64],
                    coverage_key=(item.get("coverage_key") or None) and str(item["coverage_key"])[:200],
                    observed=True,
                    count=1,
                )
            )
        else:
            row.count += 1
        await session.flush()
    if http_actions:
        campaign = await get_campaign(session, campaign_id)
        campaign.actions_done += http_actions
    await session.flush()


async def record_finding(
    session: AsyncSession,
    *,
    campaign: DiscoveryCampaign,
    fingerprint: str,
    grouping_key: str,
    invariant_ref: str | None,
    invariant_version: int | None,
    status: FindingStatus,
    confidence: str,
    severity: str,
    expected: str,
    actual: str,
    spec: dict[str, Any],
    episode_id: str | None,
    occurrence: dict[str, Any],
    evidence_ref: str | None,
) -> tuple[DiscoveryFinding, bool]:
    """Dedup by (campaign, fingerprint); every occurrence counts, the first ``MAX_OCCURRENCE_ROWS`` are kept."""
    row = (
        await session.execute(
            select(DiscoveryFinding).where(
                DiscoveryFinding.campaign_id == campaign.id, DiscoveryFinding.fingerprint == fingerprint[:80]
            )
        )
    ).scalar_one_or_none()
    created = row is None
    if row is None:
        row = DiscoveryFinding(
            id=new_id(),
            campaign_id=campaign.id,
            project_id=campaign.project_id,
            fingerprint=fingerprint[:80],
            grouping_key=grouping_key[:80],
            invariant_ref=(invariant_ref or None) and invariant_ref[:64],
            invariant_version=invariant_version,
            status=status,
            expected=sanitize_text(expected, max_len=4000),
            actual=sanitize_text(actual, max_len=4000),
            occurrence_count=1,
            first_evidence_ref=evidence_ref,
            last_evidence_ref=evidence_ref,
            severity=severity[:16],
            confidence=confidence[:16],
            spec=spec,
        )
        session.add(row)
        await session.flush()
    else:
        row.occurrence_count += 1
        row.last_evidence_ref = evidence_ref or row.last_evidence_ref
        row.last_seen_at = utcnow()
    stored = (await session.execute(select(func.count()).where(FindingOccurrence.finding_id == row.id))).scalar_one()
    if stored < MAX_OCCURRENCE_ROWS:
        session.add(
            FindingOccurrence(
                id=new_id(), finding_id=row.id, episode_id=episode_id, evidence_ref=evidence_ref, context=occurrence
            )
        )
    await session.flush()
    return row, created


async def update_finding_triage(
    session: AsyncSession,
    *,
    campaign_id: str,
    fingerprint: str,
    status: FindingStatus,
    confidence: str,
    triage: dict[str, Any],
) -> DiscoveryFinding | None:
    row = (
        await session.execute(
            select(DiscoveryFinding).where(
                DiscoveryFinding.campaign_id == campaign_id, DiscoveryFinding.fingerprint == fingerprint[:80]
            )
        )
    ).scalar_one_or_none()
    if row is None:
        return None
    if row.status in (FindingStatus.CANDIDATE, FindingStatus.NEEDS_ORACLE_REVIEW):
        row.status = status
        row.confidence = confidence[:16]
    row.spec = {**(row.spec or {}), "triage": triage}
    await session.flush()
    return row


async def record_coverage(
    session: AsyncSession,
    *,
    campaign: DiscoveryCampaign,
    report: CoverageReport,
    cells: Iterable[str] = (),
    permissions: Mapping[tuple[str, str], str] | None = None,
    states: Iterable[str] = (),
) -> None:
    """One coverage batch (all rows share ``created_at``) plus a summary row used as the resume checkpoint."""
    stamp = utcnow()
    for metric in report.metrics:
        session.add(
            CoverageSnapshot(
                id=new_id(),
                campaign_id=campaign.id,
                revision=campaign.immutable_revision,
                profile=campaign.profile,
                metric_kind=metric.metric_kind,
                numerator=metric.numerator,
                denominator=metric.denominator,
                source=metric.source,
                universe_version=metric.universe_version[:32],
                path_artifact_ref=None,
                exclusions=list(metric.exclusions),
                created_at=stamp,
            )
        )
    # The CoverageReport lists live in their own columns (migration 0003); the summary row's exclusions
    # keep only the resume checkpoint (cells, permission verdicts, states).
    summary = (
        [f"cell:{c}" for c in sorted(cells)]
        + [f"perm:{op}|{role}|{verdict}" for (op, role), verdict in sorted((permissions or {}).items())]
        + [f"state:{s}" for s in sorted(states)]
    )
    session.add(
        CoverageSnapshot(
            id=new_id(),
            campaign_id=campaign.id,
            revision=campaign.immutable_revision,
            profile=campaign.profile,
            metric_kind=SUMMARY_METRIC,
            numerator=0,
            denominator=None,
            source="semantic_runner",
            universe_version="checkpoint",
            path_artifact_ref=None,
            exclusions=summary,
            unvisited=list(report.unvisited),
            unsupported=list(report.unsupported),
            notes=list(report.notes),
            created_at=stamp,
        )
    )
    await session.flush()


@dataclass
class StoredProgress:
    completed_episodes: set[str]
    attempts: dict[str, int]
    cells: set[str]
    states: set[str]
    transitions: set[tuple[str, str, str, str]]
    permissions: dict[tuple[str, str], str]
    actions_done: int
    episodes_done: int
    elapsed_seconds: float


async def load_progress(session: AsyncSession, campaign: DiscoveryCampaign) -> StoredProgress:
    episodes = list(
        (await session.execute(select(DiscoveryEpisode).where(DiscoveryEpisode.campaign_id == campaign.id))).scalars()
    )
    completed = {e.episode_key for e in episodes if e.status in ("completed", "exhausted")}
    attempts: dict[str, int] = {}
    for e in episodes:
        attempts[e.episode_key] = max(attempts.get(e.episode_key, 0), e.attempt)
    transitions = {
        (t.from_state, t.to_state, t.action_handle, t.actor_id)
        for t in (
            await session.execute(select(DiscoveryTransition).where(DiscoveryTransition.campaign_id == campaign.id))
        ).scalars()
    }
    states = set(
        (
            await session.execute(select(DiscoveryState.state_hash).where(DiscoveryState.campaign_id == campaign.id))
        ).scalars()
    )
    summary = _decode_summary([r for r in [await _summary_row(session, campaign.id)] if r is not None])
    permissions: dict[tuple[str, str], str] = {}
    for item in summary["perm"]:
        parts = item.split("|")
        if len(parts) == 3:
            permissions[(parts[0], parts[1])] = parts[2]
    elapsed = 0.0
    if campaign.started_at is not None:
        elapsed = sum(((e.finished_at or utcnow()) - e.created_at).total_seconds() for e in episodes if e.created_at)
    return StoredProgress(
        completed_episodes=completed,
        attempts=attempts,
        cells=set(summary["cell"]),
        states=states | set(summary["state"]),
        transitions=transitions,
        permissions=permissions,
        actions_done=campaign.actions_done,
        episodes_done=campaign.episodes_done,
        elapsed_seconds=max(0.0, elapsed),
    )


async def running_episodes(session: AsyncSession, campaign_id: str, *, stale_after: timedelta) -> tuple[int, int]:
    """(running, stale) episode counts for control decisions."""
    rows = list(
        (
            await session.execute(
                select(DiscoveryEpisode.created_at).where(
                    DiscoveryEpisode.campaign_id == campaign_id, DiscoveryEpisode.status == "running"
                )
            )
        ).scalars()
    )
    cutoff = utcnow() - stale_after
    return len(rows), sum(1 for created in rows if created < cutoff)
