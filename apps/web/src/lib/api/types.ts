// SPDX-License-Identifier: Apache-2.0
/**
 * Public API types for the UI: the DTOs generated from /schemas/api (contracts 0.11) plus runtime
 * lists of their enum values, so the UI can iterate options and the i18n tests can check labels.
 * Nothing here redefines a contract shape; `Page<T>` only narrows the generated `Page.items`.
 */
export * from "@/lib/api/types.gen";

import type {
  ApprovalStatus,
  ApprovalType,
  ArtifactRole,
  ArtifactStatus,
  CampaignStatus,
  DataClassification,
  DelayScenario,
  ExperimentCreate,
  ExperimentVariantResult,
  FaultProfile,
  FindingReproduceOut,
  FindingStatus,
  FixProposalOut,
  IntegrationPublishRequest,
  InvariantReviewStatus,
  OracleOutcome,
  Page as GeneratedPage,
  RunEventType,
  RunKind,
  RunStatus,
  Stage,
  Verdict,
  VisualTimelineOut,
} from "@/lib/api/types.gen";

/** Cursor page (`schemas/api/Page.json`): `items` holds the DTO the route names, `next_cursor` is opaque. */
export interface Page<T> extends Omit<GeneratedPage, "items"> {
  items: T[];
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
  "version_variant",
];
export type BrowserEngine = NonNullable<ExperimentCreate["browsers"]>[number];
export const BROWSER_ENGINES: readonly BrowserEngine[] = ["chromium", "firefox", "webkit"];

/** Arm kinds of `ExperimentVariantResult` (FP-07, BD-13: arms are judged separately, never pooled). */
export type VariantArmKind = NonNullable<ExperimentVariantResult["kind"]>;
export const VARIANT_ARM_KINDS: readonly VariantArmKind[] = ["baseline", "browser", "revision", "variant"];

// ------------------------------------------------------------------------------------------ fault profiles (FP-14)
export type FaultScenario = FaultProfile["scenarios"][number];
export type FaultScenarioKind = NonNullable<FaultScenario["kind"]>;
export const FAULT_SCENARIO_KINDS: readonly FaultScenarioKind[] = ["delay", "failure", "retry", "duplicate", "reorder"];
export type HttpMethod = NonNullable<DelayScenario["methods"]>[number];
export const HTTP_METHODS: readonly HttpMethod[] = ["GET", "HEAD", "OPTIONS", "POST", "PUT", "PATCH", "DELETE"];
export type FailureMode = "reset" | "http_503" | "timeout";
export const FAILURE_MODES: readonly FailureMode[] = ["reset", "http_503", "timeout"];
export type FaultProtocol = NonNullable<FaultProfile["protocol"]>;
export const FAULT_PROTOCOLS: readonly FaultProtocol[] = ["http", "tcp"];
export type FaultDirection = NonNullable<FaultProfile["direction"]>;
export const FAULT_DIRECTIONS: readonly FaultDirection[] = ["outbound", "inbound"];

// ------------------------------------------------------------------------------------------ visual lab (FP-09)
export type VisualTimelineStatus = VisualTimelineOut["status"];
export const VISUAL_TIMELINE_STATUSES: readonly VisualTimelineStatus[] = ["NOT_BUILT", "PENDING", "READY", "FAILED"];

/** `FindingReproduceOut.status` is an open string in the contract; these are the documented values. */
export const HANDOFF_STATUSES = ["QUEUED", "WAITING_APPROVAL", "DEDUPLICATED"] as const satisfies readonly NonNullable<FindingReproduceOut["status"]>[];
export type HandoffStatus = (typeof HANDOFF_STATUSES)[number];

// ------------------------------------------------------------------------------------------ fix proposals
export type FixProposalStatus = FixProposalOut["status"];
export const FIX_PROPOSAL_STATUSES: readonly FixProposalStatus[] = ["PENDING", "PROPOSED", "NEEDS_INPUT", "REJECTED", "FAILED"];

// ------------------------------------------------------------------------------------------ integrations
/** Providers known to `bugclone_integrations.get_integration` (unknown names answer 404). */
export const INTEGRATION_PROVIDERS = ["github", "gitlab", "jira", "linear", "slack", "sentry", "jaeger", "tempo", "otlp"] as const;
export type IntegrationProvider = (typeof INTEGRATION_PROVIDERS)[number];

/** Secret references only (`env:NAME`, `file:path`, `keyring:name`); pasted secrets are rejected by the API. */
export const SECRET_REF_PATTERN = /^(env|file|keyring):\S+$/;

/** `PublishableTarget` of the domain (discriminated by `kind`). */
export type PublishTarget = IntegrationPublishRequest["target"];

/**
 * Publication states apps/api `services/integrations.py` stores (`PublicationOut.status` is an open
 * string; unknown values render verbatim).
 */
export const PUBLICATION_STATUSES = ["AWAITING_APPROVAL", "QUEUED", "PUBLISHED", "FAILED", "REJECTED", "EXPIRED"] as const;
