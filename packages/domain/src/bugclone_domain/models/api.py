# SPDX-License-Identifier: Apache-2.0
"""REST API v1 request/response DTOs (§10.1, §19.4, §21.8).

The FastAPI app uses exactly these models, so the generated OpenAPI document, the Python SDK,
the TypeScript SDK, the CLI, the MCP server and the Web UI all share one contract.
Response models are lenient (ignore unknown fields) so additive minor changes stay compatible;
request models are strict. ``docs/architecture/wave4-contracts.md`` lists what contracts 0.11 added.
"""

from __future__ import annotations

import re
from datetime import datetime
from typing import Any, Generic, Literal, TypeVar

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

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
    FieldLevel,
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
from bugclone_domain.models.capsule import CapsuleManifest
from bugclone_domain.models.case import PredicateText
from bugclone_domain.models.common import SERVICE_NAME_PATTERN, Budgets, LenientModel, StrictModel
from bugclone_domain.models.dataset import DatasetReport
from bugclone_domain.models.discovery import CoverageReport, DiscoverySpec, InvariantSpec
from bugclone_domain.models.evidence import (
    CodeReference,
    ConflictTrust,
    EvidenceConflict,
    Hypothesis,
    MissingInput,
    Observation,
)
from bugclone_domain.models.faults import FaultProfile
from bugclone_domain.models.integrations import PublishableTarget
from bugclone_domain.models.oracle import OracleResult, TestPlan, VerificationSummary
from bugclone_domain.models.platform import AdapterManifest, CapabilityReport, ExperimentResult
from bugclone_domain.models.policy import ProjectPolicy
from bugclone_domain.models.visual import (
    CorrectionAction,
    GroundingResult,
    NormalizedBox,
    Overlay,
    VisualDifference,
    VisualTimeline,
    normalized_box,
)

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

    Roles shape: ``system_roles`` is a list of deployment-wide role names (``operator``, ...);
    ``project_roles`` maps a project id to the principal's :class:`~bugclone_domain.enums.Role` there
    (``{"prj_1": "developer"}``). A scope value this client does not know (a newer server) is moved to
    ``unknown_scopes`` instead of failing the whole response (added in 0.11); clients treat unknown
    scopes as granting nothing.
    """

    system_roles: list[str] = Field(default_factory=list, description="Deployment-wide roles, e.g. operator")
    project_roles: dict[str, Role] = Field(default_factory=dict, description="project_id -> role")
    token_scopes: list[Scope] = Field(default_factory=list, description="Scopes of the presented token")
    token_project_ids: list[str] | None = Field(
        default=None, description="Projects the token is restricted to; null = every project of the principal"
    )
    is_bootstrap_admin: bool = False
    auth_method: Literal["token", "oidc", "system"] = "token"
    unknown_scopes: list[str] = Field(
        default_factory=list, description="Token scopes this client version does not know (added in 0.11)"
    )

    @model_validator(mode="before")
    @classmethod
    def _split_unknown_scopes(cls, data: Any) -> Any:
        if not isinstance(data, dict) or not isinstance(data.get("token_scopes"), list):
            return data
        known = {scope.value for scope in Scope}
        scopes: list[Any] = data["token_scopes"]
        unknown = [v for v in scopes if isinstance(v, str) and v not in known]
        if not unknown:
            return data
        previous = data.get("unknown_scopes")
        carried = [v for v in previous if isinstance(v, str)] if isinstance(previous, list) else []
        return {
            **data,
            "token_scopes": [v for v in scopes if not (isinstance(v, str) and v not in known)],
            "unknown_scopes": list(dict.fromkeys([*carried, *unknown])),
        }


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
    gate: ExportGate | None = Field(
        default=None, description="Privacy leak-gate decision of the scan; null when the content was not scanned"
    )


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
    status: Literal["PENDING", "RUNNING", "DONE", "FAILED"] | None = Field(
        default=None, description="State of the latest analysis request; null when none was requested"
    )
    conflicts: list[EvidenceConflict] = Field(
        default_factory=list, description="Evidence conflicts of the case (FT-06; added in 0.11)"
    )


class ConflictResolutionCreate(StrictModel):
    """``POST /cases/{case_id}/conflicts/{conflict_id}/resolution`` (FT-06; added in 0.11).

    A human states which modality to trust (``both``: the discrepancy itself is the defect). The decision
    is recorded as a ``REPORTED`` observation; it never sets a verdict. The author is the caller.
    """

    trusted: ConflictTrust
    note: str = Field(default="", max_length=2000)
    idempotency_key: str = Field(min_length=1, max_length=200)


class ConflictResolutionOut(LenientModel):
    """The recorded resolution. ``id`` is the id of the ``REPORTED`` resolution observation."""

    id: str
    case_id: str
    conflict_id: str
    fingerprint: str | None = Field(default=None, description="EvidenceConflict.fingerprint")
    trusted: ConflictTrust
    note: str = ""
    author: str = Field(description="Principal id of the human who resolved the conflict")
    created_at: datetime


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


class RunResume(StrictModel):
    """``POST /runs/{id}/resume``: continue a ``WAITING_INPUT`` run after the missing input was supplied."""

    reason: str = Field(default="", max_length=500, description="What was supplied (audited, sanitized)")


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


class CapsuleManifestOut(LenientModel):
    """``GET /capsules/{capsule_id}/manifest``: the stored manifest and its hash (added in 0.11).

    ``manifest_hash`` is ``CapsuleManifest.manifest_hash()`` (sha256 of the canonical manifest without its
    signature); clients recompute it to detect tampering.
    """

    manifest_hash: str
    manifest: CapsuleManifest


class SigningKeyOut(LenientModel):
    """``GET /capsules/signing-key``: the public half of the deployment's capsule signing key (added in 0.11).

    ``fingerprint_sha256`` is the lower-case hex sha256 of the raw 32-byte Ed25519 public key and
    ``key_id`` is ``"sha256:" + fingerprint_sha256`` - the value of ``CapsuleSignature.key_id``. The
    private key never leaves the orchestrator's home.
    """

    key_id: str = Field(pattern=r"^sha256:[0-9a-f]{64}$")
    algorithm: Literal["ed25519"] = "ed25519"
    public_key_pem: str = Field(description="SubjectPublicKeyInfo PEM")
    fingerprint_sha256: str = Field(pattern=r"^[0-9a-f]{64}$")

    @model_validator(mode="after")
    def _key_id_matches(self) -> SigningKeyOut:
        if self.key_id != f"sha256:{self.fingerprint_sha256}":
            raise ValueError("key_id must be 'sha256:' + fingerprint_sha256")
        return self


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


class IntegrationPublishRequest(StrictModel):
    """``POST /projects/{project_id}/integrations/{provider}/publish`` (FP-21, FP-22; moved to the domain in 0.11).

    Publishes the sanitized report of ``run_id`` to one target. The wire form is unchanged.
    """

    run_id: str
    target: PublishableTarget
    capsule_id: str | None = None
    idempotency_key: str = Field(min_length=1, max_length=200)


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
    accepted: bool | None = Field(default=None, description="True when status is accepted (set by the API)")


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


class AdapterValidationOut(AdapterOut):
    """``POST /adapters/validate``: ``AdapterOut`` plus the evidence behind ``level`` (FP-24)."""

    distribution: str | None = None
    distribution_version: str | None = None
    trust_verdict: str | None = None
    trust_reason: str | None = None
    approval_id: str | None = None
    problems: list[str] = Field(default_factory=list)
    reports: list[CapabilityReport] = Field(default_factory=list)


# ------------------------------------------------------------------------------ experiments / fixes / visual
#: A pinned source revision: a registered source, a commit or a snapshot hash (never a moving branch).
REVISION_REF_PATTERN = r"^(?:source:[A-Za-z0-9_\-]{1,100}|commit:[0-9a-f]{7,64}|snapshot:sha256:[0-9a-f]{64})$"
MAX_VARIANTS = 8


def _check_variant(value: str) -> str:
    """``<service>=<image>`` with the image pinned by digest (``@sha256:``) or an explicit tag other than
    ``latest``."""
    service, sep, image = value.partition("=")
    if not sep or not re.fullmatch(SERVICE_NAME_PATTERN, service):
        raise ValueError(f"variant must be '<service>=<image>': {value!r}")
    if not image or len(image) > 300 or any(c.isspace() for c in image) or image.startswith("-"):
        raise ValueError(f"variant image is not a valid image reference: {value!r}")
    if "@" in image:
        if not re.fullmatch(r"[^@]+@sha256:[0-9a-f]{64}", image):
            raise ValueError(f"variant digest must be @sha256:<64 hex>: {value!r}")
        return value
    last = image.rsplit("/", 1)[-1]
    if ":" not in last:
        raise ValueError(f"variant image must be pinned by tag or digest: {value!r}")
    if last.rsplit(":", 1)[1] in ("", "latest"):
        raise ValueError(f"variant image must not use the latest tag: {value!r}")
    return value


class ExperimentCreate(StrictModel):
    """``POST /cases/{case_id}/experiments`` (FP-07, FP-14, FP-15, BD-12, BD-13).

    Added in 0.11 (all optional; rules apply only to the new fields):

    * ``fault`` - the typed :class:`~bugclone_domain.models.faults.FaultProfile` of a ``fault_injection``
      experiment. ``fault_profile`` (free-form) stays accepted: when ``fault`` is absent the API validates
      ``fault_profile`` against ``FaultProfile`` and rejects a non-conforming one with 422. Setting both is
      an error.
    * ``kind="version_variant"`` with ``variants`` - each entry ``<service>=<image>`` (pinned by tag or
      digest, never ``latest``) is one arm that replaces that service's image; the approved launch
      manifest is the baseline arm. Variant images go through the launch approval like any image.
    * ``baseline_ref`` / ``variant_ref`` - pinned revisions (``source:<id>``, ``commit:<sha>``,
      ``snapshot:sha256:<hex>``) a ``differential`` experiment compares with identical fixtures and
      profile (BD-13); ``baseline_ref`` may also pin the baseline of ``version_variant``. Without
      ``baseline_ref`` the case's current revision is the baseline. A ``differential`` experiment without
      ``variant_ref`` has nothing to compare and ends ``BLOCKED``.
    """

    kind: Literal["flaky_repeat", "fault_injection", "cross_browser", "event_order", "differential", "version_variant"]
    attempts: int = Field(default=5, ge=1, le=100)
    seeds: list[int] = Field(default_factory=list)
    browsers: list[Literal["chromium", "firefox", "webkit"]] = Field(default_factory=list)
    fault_profile: dict[str, Any] = Field(default_factory=dict)
    idempotency_key: str = Field(min_length=1, max_length=200)
    fault: FaultProfile | None = Field(default=None, description="Typed FP-14 fault profile (added in 0.11)")
    baseline_ref: str | None = Field(
        default=None, pattern=REVISION_REF_PATTERN, description="Pinned baseline revision (added in 0.11)"
    )
    variant_ref: str | None = Field(
        default=None, pattern=REVISION_REF_PATTERN, description="Pinned revision to compare (added in 0.11)"
    )
    variants: list[str] = Field(
        default_factory=list,
        description=f"version_variant arms, at most {MAX_VARIANTS}: '<service>=<pinned image>' (added in 0.11)",
    )

    @field_validator("variants")
    @classmethod
    def _variants(cls, value: list[str]) -> list[str]:
        if len(value) > MAX_VARIANTS:
            raise ValueError(f"at most {MAX_VARIANTS} variants")
        for item in value:
            _check_variant(item)
        if len(set(value)) != len(value):
            raise ValueError("variants must not repeat")
        return value

    @model_validator(mode="after")
    def _new_fields(self) -> ExperimentCreate:
        if self.fault is not None:
            if self.kind != "fault_injection":
                raise ValueError("fault is only valid for fault_injection experiments")
            if self.fault_profile:
                raise ValueError("give either fault or fault_profile, not both")
        if self.variants and self.kind != "version_variant":
            raise ValueError("variants are only valid for version_variant experiments")
        if self.kind == "version_variant" and not self.variants:
            raise ValueError("version_variant experiments need at least one variant")
        if self.variant_ref is not None and self.kind != "differential":
            raise ValueError("variant_ref is only valid for differential experiments")
        if self.baseline_ref is not None and self.kind not in ("differential", "version_variant"):
            raise ValueError("baseline_ref is only valid for differential and version_variant experiments")
        if self.baseline_ref is not None and self.baseline_ref == self.variant_ref:
            raise ValueError("baseline_ref and variant_ref must differ")
        return self


class ExperimentOut(LenientModel):
    id: str
    case_id: str
    status: RunStatus
    result: ExperimentResult | None = None
    created_at: datetime
    project_id: str | None = None
    kind: str | None = Field(default=None, description="Experiment kind as requested (ExperimentCreate.kind)")
    attempts: int | None = Field(default=None, ge=1, description="Requested number of attempts")
    finished_at: datetime | None = None


class FixProposalCreate(StrictModel):
    run_id: str
    max_context_files: int = Field(default=5, ge=1, le=50)
    idempotency_key: str = Field(min_length=1, max_length=200)


class FixProposalOut(LenientModel):
    """A review-only fix proposal (FP-17). ``PENDING`` until the generator reports, ``FAILED`` when it could not."""

    id: str
    case_id: str
    run_id: str
    status: Literal["PENDING", "PROPOSED", "NEEDS_INPUT", "REJECTED", "FAILED"]
    diff_artifact_id: str | None = None
    rationale: str = ""
    evidence_refs: list[str] = Field(default_factory=list)
    requires_approval_for_pr: bool = True
    files_artifact_id: str | None = Field(default=None, description="Proposed full file contents (JSON artifact)")
    max_context_files: int | None = Field(default=None, ge=1, le=50)
    created_at: datetime | None = None
    finished_at: datetime | None = None


_GIT_REPO_RE = r"^[A-Za-z0-9_.\-]+/[A-Za-z0-9_.\-]+$"
_GIT_REF_RE = re.compile(
    r"^(?!-)(?!/)(?!.*\.\.)(?!.*//)(?!.*@\{)(?!.*/$)(?!.*\.lock$)(?!.*\.$)[A-Za-z0-9._/\-]{1,200}$"
)


class PullRequestCreate(StrictModel):
    """``POST /fix-proposals/{id}/pull-request``: request an approval-gated *draft* pull request (FP-17)."""

    repo: str = Field(pattern=_GIT_REPO_RE, max_length=200, description="owner/name")
    base: str = Field(max_length=200)
    head_branch: str = Field(max_length=200)
    title: str | None = Field(default=None, max_length=250)
    idempotency_key: str = Field(min_length=1, max_length=200)

    @model_validator(mode="after")
    def _valid_branches(self) -> PullRequestCreate:
        for name in (self.base, self.head_branch):
            if not _GIT_REF_RE.match(name):
                raise ValueError("invalid git branch name")
        if self.base == self.head_branch:
            raise ValueError("head branch must differ from base branch")
        return self


class PublicationOut(LenientModel):
    """An outbound integration publication (issue comment, check run, chat message, pull request) (FP-21)."""

    id: str
    project_id: str
    provider: str
    kind: str
    destination: str
    status: str = Field(description="PENDING_APPROVAL | QUEUED | PUBLISHED | FAILED | REJECTED")
    approval_id: str | None = None
    spec_hash: str
    case_id: str | None = None
    run_id: str | None = None
    subject_ref: str | None = None
    receipt: dict[str, Any] | None = None
    error: str | None = None
    created_at: datetime
    published_at: datetime | None = None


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


# ------------------------------------------------------------------------------ visual laboratory (FP-09; 0.11)
class VisualTimelineOut(LenientModel):
    """``GET /cases/{case_id}/visual-timeline`` (FP-09; added in 0.11).

    ``NOT_BUILT``: the case has no visual evidence yet or no build was requested; ``PENDING``: a build is
    queued or running; ``READY``: ``timeline`` holds the document; ``FAILED``: ``reason`` says why. In
    ``timeline`` the worker-local ``*_path`` fields carry only file names; images are served through the
    ``*artifact_id`` fields.
    """

    case_id: str
    status: Literal["NOT_BUILT", "PENDING", "READY", "FAILED"]
    timeline: VisualTimeline | None = None
    timeline_artifact_id: str | None = Field(default=None, description="Stored bugclone.visual-timeline.v1 JSON")
    reason: str | None = None
    updated_at: datetime | None = None


class GroundingRequest(StrictModel):
    """``POST /cases/{case_id}/visual-timeline/ground``: locate an expected text and/or a DOM selector."""

    text: str | None = Field(default=None, min_length=1, max_length=500)
    selector: str | None = Field(default=None, min_length=1, max_length=300)
    frame_id: str | None = Field(default=None, min_length=1, max_length=300)

    @model_validator(mode="after")
    def _something_to_find(self) -> GroundingRequest:
        if self.text is None and self.selector is None:
            raise ValueError("give text and/or selector")
        return self


class GroundingResultOut(GroundingResult):
    """Grounding result for the case. ``recorded``: the result was appended to the timeline's groundings."""

    case_id: str
    recorded: bool = False


class ManualCorrectionCreate(StrictModel):
    """``POST /cases/{case_id}/visual-timeline/corrections`` (FP-09 manual correction).

    ``replace_text`` needs ``text``; ``set_bbox`` needs ``bbox`` (normalized ``(x0, y0, x1, y1)``); the
    author is the caller. The API answers with the updated timeline.
    """

    observation_id: str = Field(min_length=1, max_length=300)
    action: CorrectionAction
    text: str | None = Field(default=None, min_length=1, max_length=4000)
    bbox: NormalizedBox | None = None
    reason: str = Field(default="", max_length=500)
    idempotency_key: str | None = Field(default=None, min_length=1, max_length=200)

    @field_validator("bbox")
    @classmethod
    def _normalized(cls, value: NormalizedBox | None) -> NormalizedBox | None:
        return normalized_box(value) if value is not None else None

    @model_validator(mode="after")
    def _action_payload(self) -> ManualCorrectionCreate:
        if self.action == "replace_text" and self.text is None:
            raise ValueError("replace_text needs text")
        if self.action == "set_bbox" and self.bbox is None:
            raise ValueError("set_bbox needs bbox")
        if self.action != "replace_text" and self.text is not None:
            raise ValueError("text is only valid for replace_text")
        if self.action != "set_bbox" and self.bbox is not None:
            raise ValueError("bbox is only valid for set_bbox")
        return self


class VisualCompareRequest(StrictModel):
    """Expected (reference) frame vs actual frame, with dynamic-region masks (normalized boxes)."""

    expected_frame_id: str = Field(min_length=1, max_length=300)
    actual_frame_id: str = Field(min_length=1, max_length=300)
    masks: list[NormalizedBox] = Field(default_factory=list, max_length=32)
    threshold: int = Field(default=0, ge=0, le=255, description="Per-channel difference tolerated as equal")

    @field_validator("masks")
    @classmethod
    def _normalized(cls, value: list[NormalizedBox]) -> list[NormalizedBox]:
        return [normalized_box(box) for box in value]


class OverlayRequest(StrictModel):
    """``POST /cases/{case_id}/visual-timeline/overlays``: render overlays of frames (empty = every frame of
    the timeline) with masks, optionally after a new expected/actual comparison."""

    frame_ids: list[str] = Field(default_factory=list, max_length=50)
    masks: list[NormalizedBox] = Field(default_factory=list, max_length=32)
    compare: VisualCompareRequest | None = None
    idempotency_key: str | None = Field(default=None, min_length=1, max_length=200)

    @field_validator("masks")
    @classmethod
    def _normalized(cls, value: list[NormalizedBox]) -> list[NormalizedBox]:
        return [normalized_box(box) for box in value]


class OverlayOut(LenientModel):
    """Rendered overlays (``Overlay.artifact_id`` serves each PNG) and the differences they show."""

    case_id: str
    overlays: list[Overlay] = Field(default_factory=list)
    differences: list[VisualDifference] = Field(default_factory=list)
    notes: list[str] = Field(default_factory=list)


# ------------------------------------------------------------------------------ data governance (FP-32, FT-23)
class MaskedFieldOut(LenientModel):
    table: str
    column: str
    level: FieldLevel
    values_masked: int = Field(default=0, ge=0)


class MaskedArtifactViewOut(LenientModel):
    """``GET /artifacts/{id}/masked-view``: a JSON dataset/evidence artifact as the caller's role may see it.

    Field values classified above the role's ``max_visible_level`` are masked (never hashed); ``secret`` values
    are always masked. Callers without ``artifact:restricted-read`` see only ``public`` fields of restricted
    artifacts.
    """

    artifact_id: str
    project_id: str
    role: Role | None = None
    max_visible_level: FieldLevel
    mask: Literal["redact", "type_only", "drop"]
    content: Any = None
    masked_fields: list[MaskedFieldOut] = Field(default_factory=list)
    truncated: bool = False
    notes: list[str] = Field(default_factory=list)


class RetentionRunCreate(StrictModel):
    dry_run: bool = Field(default=False, description="Report what would be deleted without deleting anything")


class RetentionRunOut(LenientModel):
    """Result of one execution of the retention policy for a project (§9.3, FP-32)."""

    project_id: str
    dry_run: bool
    started_at: datetime
    finished_at: datetime
    artifacts_deleted: int = Field(default=0, ge=0)
    artifacts_kept_in_use: int = Field(default=0, ge=0, description="Due artifacts still used by live runs")
    bytes_removed: int = Field(default=0, ge=0)
    metadata_rows_pruned: dict[str, int] = Field(default_factory=dict)
    cutoffs: dict[str, datetime] = Field(default_factory=dict)
    remaining_due: int = Field(default=0, ge=0, description="Due artifacts left for the next run (batch limit)")
    audit_event_id: str | None = None


class DeletionManifest(LenientModel):
    """What a structured case/project deletion removed, per store (§9.3, T-25). Recorded in the audit chain."""

    scope: Literal["case", "project"]
    subject_id: str
    done: bool
    stores: dict[str, int] = Field(default_factory=dict, description="Rows/objects removed per store")
    bytes_removed: int = Field(default=0, ge=0)
    revoked_tokens: int = Field(default=0, ge=0)
    pending_reason: str | None = None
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
    pending_approval_type: ApprovalType | None = Field(
        default=None, description="Type of pending_approval_id while WAITING_APPROVAL (added in 0.11)"
    )
    llm_calls: int | None = Field(
        default=None, ge=0, description="Model calls the campaign made; null = not counted (added in 0.11)"
    )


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
    reproduction_run_id: str | None = Field(
        default=None, description="Latest reproduction run of case_id started for this finding (added in 0.11)"
    )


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
    plan_id: str | None = Field(default=None, description="Test plan of the reproduction run (added in 0.11)")
    finding: FindingOut | None = Field(default=None, description="The finding after the hand-off (added in 0.11)")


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
    approval_id: str | None = Field(
        default=None, description="APPROVE_INVARIANT approval of this version, if one was opened (added in 0.11)"
    )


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
