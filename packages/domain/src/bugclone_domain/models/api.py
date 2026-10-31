"""REST API v1 request/response DTOs (§10.1, §19.4, §21.8).

The FastAPI app uses exactly these models, so the generated OpenAPI document, the Python SDK,
the TypeScript SDK, the CLI, the MCP server and the Web UI all share one contract.
Response models are lenient (ignore unknown fields) so additive minor changes stay compatible;
request models are strict.
"""

from __future__ import annotations

from datetime import datetime
from typing import Any, Generic, Literal, TypeVar

from pydantic import BaseModel, ConfigDict, Field

from bugclone_domain.enums import (
    ApprovalStatus,
    ApprovalType,
    ArtifactRole,
    ArtifactStatus,
    CampaignStatus,
    CapsuleVariant,
    CapsuleVerificationState,
    CaseCategory,
    CaseState,
    DataClassification,
    DataMode,
    ExportGate,
    FindingStatus,
    FixVerdict,
    PrincipalKind,
    ProjectStatus,
    Role,
    RootCauseAssessment,
    RunEventType,
    RunKind,
    RunProfile,
    RunStatus,
    Scope,
    SourceKind,
    Stage,
    SupportLevel,
    Verdict,
)
from bugclone_domain.models.approvals import ApprovalScope
from bugclone_domain.models.case import PredicateText
from bugclone_domain.models.common import Budgets, LenientModel, StrictModel
from bugclone_domain.models.dataset import DatasetReport
from bugclone_domain.models.discovery import CoverageReport, DiscoverySpec, InvariantSpec
from bugclone_domain.models.evidence import CodeReference, Hypothesis, MissingInput, Observation
from bugclone_domain.models.oracle import OracleResult, TestPlan, VerificationSummary
from bugclone_domain.models.platform import AdapterManifest, CapabilityReport, ExperimentResult
from bugclone_domain.models.policy import ProjectPolicy

T = TypeVar("T")


class Page(BaseModel, Generic[T]):
    """Cursor pagination: ``limit`` default 20, max 100; cursors are opaque."""

    model_config = ConfigDict(extra="ignore")

    items: list[T]
    next_cursor: str | None = None


# ------------------------------------------------------------------------------ health
class HealthOut(LenientModel):
    status: Literal["ok"] = "ok"
    build_version: str


class ReadyOut(LenientModel):
    ready: bool
    dependencies: dict[str, bool] = Field(default_factory=dict)


# ------------------------------------------------------------------------------ identity
class PrincipalOut(LenientModel):
    id: str
    kind: PrincipalKind
    subject: str
    display_name: str
    disabled: bool = False


class MeOut(PrincipalOut):
    """``GET /me``: the calling principal plus everything that decides what it may do (FR-01, FP-25).

    Effective rights are the intersection of the principal's roles and the token's scopes; the UI uses
    this only to hide controls, the server enforces independently.
    """

    system_roles: list[str] = Field(default_factory=list, description="Deployment-wide roles, e.g. operator")
    project_roles: dict[str, Role] = Field(default_factory=dict, description="project_id -> role")
    token_scopes: list[Scope] = Field(default_factory=list, description="Scopes of the presented token")
    token_project_ids: list[str] | None = Field(
        default=None, description="Projects the token is restricted to; null = every project of the principal"
    )
    is_bootstrap_admin: bool = False
    auth_method: Literal["token", "oidc", "system"] = "token"


class TokenCreate(StrictModel):
    name: str = Field(min_length=1, max_length=100)
    kind: PrincipalKind = PrincipalKind.SERVICE
    scopes: list[Scope] = Field(default_factory=lambda: [Scope.CASE_READ, Scope.RUN_READ])
    project_ids: list[str] = Field(default_factory=list)
    role: Role = Role.AGENT
    expires_in_days: int = Field(default=30, ge=1, le=365)


class TokenOut(LenientModel):
    id: str
    principal_id: str
    name: str
    scopes: list[Scope]
    expires_at: datetime
    revoked_at: datetime | None = None
    token: str | None = Field(default=None, description="Plaintext, returned exactly once on creation")


# ------------------------------------------------------------------------------ projects
class ProjectCreate(StrictModel):
    name: str = Field(min_length=1, max_length=120)
    slug: str | None = Field(default=None, pattern=r"^[a-z0-9][a-z0-9\-]{0,62}$")
    profile: RunProfile = RunProfile.LOCAL_TRUSTED
    policy: ProjectPolicy | None = None


class ProjectPatch(StrictModel):
    name: str | None = Field(default=None, min_length=1, max_length=120)
    policy: ProjectPolicy | None = None


class ProjectOut(LenientModel):
    id: str
    slug: str
    name: str
    status: ProjectStatus
    policy_version: int
    policy: ProjectPolicy
    owner_id: str
    created_at: datetime
    version: int
    my_role: Role | None = None


class MemberSet(StrictModel):
    principal_id: str
    role: Role
    additional_scopes: list[Scope] = Field(default_factory=list)


class MemberOut(LenientModel):
    project_id: str
    principal_id: str
    role: Role
    additional_scopes: list[Scope] = Field(default_factory=list)
    display_name: str | None = None


# ------------------------------------------------------------------------------ sources
class SourceCreate(StrictModel):
    kind: SourceKind
    repo_path: str | None = Field(default=None, description="Local checkout path (local profile only)")
    repo_uri: str | None = None
    commit: str | None = None
    ref: str | None = None
    subdir: str | None = Field(default=None, description="Relative app directory inside the repository")
    snapshot_artifact_id: str | None = None
    adapter_id: str | None = None
    license_note: str | None = None
    include_uncommitted: bool = False


class SourceOut(LenientModel):
    id: str
    project_id: str
    kind: SourceKind
    repo_uri_redacted: str | None = None
    commit_sha: str | None = None
    subdir: str | None = None
    snapshot_artifact_id: str | None = None
    snapshot_sha256: str | None = None
    adapter_id: str | None = None
    license_note: str | None = None
    created_at: datetime


# ------------------------------------------------------------------------------ artifacts
class ArtifactScan(LenientModel):
    findings_count: int = 0
    finding_kinds: list[str] = Field(default_factory=list)
    blocked_external: bool = True
    truncated: bool = False
    notes: list[str] = Field(default_factory=list)


class ArtifactOut(LenientModel):
    id: str
    project_id: str
    sha256: str
    media_type: str
    bytes: int
    role: ArtifactRole
    classification: DataClassification
    status: ArtifactStatus
    uploader_id: str
    original_name: str | None = None
    created_at: datetime
    retention_at: datetime | None = None
    scan: ArtifactScan = Field(default_factory=ArtifactScan)
    sanitized_artifact_id: str | None = None


class DownloadLinkOut(LenientModel):
    url: str
    expires_at: datetime


# ------------------------------------------------------------------------------ cases
class CaseCreate(StrictModel):
    title: str = Field(min_length=1, max_length=300)
    description: str | None = Field(default=None, max_length=20_000)
    category: CaseCategory = CaseCategory.UI_API_DATA
    expected: PredicateText | None = None
    observed: PredicateText | None = None
    source_id: str | None = None
    run_profile: RunProfile = RunProfile.LOCAL_TRUSTED
    data_mode: DataMode = DataMode.SYNTHETIC_ONLY
    budgets: Budgets | None = None
    external_provider_allowed: bool = False
    idempotency_key: str | None = Field(default=None, max_length=200)


class CasePatch(StrictModel):
    expected_version: int
    title: str | None = Field(default=None, min_length=1, max_length=300)
    description: str | None = Field(default=None, max_length=20_000)
    category: CaseCategory | None = None
    expected: PredicateText | None = None
    observed: PredicateText | None = None
    source_id: str | None = None
    data_mode: DataMode | None = None
    budgets: Budgets | None = None


class CaseOut(LenientModel):
    id: str
    project_id: str
    title: str
    description_sanitized: str | None = None
    category: CaseCategory
    expected: PredicateText | None = None
    observed: PredicateText | None = None
    source_id: str | None = None
    run_profile: RunProfile
    data_mode: DataMode
    budgets: Budgets
    external_provider_allowed: bool
    state: CaseState
    created_by: str
    created_at: datetime
    updated_at: datetime
    version: int
    latest_run_id: str | None = None
    latest_verdict: Verdict | None = None
    artifact_count: int = 0


class CaseAttach(StrictModel):
    artifact_id: str
    role: ArtifactRole
    locator: dict[str, Any] | None = None


class CaseArtifactOut(LenientModel):
    case_id: str
    artifact: ArtifactOut
    role: ArtifactRole


class AnalysisOut(LenientModel):
    case_id: str
    observations: list[Observation] = Field(default_factory=list)
    hypotheses: list[Hypothesis] = Field(default_factory=list)
    missing_inputs: list[MissingInput] = Field(default_factory=list)
    code_refs: list[CodeReference] = Field(default_factory=list)
    plan: TestPlan | None = None
    plan_approval_id: str | None = None
    verdict_hint: str = "NEEDS_INPUT"
    warnings: list[str] = Field(default_factory=list)


class PlanSubmit(StrictModel):
    """A human-edited or human-written TestPlan submitted for approval."""

    plan: TestPlan


# ------------------------------------------------------------------------------ runs
class RunCreate(StrictModel):
    """RunSpecRequest."""

    kind: RunKind = RunKind.REPRODUCE
    data_mode: DataMode | None = None
    plan_id: str | None = None
    profile: RunProfile | None = None
    budgets: Budgets | None = None
    reference_dataset_artifact_id: str | None = None
    idempotency_key: str = Field(min_length=1, max_length=200)
    reason: str | None = Field(default=None, max_length=500)


class RunRetry(StrictModel):
    reason: str = Field(min_length=1, max_length=500)
    idempotency_key: str = Field(min_length=1, max_length=200)


class RunProgress(LenientModel):
    stage: Stage | None = None
    done: int = 0
    total: int | None = None
    message: str | None = None


class BudgetUsage(LenientModel):
    wall_seconds_used: float = 0
    wall_seconds_limit: int = 1800
    candidate_runs: int = 0
    candidate_limit: int = 100
    llm_calls: int = 0
    llm_call_limit: int = 20
    tokens: int = 0
    token_limit: int = 100_000


class RunOut(LenientModel):
    id: str
    case_id: str
    project_id: str
    kind: RunKind
    status: RunStatus
    verdict: Verdict | None = None
    root_cause: RootCauseAssessment = RootCauseAssessment.UNKNOWN
    fix_verdict: FixVerdict = FixVerdict.NOT_TESTED
    export_gate: ExportGate = ExportGate.NOT_RUN
    workflow_id: str
    run_spec_id: str | None = None
    parent_run_id: str | None = None
    capsule_id: str | None = None
    attempt_no: int = 1
    created_by: str
    created_at: datetime
    started_at: datetime | None = None
    finished_at: datetime | None = None
    progress: RunProgress = Field(default_factory=RunProgress)
    budget: BudgetUsage = Field(default_factory=BudgetUsage)
    waiting_reason: str | None = None
    pending_approval_id: str | None = None
    version: int = 1
    next_poll_seconds: int = 3


class RunEventOut(LenientModel):
    run_id: str
    seq: int
    event_type: RunEventType
    stage: Stage | None = None
    state: RunStatus | None = None
    payload: dict[str, Any] = Field(default_factory=dict)
    occurred_at: datetime


class CandidateOut(LenientModel):
    id: str
    candidate_hash: str
    parent_hash: str | None = None
    origin: str
    row_count: int
    bytes: int
    constraint_state: str
    oracle_outcome: str | None = None
    accepted: bool


class DatasetOut(LenientModel):
    run_id: str
    report: DatasetReport
    graph: dict[str, Any] = Field(default_factory=dict, description="Tables/relations metadata only, never raw values")
    candidates: list[CandidateOut] = Field(default_factory=list)


class ReportOut(LenientModel):
    run_id: str
    case_id: str
    kind: RunKind
    status: RunStatus
    verdict: Verdict | None
    root_cause: RootCauseAssessment
    fix_verdict: FixVerdict
    export_gate: ExportGate
    summary: str
    verification: VerificationSummary
    dataset: DatasetReport | None = None
    oracle_results: list[OracleResult] = Field(default_factory=list)
    observations: list[Observation] = Field(default_factory=list)
    hypotheses: list[Hypothesis] = Field(default_factory=list)
    evidence_refs: list[str] = Field(default_factory=list)
    limitations: list[str] = Field(default_factory=list)
    privacy_report: dict[str, Any] = Field(default_factory=dict)
    budget: BudgetUsage = Field(default_factory=BudgetUsage)
    reference_signature_id: str | None = None
    plan_id: str | None = None


# ------------------------------------------------------------------------------ approvals
class ApprovalOut(LenientModel):
    id: str
    project_id: str
    case_id: str | None = None
    run_id: str | None = None
    approval_type: ApprovalType
    scope: ApprovalScope
    scope_hash: str
    status: ApprovalStatus
    requested_by: str
    approved_by: str | None = None
    single_use: bool = False
    created_at: datetime
    expires_at: datetime
    decided_at: datetime | None = None
    consumed_at: datetime | None = None
    reason: str = ""
    review_url: str | None = None


# ------------------------------------------------------------------------------ capsules
class CapsuleCreate(StrictModel):
    variant: CapsuleVariant = CapsuleVariant.SOURCE_REFERENCE
    include_source: bool = False
    idempotency_key: str = Field(min_length=1, max_length=200)


class CapsuleOut(LenientModel):
    id: str
    case_id: str
    run_id: str
    manifest_hash: str | None = None
    artifact_id: str | None = None
    variant: CapsuleVariant
    verification_state: CapsuleVerificationState
    export_gate: ExportGate
    created_at: datetime
    manifest: dict[str, Any] | None = None
    pending_approval_id: str | None = None
    revoked: bool = False


class ReplayRequest(StrictModel):
    profile: RunProfile = RunProfile.LOCAL_TRUSTED
    source_id: str | None = Field(default=None, description="Required for SOURCE_REFERENCE capsules")
    repetitions: int | None = Field(default=None, ge=1, le=10)
    idempotency_key: str = Field(min_length=1, max_length=200)


class VerifyFixRequest(StrictModel):
    source_id: str
    idempotency_key: str = Field(min_length=1, max_length=200)


# ------------------------------------------------------------------------------ audit / admin
class AuditEventOut(LenientModel):
    id: str
    project_id: str | None = None
    principal_id: str | None = None
    operation: str
    subject_ref: str | None = None
    outcome: Literal["allowed", "denied", "error"]
    request_id: str | None = None
    occurred_at: datetime
    metadata: dict[str, Any] = Field(default_factory=dict)


class WorkerOut(LenientModel):
    id: str
    pool: str
    kind: str
    capabilities: list[str] = Field(default_factory=list)
    state: Literal["healthy", "degraded", "unhealthy", "draining"]
    heartbeat_age_seconds: float
    active_sandboxes: int = 0
    active_leases: int = 0
    reason: str | None = None


class WorkerPoolOut(LenientModel):
    pool_id: str
    workers: list[WorkerOut]
    queue_depth: int = 0
    capacity: int = 0


# ------------------------------------------------------------------------------ integrations
class GithubIssueImport(StrictModel):
    project_id: str
    repo: str = Field(pattern=r"^[A-Za-z0-9_.\-]+/[A-Za-z0-9_.\-]+$")
    issue_number: int = Field(ge=1)
    idempotency_key: str | None = None


class GithubIssuePublish(StrictModel):
    run_id: str
    repo: str = Field(pattern=r"^[A-Za-z0-9_.\-]+/[A-Za-z0-9_.\-]+$")
    issue_number: int = Field(ge=1)
    capsule_id: str | None = None
    idempotency_key: str = Field(min_length=1, max_length=200)


class IntegrationConfig(StrictModel):
    enabled: bool = True
    settings: dict[str, Any] = Field(default_factory=dict, description="Non-secret settings")
    secret_ref: str | None = Field(default=None, description="Reference (env:NAME / file:path / keyring:name)")
    webhook_secret_ref: str | None = None


class IntegrationOut(LenientModel):
    project_id: str
    provider: str
    enabled: bool
    settings: dict[str, Any] = Field(default_factory=dict)
    has_secret: bool = False
    last_test_ok: bool | None = None
    live_verified: bool = False


class IntegrationTestOut(LenientModel):
    provider: str
    ok: bool
    detail: str
    scopes: list[str] = Field(default_factory=list)


class WebhookAck(LenientModel):
    """``POST /integrations/{provider}/webhooks`` acknowledgement (FP-22, FT-17).

    The signature is verified before anything else. ``duplicate``: the delivery id was seen before and
    nothing was processed again; ``ignored``: the event type is not handled. Providers that expect a
    specific body (e.g. a URL-verification challenge) receive it instead; such bodies parse as
    ``accepted``. An empty response body also means ``accepted``.
    """

    status: Literal["accepted", "duplicate", "ignored"] = "accepted"
    provider: str | None = None
    delivery_id: str | None = None
    receipt_id: str | None = None
    reason: str | None = None


# ------------------------------------------------------------------------------ capabilities / adapters
class CapabilitiesOut(LenientModel):
    tool_version: str
    components: list[CapabilityReport]


class AdapterOut(LenientModel):
    manifest: AdapterManifest
    installed: bool = True
    level: SupportLevel = SupportLevel.SUPPORTED
    detail: str = ""


class AdapterValidateRequest(StrictModel):
    manifest: AdapterManifest


# ------------------------------------------------------------------------------ experiments / fixes / visual
class ExperimentCreate(StrictModel):
    kind: Literal["flaky_repeat", "fault_injection", "cross_browser", "event_order", "differential"]
    attempts: int = Field(default=5, ge=1, le=100)
    seeds: list[int] = Field(default_factory=list)
    browsers: list[Literal["chromium", "firefox", "webkit"]] = Field(default_factory=list)
    fault_profile: dict[str, Any] = Field(default_factory=dict)
    idempotency_key: str = Field(min_length=1, max_length=200)


class ExperimentOut(LenientModel):
    id: str
    case_id: str
    status: RunStatus
    result: ExperimentResult | None = None
    created_at: datetime


class FixProposalCreate(StrictModel):
    run_id: str
    max_context_files: int = Field(default=5, ge=1, le=50)
    idempotency_key: str = Field(min_length=1, max_length=200)


class FixProposalOut(LenientModel):
    id: str
    case_id: str
    run_id: str
    status: Literal["PROPOSED", "NEEDS_INPUT", "REJECTED"]
    diff_artifact_id: str | None = None
    rationale: str = ""
    evidence_refs: list[str] = Field(default_factory=list)
    requires_approval_for_pr: bool = True


class VisualComparisonOut(LenientModel):
    case_id: str
    expected_artifact_id: str | None = None
    actual_artifact_id: str | None = None
    diff_artifact_id: str | None = None
    viewport: tuple[int, int] | None = None
    pixel_diff_ratio: float | None = None
    regions: list[dict[str, Any]] = Field(default_factory=list)
    dom_differences: list[str] = Field(default_factory=list)
    conclusion: Literal["DIFFERENT", "SAME", "INCONCLUSIVE"] = "INCONCLUSIVE"
    notes: list[str] = Field(default_factory=list)


class AuditExportCreate(StrictModel):
    since: datetime | None = None
    until: datetime | None = None


class AuditExportOut(LenientModel):
    """``POST /projects/{id}/audit-exports``: a verified JSONL export of the project's audit chain (FR-43, FP-25).

    ``chain_verified`` reports whether the hash chain verified up to ``head_hash`` when the export was
    taken; the export itself is a ``PROJECT_SANITIZED`` artifact (``artifact_id``).
    """

    id: str
    project_id: str
    status: Literal["QUEUED", "RUNNING", "COMPLETED", "FAILED"]
    artifact_id: str | None = None
    event_count: int = Field(default=0, ge=0)
    head_hash: str | None = None
    chain_verified: bool = False
    since: datetime | None = None
    until: datetime | None = None
    created_at: datetime


# ------------------------------------------------------------------------------ discovery
class CampaignCreate(StrictModel):
    spec: DiscoverySpec
    idempotency_key: str = Field(min_length=1, max_length=200)


class CampaignOut(LenientModel):
    id: str
    project_id: str
    status: CampaignStatus
    spec: DiscoverySpec
    spec_hash: str
    created_by: str
    created_at: datetime
    started_at: datetime | None = None
    finished_at: datetime | None = None
    episodes_done: int = 0
    actions_done: int = 0
    findings_count: int = 0
    verified_findings: int = 0
    stop_reason: str | None = None
    pending_approval_id: str | None = None
    coverage_summary: dict[str, Any] = Field(default_factory=dict)


class FindingOut(LenientModel):
    id: str
    campaign_id: str
    fingerprint: str
    invariant_id: str | None = None
    invariant_version: int | None = None
    status: FindingStatus
    expected: str
    actual: str
    occurrence_count: int
    severity: str | None = None
    case_id: str | None = None
    capsule_id: str | None = None
    duplicate_of: str | None = None
    confidence: str
    evidence_refs: list[str] = Field(default_factory=list)
    actions: list[dict[str, Any]] = Field(default_factory=list)
    first_seen_at: datetime | None = None
    last_seen_at: datetime | None = None


class FindingReview(StrictModel):
    decision: Literal["confirm_rule", "expected_behavior", "dismiss", "duplicate", "split"]
    duplicate_of: str | None = None
    comment: str | None = Field(default=None, max_length=2000)


class FindingReproduce(StrictModel):
    idempotency_key: str = Field(min_length=1, max_length=200)


class FindingReproduceOut(LenientModel):
    """``POST /discovery/findings/{id}/reproduce``: a deduplicated case/run handle or a pending approval (BD-17).

    ``status`` is ``QUEUED`` (a case exists and reproduction was enqueued), ``WAITING_APPROVAL``
    (``approval_id`` must be decided by a human first) or ``DEDUPLICATED`` (an earlier request for the
    same finding already owns ``case_id``/``run_id``; ``deduplicated`` is then true). It is a string,
    not an enum, until the producing endpoint has shipped, so clients must tolerate further values.
    """

    finding_id: str
    case_id: str | None = None
    run_id: str | None = None
    approval_id: str | None = None
    status: str = Field(default="QUEUED", description="QUEUED | WAITING_APPROVAL | DEDUPLICATED")
    deduplicated: bool = False


class CoverageOut(CoverageReport):
    pass


class InvariantCreate(StrictModel):
    spec: InvariantSpec


class InvariantOut(LenientModel):
    id: str
    project_id: str
    invariant_id: str
    version: int
    spec: InvariantSpec
    review_status: str
    created_by: str
    created_at: datetime
    approved_by: str | None = None


class ScheduleCreate(StrictModel):
    cron: str = Field(min_length=9, max_length=100)
    spec: DiscoverySpec
    severity_threshold: Literal["low", "medium", "high", "critical"] = "high"
    enabled: bool = True


class ScheduleOut(LenientModel):
    id: str
    project_id: str
    cron: str
    spec: DiscoverySpec
    severity_threshold: str
    enabled: bool
    approval_status: ApprovalStatus
    created_at: datetime
    next_run_at: datetime | None = None
