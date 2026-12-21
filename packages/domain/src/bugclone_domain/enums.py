# SPDX-License-Identifier: Apache-2.0
"""Stable enumerations shared by every BugClone component (spec §3.1, §6, §7, §9.4, §10, §21)."""

from __future__ import annotations

from enum import IntEnum, StrEnum


# ---------------------------------------------------------------- principals & access (§3.1, §10.4)
class Role(StrEnum):
    OWNER = "owner"
    DEVELOPER = "developer"
    REVIEWER = "reviewer"
    OPERATOR = "operator"
    AGENT = "agent"


class PrincipalKind(StrEnum):
    USER = "user"
    SERVICE = "service"


class Scope(StrEnum):
    CASE_READ = "case:read"
    CASE_WRITE = "case:write"
    RUN_READ = "run:read"
    RUN_WRITE = "run:write"
    ARTIFACT_READ = "artifact:read"
    ARTIFACT_WRITE = "artifact:write"
    ARTIFACT_RESTRICTED_READ = "artifact:restricted-read"
    EXPORT_REQUEST = "export:request"
    INTEGRATION_REQUEST = "integration:request"
    DISCOVERY_READ = "discovery:read"
    DISCOVERY_WRITE = "discovery:write"
    APPROVAL_DECIDE = "approval:decide"
    AUDIT_READ = "audit:read"
    PROJECT_ADMIN = "project:admin"
    WORKERS_ADMIN = "workers:admin"


# ---------------------------------------------------------------- artifacts & privacy (§6.1, §9.3)
class DataClassification(StrEnum):
    PUBLIC_FIXTURE = "PUBLIC_FIXTURE"
    PROJECT_SANITIZED = "PROJECT_SANITIZED"
    PROJECT_RESTRICTED = "PROJECT_RESTRICTED"
    SECRET_REF = "SECRET_REF"


class ArtifactStatus(StrEnum):
    QUARANTINED = "QUARANTINED"
    VALIDATED = "VALIDATED"
    REJECTED = "REJECTED"
    PUBLISHED = "PUBLISHED"
    REVOKED = "REVOKED"
    DELETED = "DELETED"


class ArtifactRole(StrEnum):
    SCREENSHOT = "screenshot"
    REFERENCE_SCREENSHOT = "reference_screenshot"
    VIDEO = "video"
    REPORT_TEXT = "report_text"
    PDF = "pdf"
    HAR = "har"
    LOG = "log"
    OTEL_TRACE = "otel_trace"
    PLAYWRIGHT_TRACE = "playwright_trace"
    SENTRY_EVENT = "sentry_event"
    JAEGER_TRACE = "jaeger_trace"
    EVIDENCE_BUNDLE = "evidence_bundle"
    OPENAPI = "openapi"
    SCHEMA_DUMP = "schema_dump"
    REFERENCE_DATASET = "reference_dataset"
    FIXTURE = "fixture"
    SOURCE_SNAPSHOT = "source_snapshot"
    PATCH = "patch"
    SPEC = "spec"
    RECEIPT = "receipt"
    REPORT = "report"
    CAPSULE = "capsule"
    OTHER = "other"
    # Added in 0.9 (wave 2): capture-extension DOM snapshots and recorded request summaries.
    DOM_SNAPSHOT = "dom_snapshot"
    NETWORK_LOG = "network_log"


class ExportGate(StrEnum):
    PASSED = "PASSED"
    BLOCKED = "BLOCKED"
    NEEDS_REVIEW = "NEEDS_REVIEW"
    NOT_RUN = "NOT_RUN"


class FieldLevel(StrEnum):
    """Classification of one dataset column / evidence field (FP-32, FT-23), least to most sensitive.

    ``secret`` values are never shown in a masked view, whatever the role.
    """

    PUBLIC = "public"
    INTERNAL = "internal"
    SENSITIVE = "sensitive"
    SECRET = "secret"

    @property
    def rank(self) -> int:
        return _FIELD_LEVEL_RANK[self]


_FIELD_LEVEL_RANK: dict[FieldLevel, int] = {
    FieldLevel.PUBLIC: 0,
    FieldLevel.INTERNAL: 1,
    FieldLevel.SENSITIVE: 2,
    FieldLevel.SECRET: 3,
}


class FindingKind(StrEnum):
    """Privacy detector finding kinds (§9.3)."""

    API_KEY = "api_key"
    PASSWORD = "password"
    TOKEN = "token"
    PRIVATE_KEY = "private_key"
    CONNECTION_STRING = "connection_string"
    COOKIE = "cookie"
    AUTH_HEADER = "authorization_header"
    EMAIL = "email"
    PHONE = "phone"
    CARD_NUMBER = "card_number"
    IP_ADDRESS = "ip_address"
    CANARY = "canary"
    SENSITIVE_OVERLAP = "sensitive_overlap"
    HIGH_ENTROPY = "high_entropy"
    PERSON_NAME = "person_name"
    # Added in 0.9 (wave 2): financial account numbers (IBAN, bank account) and government identifiers.
    BANK_ACCOUNT = "bank_account"
    NATIONAL_ID = "national_id"


# ---------------------------------------------------------------- projects / sources / cases
class ProjectStatus(StrEnum):
    ACTIVE = "ACTIVE"
    DELETING = "DELETING"
    DELETED = "DELETED"


class RunProfile(StrEnum):
    LOCAL_TRUSTED = "local_trusted"
    HARDENED = "hardened"
    CLUSTER = "cluster"


class SourceKind(StrEnum):
    GIT_REVISION = "git_revision"
    WORKSPACE_SNAPSHOT = "workspace_snapshot"
    GITHUB = "github"
    GITLAB = "gitlab"


class CaseCategory(StrEnum):
    UI = "ui"
    API = "api"
    DATA = "data"
    UI_API_DATA = "ui_api_data"
    VISUAL = "visual"
    EVENT = "event"
    NATIVE = "native"


class CaseState(StrEnum):
    DRAFT = "DRAFT"
    NEEDS_INPUT = "NEEDS_INPUT"
    READY = "READY"
    IN_PROGRESS = "IN_PROGRESS"
    CLOSED = "CLOSED"
    DELETING = "DELETING"
    DELETED = "DELETED"


class DataMode(StrEnum):
    SYNTHETIC_ONLY = "synthetic_only"
    APPROVED_REFERENCE_REDUCTION = "approved_reference_reduction"


class FactKind(StrEnum):
    OBSERVED = "OBSERVED"
    REPORTED = "REPORTED"
    INFERRED = "INFERRED"
    MISSING = "MISSING"
    CONFLICT = "CONFLICT"


class ConfidenceClass(StrEnum):
    CONFIRMED = "CONFIRMED"
    LIKELY = "LIKELY"
    UNCERTAIN = "UNCERTAIN"


class HypothesisState(StrEnum):
    HYPOTHESIS = "HYPOTHESIS"
    SUPPORTED = "SUPPORTED"
    REFUTED = "REFUTED"
    UNKNOWN = "UNKNOWN"


# ---------------------------------------------------------------- runs & verdicts (§7.1)
class RunKind(StrEnum):
    REPRODUCE = "reproduce"
    REPLAY = "replay"
    VERIFY_FIX = "verify_fix"
    EXPERIMENT = "experiment"
    DISCOVERY_VERIFY = "discovery_verify"


class RunStatus(StrEnum):
    DRAFT = "DRAFT"
    QUEUED = "QUEUED"
    INGESTING = "INGESTING"
    PLANNING = "PLANNING"
    WAITING_APPROVAL = "WAITING_APPROVAL"
    WAITING_INPUT = "WAITING_INPUT"
    PROVISIONING = "PROVISIONING"
    BASELINE = "BASELINE"
    SEARCHING = "SEARCHING"
    VERIFYING = "VERIFYING"
    PACKAGING = "PACKAGING"
    RETRYING = "RETRYING"
    CANCELLING = "CANCELLING"
    COMPLETED = "COMPLETED"
    CANCELLED = "CANCELLED"
    FAILED = "FAILED"
    BUDGET_EXHAUSTED = "BUDGET_EXHAUSTED"
    POLICY_DENIED = "POLICY_DENIED"


class Verdict(StrEnum):
    NO_REPRODUCTION = "NO_REPRODUCTION"
    HYPOTHESIS_ONLY = "HYPOTHESIS_ONLY"
    NEEDS_INPUT = "NEEDS_INPUT"
    CANDIDATE = "CANDIDATE"
    SYMPTOM_REPRODUCED = "SYMPTOM_REPRODUCED"
    VERIFIED_REPRODUCTION = "VERIFIED_REPRODUCTION"
    FLAKY = "FLAKY"
    INCONCLUSIVE = "INCONCLUSIVE"
    NOT_EVALUATED = "NOT_EVALUATED"


class RootCauseAssessment(StrEnum):
    UNKNOWN = "UNKNOWN"
    HYPOTHESIS = "HYPOTHESIS"
    SUPPORTED_BY_EXPERIMENT = "SUPPORTED_BY_EXPERIMENT"


class FixVerdict(StrEnum):
    NOT_TESTED = "NOT_TESTED"
    VERIFIED_ON_PATCH = "VERIFIED_ON_PATCH"
    REGRESSION_FOUND = "REGRESSION_FOUND"
    INCONCLUSIVE = "INCONCLUSIVE"


class OracleOutcome(StrEnum):
    MATCHED_FAILURE = "MATCHED_FAILURE"
    DIFFERENT_FAILURE = "DIFFERENT_FAILURE"
    PASS = "PASS"
    INCONCLUSIVE = "INCONCLUSIVE"
    INFRA_ERROR = "INFRA_ERROR"
    TIMEOUT = "TIMEOUT"
    CANCELLED = "CANCELLED"
    POLICY_DENIED = "POLICY_DENIED"


class Stage(StrEnum):
    INGEST = "ingest"
    SANITIZE = "sanitize"
    PLAN = "plan"
    APPROVE = "approve"
    PROVISION = "provision"
    BASELINE = "baseline"
    REDUCE = "reduce"
    SYNTHESIZE = "synthesize"
    VERIFY = "verify"
    PACKAGE = "package"
    CLEANUP = "cleanup"
    REPLAY = "replay"
    FIX_COMPARE = "fix_compare"
    EXPLORE = "explore"
    TRIAGE = "triage"


class RunEventType(StrEnum):
    """SSE event types (§10.1)."""

    STAGE_STARTED = "stage_started"
    STAGE_PROGRESS = "stage_progress"
    STATUS_CHANGED = "status_changed"
    APPROVAL_REQUIRED = "approval_required"
    INPUT_REQUIRED = "input_required"
    CANDIDATE_EVALUATED = "candidate_evaluated"
    ARTIFACT_READY = "artifact_ready"
    ORACLE_COMPLETED = "oracle_completed"
    RUN_TERMINAL = "run_terminal"


class ActivityState(StrEnum):
    PENDING = "PENDING"
    RUNNING = "RUNNING"
    SUCCEEDED = "SUCCEEDED"
    FAILED = "FAILED"
    CANCELLED = "CANCELLED"


class SandboxState(StrEnum):
    PROVISIONING = "PROVISIONING"
    READY = "READY"
    UNHEALTHY = "UNHEALTHY"
    CLEANING = "CLEANING"
    CLEANED = "CLEANED"
    CLEANUP_FAILED = "CLEANUP_FAILED"


# ---------------------------------------------------------------- approvals (§9.4)
class ApprovalType(StrEnum):
    FETCH_PRIVATE_REPO = "FETCH_PRIVATE_REPO"
    USE_REFERENCE_DATA = "USE_REFERENCE_DATA"
    ENABLE_DEPENDENCY_EGRESS = "ENABLE_DEPENDENCY_EGRESS"
    SEND_SANITIZED_TO_PROVIDER = "SEND_SANITIZED_TO_PROVIDER"
    RUN_CUSTOM_HOOK = "RUN_CUSTOM_HOOK"
    ALLOW_TARGET_EXTERNAL_SANDBOX = "ALLOW_TARGET_EXTERNAL_SANDBOX"
    EXPORT_PRIVATE_CODE = "EXPORT_PRIVATE_CODE"
    PUBLISH_ISSUE = "PUBLISH_ISSUE"
    CHANGE_ISOLATION_PROFILE = "CHANGE_ISOLATION_PROFILE"
    DELETE_PROJECT = "DELETE_PROJECT"
    # Additional typed approvals used by BugClone workflows
    LAUNCH_PLAN = "LAUNCH_PLAN"
    EXPORT_CAPSULE = "EXPORT_CAPSULE"
    DELETE_CASE = "DELETE_CASE"
    START_DISCOVERY = "START_DISCOVERY"
    APPROVE_INVARIANT = "APPROVE_INVARIANT"
    INSTALL_ADAPTER = "INSTALL_ADAPTER"
    CREATE_PULL_REQUEST = "CREATE_PULL_REQUEST"
    # Integration approvals (§19.4, FP-21): check runs / commit statuses, chat messages and downloads of
    # tracker attachments are separate effects, so they get their own typed approvals.
    PUBLISH_CHECK_RUN = "PUBLISH_CHECK_RUN"
    PUBLISH_CHAT = "PUBLISH_CHAT"
    FETCH_ATTACHMENT = "FETCH_ATTACHMENT"
    # Data governance (FP-32, FT-23): downloads of artifacts whose classification the project's data policy
    # lists in ``download_approval_classifications``.
    DOWNLOAD_ARTIFACT = "DOWNLOAD_ARTIFACT"


class ApprovalStatus(StrEnum):
    PENDING = "PENDING"
    APPROVED = "APPROVED"
    REJECTED = "REJECTED"
    EXPIRED = "EXPIRED"
    CONSUMED = "CONSUMED"
    SUPERSEDED = "SUPERSEDED"


# ---------------------------------------------------------------- capsules (§11)
class CapsuleVariant(StrEnum):
    SOURCE_INCLUDED = "SOURCE_INCLUDED"
    SOURCE_REFERENCE = "SOURCE_REFERENCE"


class CapsuleVerificationState(StrEnum):
    VERIFIED = "VERIFIED"
    QUALIFIED = "QUALIFIED"
    BLOCKED = "BLOCKED"
    PENDING = "PENDING"


# ---------------------------------------------------------------- discovery (§21)
class CampaignStatus(StrEnum):
    DRAFT = "DRAFT"
    VALIDATING = "VALIDATING"
    WAITING_APPROVAL = "WAITING_APPROVAL"
    QUEUED = "QUEUED"
    PROVISIONING = "PROVISIONING"
    EXPLORING = "EXPLORING"
    TRIAGING = "TRIAGING"
    VERIFYING = "VERIFYING"
    COMPLETED = "COMPLETED"
    WAITING_INPUT = "WAITING_INPUT"
    PAUSED = "PAUSED"
    CANCELLING = "CANCELLING"
    CANCELLED = "CANCELLED"
    FAILED = "FAILED"
    BUDGET_EXHAUSTED = "BUDGET_EXHAUSTED"
    POLICY_DENIED = "POLICY_DENIED"


class FindingStatus(StrEnum):
    OBSERVATION = "OBSERVATION"
    NEEDS_ORACLE_REVIEW = "NEEDS_ORACLE_REVIEW"
    CANDIDATE = "CANDIDATE"
    VERIFIED_DEFECT = "VERIFIED_DEFECT"
    DUPLICATE = "DUPLICATE"
    EXPECTED_BEHAVIOR = "EXPECTED_BEHAVIOR"
    INFRA_ERROR = "INFRA_ERROR"
    FLAKY = "FLAKY"
    INCONCLUSIVE = "INCONCLUSIVE"
    DISMISSED = "DISMISSED"


class InvariantProvenance(StrEnum):
    USER_APPROVED = "USER_APPROVED"
    VERSIONED_CONTRACT = "VERSIONED_CONTRACT"
    EXISTING_TEST = "EXISTING_TEST"
    AI_PROPOSED = "AI_PROPOSED"


class InvariantReviewStatus(StrEnum):
    PROPOSED = "PROPOSED"
    APPROVED = "APPROVED"
    REJECTED = "REJECTED"
    SUPERSEDED = "SUPERSEDED"


class DiscoveryStrategy(StrEnum):
    MODEL_BASED = "model_based"
    BOUNDARY_VALUES = "boundary_values"
    COVERAGE_GUIDED = "coverage_guided"
    PROPERTY_BASED = "property_based"
    FUNCTIONAL_FUZZ = "functional_fuzz"
    MULTI_ACTOR = "multi_actor"
    ASYNC_FAULT = "async_fault"
    DIFFERENTIAL = "differential"
    METAMORPHIC = "metamorphic"
    AI_GUIDED = "ai_guided"


class DiscoveryCapability(StrEnum):
    UI_ACTIONS = "ui_actions"
    REST_CONTRACT = "rest_contract"
    STORE_OBSERVATION = "store_observation"
    EVENT_SCENARIOS = "event_scenarios"
    FAULT_SCENARIOS = "fault_scenarios"
    DEVICE_ACTIONS = "device_actions"


class ActionKind(StrEnum):
    NAVIGATE = "navigate"
    CLICK = "click"
    FILL = "fill"
    SELECT = "select"
    SUBMIT = "submit"
    REST = "rest"
    OBSERVE = "observe"
    EVENT = "event"
    FAULT = "fault"
    RESET = "reset"


# ---------------------------------------------------------------- errors (§10.1, §15.2, §8.4)
class ErrorCode(StrEnum):
    INVALID_REQUEST = "INVALID_REQUEST"
    UNAUTHENTICATED = "UNAUTHENTICATED"
    FORBIDDEN = "FORBIDDEN"
    POLICY_DENIED = "POLICY_DENIED"
    NOT_FOUND = "NOT_FOUND"
    CONFLICT = "CONFLICT"
    IDEMPOTENCY_CONFLICT = "IDEMPOTENCY_CONFLICT"
    VERSION_CONFLICT = "VERSION_CONFLICT"
    PAYLOAD_TOO_LARGE = "PAYLOAD_TOO_LARGE"
    VALIDATION_FAILED = "VALIDATION_FAILED"
    UNSUPPORTED_MEDIA = "UNSUPPORTED_MEDIA"
    QUOTA_EXCEEDED = "QUOTA_EXCEEDED"
    BACKEND_UNAVAILABLE = "BACKEND_UNAVAILABLE"
    APPROVAL_REQUIRED = "APPROVAL_REQUIRED"
    APPROVAL_EXPIRED = "APPROVAL_EXPIRED"
    APPROVAL_SCOPE_MISMATCH = "APPROVAL_SCOPE_MISMATCH"
    UNSUPPORTED_CONSTRAINT = "UNSUPPORTED_CONSTRAINT"
    UNSUPPORTED_PROFILE = "UNSUPPORTED_PROFILE"
    BUDGET_EXHAUSTED = "BUDGET_EXHAUSTED"
    DEPENDENCY_MISMATCH = "DEPENDENCY_MISMATCH"
    INTEGRITY_ERROR = "INTEGRITY_ERROR"
    ENGINE_ERROR = "ENGINE_ERROR"
    SCHEMA_MISMATCH = "SCHEMA_MISMATCH"
    INTERNAL = "INTERNAL"


class EngineErrorCode(StrEnum):
    SCHEMA_MISMATCH = "SCHEMA_MISMATCH"
    UNSUPPORTED_CONSTRAINT = "UNSUPPORTED_CONSTRAINT"
    BUDGET = "BUDGET"
    INVALID_INPUT = "INVALID_INPUT"
    ENGINE_ERROR = "ENGINE_ERROR"


class ModelErrorClass(StrEnum):
    UNAVAILABLE = "unavailable"
    TIMEOUT = "timeout"
    QUOTA = "quota"
    UNSUPPORTED_MEDIA = "unsupported_media"
    INVALID_SCHEMA = "invalid_schema"
    DENIED_BY_POLICY = "denied_by_policy"


class ProviderLocality(StrEnum):
    LOCAL = "local"
    REMOTE = "remote"
    MOCK = "mock"


class SupportLevel(StrEnum):
    SUPPORTED = "supported"
    EXPERIMENTAL = "experimental"
    UNSUPPORTED = "unsupported"
    BLOCKED = "blocked"


class ExitCode(IntEnum):
    """CLI exit semantics (§10.2)."""

    OK = 0
    DEFECT_REPRODUCED = 10
    PASSED_WHERE_FAILURE_EXPECTED = 11
    DIFFERENT_OR_UNKNOWN = 12
    INFRA_OR_CONFIG = 13
    DENIED = 14
    TIMEOUT_OR_CANCELLED = 15
