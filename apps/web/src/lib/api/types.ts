/**
 * Public API types for the UI: the generated DTOs plus a few local contracts that are not (yet)
 * exported to /schemas/api. Every local type is listed under "Contract gaps" in the README.
 */
export * from "@/lib/api/types.gen";

import type {
  AdapterOut,
  ApprovalStatus,
  ApprovalType,
  ArtifactRole,
  ArtifactStatus,
  CampaignStatus,
  CapabilityReport,
  DataClassification,
  ExperimentCreate,
  FindingStatus,
  FixProposalOut,
  InvariantReviewStatus,
  OracleOutcome,
  RunEventType,
  RunKind,
  RunStatus,
  Stage,
  Verdict,
} from "@/lib/api/types.gen";

/** Cursor page (`bugclone_domain.models.api.Page[T]`; generic, therefore not exported as a schema). */
export interface Page<T> {
  items: T[];
  next_cursor?: string | null;
}

/** `bugclone_domain.enums.ErrorCode` (contract gap: ErrorEnvelope is not exported to schemas/api). */
export type ErrorCode =
  | "INVALID_REQUEST"
  | "UNAUTHENTICATED"
  | "FORBIDDEN"
  | "POLICY_DENIED"
  | "NOT_FOUND"
  | "CONFLICT"
  | "IDEMPOTENCY_CONFLICT"
  | "VERSION_CONFLICT"
  | "PAYLOAD_TOO_LARGE"
  | "VALIDATION_FAILED"
  | "UNSUPPORTED_MEDIA"
  | "QUOTA_EXCEEDED"
  | "BACKEND_UNAVAILABLE"
  | "APPROVAL_REQUIRED"
  | "APPROVAL_EXPIRED"
  | "APPROVAL_SCOPE_MISMATCH"
  | "UNSUPPORTED_CONSTRAINT"
  | "UNSUPPORTED_PROFILE"
  | "BUDGET_EXHAUSTED"
  | "DEPENDENCY_MISMATCH"
  | "INTEGRITY_ERROR"
  | "ENGINE_ERROR"
  | "SCHEMA_MISMATCH"
  | "INTERNAL";

/** `bugclone_domain.errors.ErrorEnvelope`. */
export interface ErrorEnvelope {
  error: {
    code: ErrorCode;
    message: string;
    request_id?: string | null;
    details?: Record<string, unknown>;
  };
}

/** `bugclone_domain.models.approvals.ApprovalDecision` (request body of POST /approvals/{id}/decide). */
export interface ApprovalDecision {
  decision: "approve" | "reject";
  reviewed_scope_hash: string;
  comment?: string | null;
}

/** Every enum value is re-exported as a runtime list so the UI can iterate options. */
export const RUN_STATUSES: readonly RunStatus[] = [
  "DRAFT",
  "QUEUED",
  "INGESTING",
  "PLANNING",
  "WAITING_APPROVAL",
  "WAITING_INPUT",
  "PROVISIONING",
  "BASELINE",
  "SEARCHING",
  "VERIFYING",
  "PACKAGING",
  "RETRYING",
  "CANCELLING",
  "COMPLETED",
  "CANCELLED",
  "FAILED",
  "BUDGET_EXHAUSTED",
  "POLICY_DENIED",
];

export const RUN_TERMINAL_STATUSES: ReadonlySet<RunStatus> = new Set<RunStatus>([
  "COMPLETED",
  "CANCELLED",
  "FAILED",
  "BUDGET_EXHAUSTED",
  "POLICY_DENIED",
]);

export const RUN_EVENT_TYPES: readonly RunEventType[] = [
  "stage_started",
  "stage_progress",
  "status_changed",
  "approval_required",
  "input_required",
  "candidate_evaluated",
  "artifact_ready",
  "oracle_completed",
  "run_terminal",
];

export const VERDICTS: readonly Verdict[] = [
  "NO_REPRODUCTION",
  "HYPOTHESIS_ONLY",
  "NEEDS_INPUT",
  "CANDIDATE",
  "SYMPTOM_REPRODUCED",
  "VERIFIED_REPRODUCTION",
  "FLAKY",
  "INCONCLUSIVE",
  "NOT_EVALUATED",
];

export const STAGES: readonly Stage[] = [
  "ingest",
  "sanitize",
  "plan",
  "approve",
  "provision",
  "baseline",
  "reduce",
  "synthesize",
  "verify",
  "package",
  "cleanup",
  "replay",
  "fix_compare",
  "explore",
  "triage",
];

export const ORACLE_OUTCOMES: readonly OracleOutcome[] = [
  "MATCHED_FAILURE",
  "DIFFERENT_FAILURE",
  "PASS",
  "INCONCLUSIVE",
  "INFRA_ERROR",
  "TIMEOUT",
  "CANCELLED",
  "POLICY_DENIED",
];

export const APPROVAL_TYPES: readonly ApprovalType[] = [
  "FETCH_PRIVATE_REPO",
  "USE_REFERENCE_DATA",
  "ENABLE_DEPENDENCY_EGRESS",
  "SEND_SANITIZED_TO_PROVIDER",
  "RUN_CUSTOM_HOOK",
  "ALLOW_TARGET_EXTERNAL_SANDBOX",
  "EXPORT_PRIVATE_CODE",
  "PUBLISH_ISSUE",
  "CHANGE_ISOLATION_PROFILE",
  "DELETE_PROJECT",
  "LAUNCH_PLAN",
  "EXPORT_CAPSULE",
  "DELETE_CASE",
  "START_DISCOVERY",
  "APPROVE_INVARIANT",
  "INSTALL_ADAPTER",
  "CREATE_PULL_REQUEST",
];

export const RUN_KINDS: readonly RunKind[] = ["reproduce", "replay", "verify_fix", "experiment", "discovery_verify"];

export const APPROVAL_STATUSES: readonly ApprovalStatus[] = [
  "PENDING",
  "APPROVED",
  "REJECTED",
  "EXPIRED",
  "CONSUMED",
  "SUPERSEDED",
];

export const ARTIFACT_ROLES: readonly ArtifactRole[] = [
  "screenshot",
  "reference_screenshot",
  "video",
  "report_text",
  "pdf",
  "har",
  "log",
  "otel_trace",
  "playwright_trace",
  "sentry_event",
  "jaeger_trace",
  "evidence_bundle",
  "openapi",
  "schema_dump",
  "reference_dataset",
  "fixture",
  "source_snapshot",
  "patch",
  "spec",
  "receipt",
  "report",
  "capsule",
  "other",
  "dom_snapshot",
  "network_log",
];

export const ARTIFACT_STATUSES: readonly ArtifactStatus[] = [
  "QUARANTINED",
  "VALIDATED",
  "REJECTED",
  "PUBLISHED",
  "REVOKED",
  "DELETED",
];

export const DATA_CLASSIFICATIONS: readonly DataClassification[] = [
  "PUBLIC_FIXTURE",
  "PROJECT_SANITIZED",
  "PROJECT_RESTRICTED",
  "SECRET_REF",
];

export const CAMPAIGN_STATUSES: readonly CampaignStatus[] = [
  "DRAFT",
  "VALIDATING",
  "WAITING_APPROVAL",
  "QUEUED",
  "PROVISIONING",
  "EXPLORING",
  "TRIAGING",
  "VERIFYING",
  "COMPLETED",
  "WAITING_INPUT",
  "PAUSED",
  "CANCELLING",
  "CANCELLED",
  "FAILED",
  "BUDGET_EXHAUSTED",
  "POLICY_DENIED",
];

export const FINDING_STATUSES: readonly FindingStatus[] = [
  "OBSERVATION",
  "NEEDS_ORACLE_REVIEW",
  "CANDIDATE",
  "VERIFIED_DEFECT",
  "DUPLICATE",
  "EXPECTED_BEHAVIOR",
  "INFRA_ERROR",
  "FLAKY",
  "INCONCLUSIVE",
  "DISMISSED",
];

export const INVARIANT_REVIEW_STATUSES: readonly InvariantReviewStatus[] = ["PROPOSED", "APPROVED", "REJECTED", "SUPERSEDED"];

// ------------------------------------------------------------------------------------------ experiments
export type ExperimentKind = ExperimentCreate["kind"];
export const EXPERIMENT_KINDS: readonly ExperimentKind[] = [
  "flaky_repeat",
  "fault_injection",
  "cross_browser",
  "event_order",
  "differential",
];
export type BrowserEngine = NonNullable<ExperimentCreate["browsers"]>[number];
export const BROWSER_ENGINES: readonly BrowserEngine[] = ["chromium", "firefox", "webkit"];

// ------------------------------------------------------------------------------------------ fix proposals
/**
 * `GET/POST /cases/{id}/fix-proposals` answer `FixProposalRecordOut` (apps/api): the domain
 * `FixProposalOut` plus the queue states PENDING/FAILED and a few metadata fields (contract gap).
 */
export type FixProposalStatus = "PENDING" | "PROPOSED" | "NEEDS_INPUT" | "REJECTED" | "FAILED";
export const FIX_PROPOSAL_STATUSES: readonly FixProposalStatus[] = ["PENDING", "PROPOSED", "NEEDS_INPUT", "REJECTED", "FAILED"];

export interface FixProposalRecord extends Omit<FixProposalOut, "status"> {
  /** Unknown future values are rendered verbatim. */
  status: FixProposalStatus | (string & {});
  files_artifact_id?: string | null;
  max_context_files?: number;
  created_at?: string | null;
  finished_at?: string | null;
}

/** `POST /fix-proposals/{id}/pull-request` body (apps/api `PullRequestCreate`, contract gap). */
export interface PullRequestCreate {
  repo: string;
  base: string;
  head_branch: string;
  title?: string | null;
  idempotency_key: string;
}

// ------------------------------------------------------------------------------------------ integrations
/** Providers known to `bugclone_integrations.get_integration` (unknown names answer 404). */
export const INTEGRATION_PROVIDERS = ["github", "gitlab", "jira", "linear", "slack", "sentry", "jaeger", "tempo", "otlp"] as const;
export type IntegrationProvider = (typeof INTEGRATION_PROVIDERS)[number];

/** Secret references only (`env:NAME`, `file:path`, `keyring:name`); pasted secrets are rejected by the API. */
export const SECRET_REF_PATTERN = /^(env|file|keyring):\S+$/;

export interface IssueCommentTarget {
  kind: "issue_comment";
  provider: "github" | "gitlab" | "jira" | "linear";
  container?: string | null;
  item: string;
}
export interface CheckRunTarget {
  kind: "check_run";
  provider: "github";
  repo: string;
  head_sha: string;
  name?: string;
  conclusion?: "success" | "failure" | "neutral" | "action_required" | "skipped";
  details_url?: string | null;
}
export interface ChatMessageTarget {
  kind: "chat_message";
  provider: "slack";
  channel?: string | null;
}
export type PublishTarget = IssueCommentTarget | CheckRunTarget | ChatMessageTarget;

/** `POST /projects/{id}/integrations/{provider}/publish` (apps/api `IntegrationPublishRequest`, contract gap). */
export interface IntegrationPublishRequest {
  run_id: string;
  target: PublishTarget;
  capsule_id?: string | null;
  idempotency_key: string;
}

/** Publication states of apps/api `services/integrations.py` (unknown values render verbatim). */
export const PUBLICATION_STATUSES = ["AWAITING_APPROVAL", "QUEUED", "PUBLISHED", "FAILED", "REJECTED", "EXPIRED"] as const;

/** An outbound publication (apps/api `PublicationOut`, contract gap). */
export interface PublicationOut {
  id: string;
  project_id: string;
  provider: string;
  kind: string;
  destination: string;
  status: string;
  approval_id?: string | null;
  spec_hash: string;
  case_id?: string | null;
  run_id?: string | null;
  subject_ref?: string | null;
  receipt?: Record<string, unknown> | null;
  error?: string | null;
  created_at: string;
  published_at?: string | null;
}

// ------------------------------------------------------------------------------------------ adapters
/** `POST /adapters/validate` answer: `AdapterOut` plus the trust evidence (apps/api, contract gap). */
export interface AdapterValidationOut extends AdapterOut {
  distribution?: string | null;
  distribution_version?: string | null;
  trust_verdict?: string | null;
  trust_reason?: string | null;
  approval_id?: string | null;
  problems?: string[];
  reports?: CapabilityReport[];
}
