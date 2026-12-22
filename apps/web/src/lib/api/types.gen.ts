/* eslint-disable */
// GENERATED FILE - do not edit by hand.
// Source: schemas/api/*.json (bugclone_domain.models.api) and schemas/capsule.v1.json.
// Regenerate with: pnpm --filter @bugclone/web gen:types

/**
 * This interface was referenced by `ApiDtos`'s JSON-Schema
 * via the `definition` "SupportLevel".
 */
export type SupportLevel = "supported" | "experimental" | "unsupported" | "blocked";
/**
 * This interface was referenced by `ApiDtos`'s JSON-Schema
 * via the `definition` "ConfidenceClass".
 */
export type ConfidenceClass = "CONFIRMED" | "LIKELY" | "UNCERTAIN";
/**
 * This interface was referenced by `ApiDtos`'s JSON-Schema
 * via the `definition` "HypothesisState".
 */
export type HypothesisState = "HYPOTHESIS" | "SUPPORTED" | "REFUTED" | "UNKNOWN";
/**
 * This interface was referenced by `ApiDtos`'s JSON-Schema
 * via the `definition` "FactKind".
 */
export type FactKind = "OBSERVED" | "REPORTED" | "INFERRED" | "MISSING" | "CONFLICT";
/**
 * This interface was referenced by `ApiDtos`'s JSON-Schema
 * via the `definition` "ApprovalType".
 */
export type ApprovalType =
  | "FETCH_PRIVATE_REPO"
  | "USE_REFERENCE_DATA"
  | "ENABLE_DEPENDENCY_EGRESS"
  | "SEND_SANITIZED_TO_PROVIDER"
  | "RUN_CUSTOM_HOOK"
  | "ALLOW_TARGET_EXTERNAL_SANDBOX"
  | "EXPORT_PRIVATE_CODE"
  | "PUBLISH_ISSUE"
  | "CHANGE_ISOLATION_PROFILE"
  | "DELETE_PROJECT"
  | "LAUNCH_PLAN"
  | "EXPORT_CAPSULE"
  | "DELETE_CASE"
  | "START_DISCOVERY"
  | "APPROVE_INVARIANT"
  | "INSTALL_ADAPTER"
  | "CREATE_PULL_REQUEST"
  | "PUBLISH_CHECK_RUN"
  | "PUBLISH_CHAT"
  | "FETCH_ATTACHMENT"
  | "DOWNLOAD_ARTIFACT";
/**
 * This interface was referenced by `ApiDtos`'s JSON-Schema
 * via the `definition` "ApprovalStatus".
 */
export type ApprovalStatus =
  "PENDING" | "APPROVED" | "REJECTED" | "EXPIRED" | "CONSUMED" | "SUPERSEDED";
/**
 * This interface was referenced by `ApiDtos`'s JSON-Schema
 * via the `definition` "DataClassification".
 */
export type DataClassification =
  "PUBLIC_FIXTURE" | "PROJECT_SANITIZED" | "PROJECT_RESTRICTED" | "SECRET_REF";
/**
 * This interface was referenced by `ApiDtos`'s JSON-Schema
 * via the `definition` "ArtifactRole".
 */
export type ArtifactRole =
  | "screenshot"
  | "reference_screenshot"
  | "video"
  | "report_text"
  | "pdf"
  | "har"
  | "log"
  | "otel_trace"
  | "playwright_trace"
  | "sentry_event"
  | "jaeger_trace"
  | "evidence_bundle"
  | "openapi"
  | "schema_dump"
  | "reference_dataset"
  | "fixture"
  | "source_snapshot"
  | "patch"
  | "spec"
  | "receipt"
  | "report"
  | "capsule"
  | "other"
  | "dom_snapshot"
  | "network_log";
/**
 * This interface was referenced by `ApiDtos`'s JSON-Schema
 * via the `definition` "ExportGate".
 */
export type ExportGate = "PASSED" | "BLOCKED" | "NEEDS_REVIEW" | "NOT_RUN";
/**
 * This interface was referenced by `ApiDtos`'s JSON-Schema
 * via the `definition` "ArtifactStatus".
 */
export type ArtifactStatus =
  "QUARANTINED" | "VALIDATED" | "REJECTED" | "PUBLISHED" | "REVOKED" | "DELETED";
/**
 * This interface was referenced by `ApiDtos`'s JSON-Schema
 * via the `definition` "DiscoveryCapability".
 */
export type DiscoveryCapability =
  | "ui_actions"
  | "rest_contract"
  | "store_observation"
  | "event_scenarios"
  | "fault_scenarios"
  | "device_actions";
/**
 * This interface was referenced by `ApiDtos`'s JSON-Schema
 * via the `definition` "DiscoveryStrategy".
 */
export type DiscoveryStrategy =
  | "model_based"
  | "boundary_values"
  | "coverage_guided"
  | "property_based"
  | "functional_fuzz"
  | "multi_actor"
  | "async_fault"
  | "differential"
  | "metamorphic"
  | "ai_guided";
/**
 * This interface was referenced by `ApiDtos`'s JSON-Schema
 * via the `definition` "CampaignStatus".
 */
export type CampaignStatus =
  | "DRAFT"
  | "VALIDATING"
  | "WAITING_APPROVAL"
  | "QUEUED"
  | "PROVISIONING"
  | "EXPLORING"
  | "TRIAGING"
  | "VERIFYING"
  | "COMPLETED"
  | "WAITING_INPUT"
  | "PAUSED"
  | "CANCELLING"
  | "CANCELLED"
  | "FAILED"
  | "BUDGET_EXHAUSTED"
  | "POLICY_DENIED";
/**
 * This interface was referenced by `ApiDtos`'s JSON-Schema
 * via the `definition` "CapsuleVariant".
 */
export type CapsuleVariant = "SOURCE_INCLUDED" | "SOURCE_REFERENCE";
/**
 * This interface was referenced by `ApiDtos`'s JSON-Schema
 * via the `definition` "DataMode".
 */
export type DataMode = "synthetic_only" | "approved_reference_reduction";
/**
 * This interface was referenced by `ApiDtos`'s JSON-Schema
 * via the `definition` "RunProfile".
 */
export type RunProfile = "local_trusted" | "hardened" | "cluster";
/**
 * This interface was referenced by `ApiDtos`'s JSON-Schema
 * via the `definition` "SourceKind".
 */
export type SourceKind = "git_revision" | "workspace_snapshot" | "github" | "gitlab";
/**
 * This interface was referenced by `ApiDtos`'s JSON-Schema
 * via the `definition` "Verdict".
 */
export type Verdict =
  | "NO_REPRODUCTION"
  | "HYPOTHESIS_ONLY"
  | "NEEDS_INPUT"
  | "CANDIDATE"
  | "SYMPTOM_REPRODUCED"
  | "VERIFIED_REPRODUCTION"
  | "FLAKY"
  | "INCONCLUSIVE"
  | "NOT_EVALUATED";
/**
 * This interface was referenced by `ApiDtos`'s JSON-Schema
 * via the `definition` "CapsuleVerificationState".
 */
export type CapsuleVerificationState = "VERIFIED" | "QUALIFIED" | "BLOCKED" | "PENDING";
/**
 * This interface was referenced by `ApiDtos`'s JSON-Schema
 * via the `definition` "CaseCategory".
 */
export type CaseCategory = "ui" | "api" | "data" | "ui_api_data" | "visual" | "event" | "native";
/**
 * This interface was referenced by `ApiDtos`'s JSON-Schema
 * via the `definition` "CaseState".
 */
export type CaseState =
  "DRAFT" | "NEEDS_INPUT" | "READY" | "IN_PROGRESS" | "CLOSED" | "DELETING" | "DELETED";
/**
 * This interface was referenced by `ApiDtos`'s JSON-Schema
 * via the `definition` "ErrorCode".
 */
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
/**
 * This interface was referenced by `ApiDtos`'s JSON-Schema
 * via the `definition` "RunStatus".
 */
export type RunStatus =
  | "DRAFT"
  | "QUEUED"
  | "INGESTING"
  | "PLANNING"
  | "WAITING_APPROVAL"
  | "WAITING_INPUT"
  | "PROVISIONING"
  | "BASELINE"
  | "SEARCHING"
  | "VERIFYING"
  | "PACKAGING"
  | "RETRYING"
  | "CANCELLING"
  | "COMPLETED"
  | "CANCELLED"
  | "FAILED"
  | "BUDGET_EXHAUSTED"
  | "POLICY_DENIED";
/**
 * This interface was referenced by `ApiDtos`'s JSON-Schema
 * via the `definition` "FindingStatus".
 */
export type FindingStatus =
  | "OBSERVATION"
  | "NEEDS_ORACLE_REVIEW"
  | "CANDIDATE"
  | "VERIFIED_DEFECT"
  | "DUPLICATE"
  | "EXPECTED_BEHAVIOR"
  | "INFRA_ERROR"
  | "FLAKY"
  | "INCONCLUSIVE"
  | "DISMISSED";
/**
 * This interface was referenced by `ApiDtos`'s JSON-Schema
 * via the `definition` "InvariantProvenance".
 */
export type InvariantProvenance =
  "USER_APPROVED" | "VERSIONED_CONTRACT" | "EXISTING_TEST" | "AI_PROPOSED";
/**
 * This interface was referenced by `ApiDtos`'s JSON-Schema
 * via the `definition` "InvariantReviewStatus".
 */
export type InvariantReviewStatus = "PROPOSED" | "APPROVED" | "REJECTED" | "SUPERSEDED";
/**
 * Classification of one dataset column / evidence field (FP-32, FT-23), least to most sensitive.
 *
 * ``secret`` values are never shown in a masked view, whatever the role.
 *
 * This interface was referenced by `ApiDtos`'s JSON-Schema
 * via the `definition` "FieldLevel".
 */
export type FieldLevel = "public" | "internal" | "sensitive" | "secret";
/**
 * This interface was referenced by `ApiDtos`'s JSON-Schema
 * via the `definition` "Role".
 */
export type Role = "owner" | "developer" | "reviewer" | "operator" | "agent";
/**
 * This interface was referenced by `ApiDtos`'s JSON-Schema
 * via the `definition` "PrincipalKind".
 */
export type PrincipalKind = "user" | "service";
/**
 * This interface was referenced by `ApiDtos`'s JSON-Schema
 * via the `definition` "Scope".
 */
export type Scope =
  | "case:read"
  | "case:write"
  | "run:read"
  | "run:write"
  | "artifact:read"
  | "artifact:write"
  | "artifact:restricted-read"
  | "export:request"
  | "integration:request"
  | "discovery:read"
  | "discovery:write"
  | "approval:decide"
  | "audit:read"
  | "project:admin"
  | "workers:admin";
/**
 * This interface was referenced by `ApiDtos`'s JSON-Schema
 * via the `definition` "ProjectStatus".
 */
export type ProjectStatus = "ACTIVE" | "DELETING" | "DELETED";
/**
 * This interface was referenced by `ApiDtos`'s JSON-Schema
 * via the `definition` "FixVerdict".
 */
export type FixVerdict = "NOT_TESTED" | "VERIFIED_ON_PATCH" | "REGRESSION_FOUND" | "INCONCLUSIVE";
/**
 * This interface was referenced by `ApiDtos`'s JSON-Schema
 * via the `definition` "RunKind".
 */
export type RunKind = "reproduce" | "replay" | "verify_fix" | "experiment" | "discovery_verify";
/**
 * This interface was referenced by `ApiDtos`'s JSON-Schema
 * via the `definition` "OracleOutcome".
 */
export type OracleOutcome =
  | "MATCHED_FAILURE"
  | "DIFFERENT_FAILURE"
  | "PASS"
  | "INCONCLUSIVE"
  | "INFRA_ERROR"
  | "TIMEOUT"
  | "CANCELLED"
  | "POLICY_DENIED";
/**
 * This interface was referenced by `ApiDtos`'s JSON-Schema
 * via the `definition` "RootCauseAssessment".
 */
export type RootCauseAssessment = "UNKNOWN" | "HYPOTHESIS" | "SUPPORTED_BY_EXPERIMENT";
/**
 * SSE event types (§10.1).
 *
 * This interface was referenced by `ApiDtos`'s JSON-Schema
 * via the `definition` "RunEventType".
 */
export type RunEventType =
  | "stage_started"
  | "stage_progress"
  | "status_changed"
  | "approval_required"
  | "input_required"
  | "candidate_evaluated"
  | "artifact_ready"
  | "oracle_completed"
  | "run_terminal";
/**
 * This interface was referenced by `ApiDtos`'s JSON-Schema
 * via the `definition` "Stage".
 */
export type Stage =
  | "ingest"
  | "sanitize"
  | "plan"
  | "approve"
  | "provision"
  | "baseline"
  | "reduce"
  | "synthesize"
  | "verify"
  | "package"
  | "cleanup"
  | "replay"
  | "fix_compare"
  | "explore"
  | "triage";

/**
 * Index of every REST DTO exported from bugclone_domain.models.api.
 */
export interface ApiDtos {
  AdapterOut: AdapterOut;
  AdapterValidateRequest: AdapterValidateRequest;
  AdapterValidationOut: AdapterValidationOut;
  AnalysisOut: AnalysisOut;
  ApprovalDecision: ApprovalDecision;
  ApprovalOut: ApprovalOut;
  ArtifactOut: ArtifactOut;
  ArtifactScan: ArtifactScan;
  AuditEventOut: AuditEventOut;
  AuditExportCreate: AuditExportCreate;
  AuditExportOut: AuditExportOut;
  BudgetUsage: BudgetUsage;
  CampaignCreate: CampaignCreate;
  CampaignOut: CampaignOut;
  CandidateOut: CandidateOut;
  CapabilitiesOut: CapabilitiesOut;
  CapsuleCreate: CapsuleCreate;
  CapsuleManifestOut: CapsuleManifestOut;
  CapsuleOut: CapsuleOut;
  CaseArtifactOut: CaseArtifactOut;
  CaseAttach: CaseAttach;
  CaseCreate: CaseCreate;
  CaseOut: CaseOut;
  CasePatch: CasePatch;
  ConflictResolutionCreate: ConflictResolutionCreate;
  ConflictResolutionOut: ConflictResolutionOut;
  CoverageOut: CoverageOut;
  DatasetOut: DatasetOut;
  DeletionManifest: DeletionManifest;
  DownloadLinkOut: DownloadLinkOut;
  ErrorBody: ErrorBody;
  ErrorCode: ErrorCode;
  ErrorEnvelope: ErrorEnvelope;
  ExperimentCreate: ExperimentCreate;
  ExperimentOut: ExperimentOut;
  FindingOut: FindingOut;
  FindingReproduce: FindingReproduce;
  FindingReproduceOut: FindingReproduceOut;
  FindingReview: FindingReview;
  FixProposalCreate: FixProposalCreate;
  FixProposalOut: FixProposalOut;
  GithubIssueImport: GithubIssueImport;
  GithubIssuePublish: GithubIssuePublish;
  GroundingRequest: GroundingRequest;
  GroundingResultOut: GroundingResultOut;
  HealthOut: HealthOut;
  IntegrationConfig: IntegrationConfig;
  IntegrationOut: IntegrationOut;
  IntegrationPublishRequest: IntegrationPublishRequest;
  IntegrationTestOut: IntegrationTestOut;
  InvariantCreate: InvariantCreate;
  InvariantOut: InvariantOut;
  ManualCorrectionCreate: ManualCorrectionCreate;
  MaskedArtifactViewOut: MaskedArtifactViewOut;
  MaskedFieldOut: MaskedFieldOut;
  MeOut: MeOut;
  MemberOut: MemberOut;
  MemberSet: MemberSet;
  OverlayOut: OverlayOut;
  OverlayRequest: OverlayRequest;
  Page: Page;
  PlanSubmit: PlanSubmit;
  PrincipalOut: PrincipalOut;
  ProjectCreate: ProjectCreate;
  ProjectOut: ProjectOut;
  ProjectPatch: ProjectPatch;
  PublicationOut: PublicationOut;
  PullRequestCreate: PullRequestCreate;
  ReadyOut: ReadyOut;
  ReplayRequest: ReplayRequest;
  ReportOut: ReportOut;
  RetentionRunCreate: RetentionRunCreate;
  RetentionRunOut: RetentionRunOut;
  RunCreate: RunCreate;
  RunEventOut: RunEventOut;
  RunOut: RunOut;
  RunProgress: RunProgress;
  RunResume: RunResume;
  RunRetry: RunRetry;
  ScheduleCreate: ScheduleCreate;
  ScheduleOut: ScheduleOut;
  SigningKeyOut: SigningKeyOut;
  SourceCreate: SourceCreate;
  SourceOut: SourceOut;
  TokenCreate: TokenCreate;
  TokenOut: TokenOut;
  VerifyFixRequest: VerifyFixRequest;
  VisualCompareRequest: VisualCompareRequest;
  VisualComparisonOut: VisualComparisonOut;
  VisualTimelineOut: VisualTimelineOut;
  WebhookAck: WebhookAck;
  WorkerOut: WorkerOut;
  WorkerPoolOut: WorkerPoolOut;
  CapsuleManifest: CapsuleManifest;
}
/**
 * This interface was referenced by `ApiDtos`'s JSON-Schema
 * via the `definition` "AdapterOut".
 */
export interface AdapterOut {
  detail?: string;
  installed?: boolean;
  level?: SupportLevel;
  manifest: AdapterManifest;
}
/**
 * This interface was referenced by `ApiDtos`'s JSON-Schema
 * via the `definition` "AdapterManifest".
 */
export interface AdapterManifest {
  compatibility?: {
    [k: string]: string | undefined;
  };
  description?: string;
  digest?: string | null;
  experimental_features?: string[];
  input_schema_ids?: string[];
  kind:
    | "app"
    | "runtime"
    | "datastore"
    | "browser"
    | "dependency"
    | "device"
    | "llm"
    | "oracle"
    | "integration"
    | "test";
  license_spdx?: string;
  name: string;
  output_schema_ids?: string[];
  protocol_version?: "bugclone.adapter.v1";
  required_capabilities?: string[];
  /**
   * e.g. docker, linux, macos, android-sdk
   */
  required_host?: string[];
  resource_estimates?: {
    [k: string]: unknown | undefined;
  };
  supported_features?: string[];
  tested_versions?: {
    [k: string]: string | undefined;
  };
  trusted?: boolean;
  unsupported_features?: string[];
  version: string;
}
/**
 * This interface was referenced by `ApiDtos`'s JSON-Schema
 * via the `definition` "AdapterValidateRequest".
 */
export interface AdapterValidateRequest {
  manifest: AdapterManifest;
}
/**
 * ``POST /adapters/validate``: ``AdapterOut`` plus the evidence behind ``level`` (FP-24).
 *
 * This interface was referenced by `ApiDtos`'s JSON-Schema
 * via the `definition` "AdapterValidationOut".
 */
export interface AdapterValidationOut {
  approval_id?: string | null;
  detail?: string;
  distribution?: string | null;
  distribution_version?: string | null;
  installed?: boolean;
  level?: SupportLevel;
  manifest: AdapterManifest;
  problems?: string[];
  reports?: CapabilityReport[];
  trust_reason?: string | null;
  trust_verdict?: string | null;
}
/**
 * This interface was referenced by `ApiDtos`'s JSON-Schema
 * via the `definition` "CapabilityReport".
 */
export interface CapabilityReport {
  component: string;
  detail?: string;
  level: SupportLevel;
  remediation?: string | null;
  version?: string | null;
}
/**
 * This interface was referenced by `ApiDtos`'s JSON-Schema
 * via the `definition` "AnalysisOut".
 */
export interface AnalysisOut {
  case_id: string;
  code_refs?: CodeReference[];
  /**
   * Evidence conflicts of the case (FT-06; added in 0.11)
   */
  conflicts?: EvidenceConflict[];
  hypotheses?: Hypothesis[];
  missing_inputs?: MissingInput[];
  observations?: Observation[];
  plan?: TestPlan | null;
  plan_approval_id?: string | null;
  /**
   * State of the latest analysis request; null when none was requested
   */
  status?: ("PENDING" | "RUNNING" | "DONE" | "FAILED") | null;
  verdict_hint?: string;
  warnings?: string[];
}
/**
 * file:line@SHA anchor (FR-20). ``verified`` = file and line exist at that commit.
 *
 * This interface was referenced by `ApiDtos`'s JSON-Schema
 * via the `definition` "CodeReference".
 */
export interface CodeReference {
  commit?: string | null;
  excerpt?: string | null;
  line: number;
  path: string;
  symbol?: string | null;
  verified?: boolean;
}
/**
 * Two evidence modalities disagree (FT-06; added in 0.11, mirrors ``bugclone_analysis.EvidenceConflict``).
 *
 * The analysis never decides which side is right: ``blocking`` = planning cannot proceed until a human
 * resolves the conflict (``resolution``); ``confidence_impact`` states how the conflict lowers confidence
 * (``all_hypotheses`` for a strong conflict, ``contested_evidence`` - only hypotheses resting on the
 * sides - for a weak one, ``none`` once resolved). When the producer leaves it unset it is derived from
 * ``resolved`` and ``severity`` with exactly that rule.
 *
 * This interface was referenced by `ApiDtos`'s JSON-Schema
 * via the `definition` "EvidenceConflict".
 */
export interface EvidenceConflict {
  /**
   * Planning is withheld until a human resolves it
   */
  blocking?: boolean;
  confidence_impact?: ("none" | "contested_evidence" | "all_hypotheses") | null;
  diff?: ExpectedActualDiff;
  fingerprint: string;
  id: string;
  kind: "status_mismatch" | "failure_not_captured" | "no_error_logged" | "value_mismatch";
  /**
   * Question for the reporter
   */
  question?: string | null;
  resolution?: ConflictResolution | null;
  resolved?: boolean;
  severity: "strong" | "weak";
  /**
   * The conflicting evidence references
   */
  sides?: ConflictSide[];
  /**
   * What the sides disagree on: http_status or a field of the expectation
   */
  subject: string;
  summary: string;
}
/**
 * ``expected``: the case expectation (and ``reference_values`` read from reference screenshots);
 * ``sides``: what each modality shows; ``differences``: disagreeing values between modalities.
 *
 * This interface was referenced by `ApiDtos`'s JSON-Schema
 * via the `definition` "ExpectedActualDiff".
 */
export interface ExpectedActualDiff {
  comparisons?: string[];
  differences?: FieldDifference[];
  expected?: string | null;
  reference_values?: {
    [k: string]: number[] | undefined;
  };
  sides?: DiffSide[];
  visual_differences?: VisualDiffRef[];
}
/**
 * Disagreeing values of one field between two modalities.
 *
 * This interface was referenced by `ApiDtos`'s JSON-Schema
 * via the `definition` "FieldDifference".
 */
export interface FieldDifference {
  delta?: number | null;
  field: string;
  left: "visual" | "machine" | "reported";
  left_values: number[];
  right: "visual" | "machine" | "reported";
  right_values: number[];
}
/**
 * What one modality says: values of the expectation's fields, failure statuses, and the expectation
 * evaluated on those values (``violated`` = this evidence shows the bug).
 *
 * This interface was referenced by `ApiDtos`'s JSON-Schema
 * via the `definition` "DiffSide".
 */
export interface DiffSide {
  checks?: PredicateCheck[];
  modality: "visual" | "machine" | "reported";
  statuses?: number[];
  values?: {
    [k: string]: number[] | undefined;
  };
}
/**
 * The case expectation evaluated on one modality's values.
 *
 * This interface was referenced by `ApiDtos`'s JSON-Schema
 * via the `definition` "PredicateCheck".
 */
export interface PredicateCheck {
  comparison: string;
  detail?: string;
  outcome: "violated" | "holds" | "unknown";
}
/**
 * A pixel/text difference between a reference and an actual screenshot (visual laboratory).
 *
 * This interface was referenced by `ApiDtos`'s JSON-Schema
 * via the `definition` "VisualDiffRef".
 */
export interface VisualDiffRef {
  diff_ratio?: number | null;
  expected_artifact_id?: string | null;
  locator?: Locator | null;
  observation_id: string;
  source_artifact_id?: string | null;
  text_differences?: {
    [k: string]: unknown | undefined;
  }[];
}
/**
 * Exact pointer into an evidence artifact (FR-08): page, time range, frame, event, line, bbox, path.
 *
 * ``bbox`` is ``(x0, y0, x1, y1)``: the left, top, right and bottom edges of the region as fractions
 * of the image (or page) width and height, origin at the top-left corner, so a well-formed region has
 * ``x0 <= x1`` and ``y0 <= y1``; ``(0, 0, 1, 1)`` is the whole image.
 *
 * This interface was referenced by `ApiDtos`'s JSON-Schema
 * via the `definition` "Locator".
 */
export interface Locator {
  artifact_id: string;
  /**
   * (x0, y0, x1, y1): left, top, right and bottom edges normalized to [0..1], origin top-left
   */
  bbox?: [number, number, number, number] | null;
  end_ms?: number | null;
  event_id?: string | null;
  frame_index?: number | null;
  jsonpath?: string | null;
  kind?: "page" | "timestamp" | "frame" | "event" | "line" | "bbox" | "jsonpath" | "whole";
  line?: number | null;
  page?: number | null;
  start_ms?: number | null;
}
/**
 * A human decision on a conflict, as recorded with the case evidence (a ``REPORTED`` observation).
 *
 * This interface was referenced by `ApiDtos`'s JSON-Schema
 * via the `definition` "ConflictResolution".
 */
export interface ConflictResolution {
  /**
   * Principal id of the human
   */
  author?: string | null;
  conflict_id?: string | null;
  created_at?: string | null;
  note?: string;
  /**
   * The REPORTED resolution observation
   */
  observation_id?: string | null;
  trusted?: ("visual" | "machine" | "reported" | "both") | null;
}
/**
 * One piece of evidence taking part in a conflict, with its exact source (FR-08).
 *
 * ``claim`` is the short sanitized statement of the conflicting value; ``values``/``statuses`` are the
 * numbers it carries.
 *
 * This interface was referenced by `ApiDtos`'s JSON-Schema
 * via the `definition` "ConflictSide".
 */
export interface ConflictSide {
  claim: string;
  confidence: ConfidenceClass;
  excerpt?: string;
  extractor?: string | null;
  locator?: Locator | null;
  modality: "visual" | "machine" | "reported";
  observation_id: string;
  source_artifact_id?: string | null;
  statuses?: number[];
  values?: number[];
}
/**
 * This interface was referenced by `ApiDtos`'s JSON-Schema
 * via the `definition` "Hypothesis".
 */
export interface Hypothesis {
  case_id: string;
  created_at?: string | null;
  evidence_refs?: string[];
  id: string;
  predicted_signal?: string;
  run_id?: string | null;
  state?: HypothesisState;
  statement: string;
  test_plan_ref?: string | null;
}
/**
 * This interface was referenced by `ApiDtos`'s JSON-Schema
 * via the `definition` "MissingInput".
 */
export interface MissingInput {
  blocking?: boolean;
  field: string;
  question: string;
  reason?: string;
}
/**
 * A fact extracted from evidence. OBSERVED/CONFIRMED requires a source locator (FR-08).
 *
 * This interface was referenced by `ApiDtos`'s JSON-Schema
 * via the `definition` "Observation".
 */
export interface Observation {
  case_id: string;
  confidence_class?: ConfidenceClass;
  data?: {
    [k: string]: unknown | undefined;
  };
  /**
   * parser / ocr / model id that produced it
   */
  extractor?: string;
  fact_kind: FactKind;
  id: string;
  locator?: Locator | null;
  source_artifact_id?: string | null;
  text_sanitized: string;
}
/**
 * This interface was referenced by `ApiDtos`'s JSON-Schema
 * via the `definition` "TestPlan".
 */
export interface TestPlan {
  app_spec_hash?: string | null;
  case_id: string;
  fixture_strategy?: FixtureStrategy;
  hypothesis_ids?: string[];
  missing_inputs?: string[];
  oracle: OracleSpec;
  plan_id: string;
  provenance?: PlanProvenance;
}
/**
 * This interface was referenced by `ApiDtos`'s JSON-Schema
 * via the `definition` "FixtureStrategy".
 */
export interface FixtureStrategy {
  data_mode?: string;
  /**
   * ScopedPredicate objects (bugclone_domain.models.dataset)
   */
  predicates?: {
    [k: string]: unknown | undefined;
  }[];
  reference_dataset_artifact_id?: string | null;
  root_tables?: string[];
  sensitive_columns?: string[];
  targets?: {
    [k: string]: unknown | undefined;
  }[];
}
/**
 * This interface was referenced by `ApiDtos`'s JSON-Schema
 * via the `definition` "OracleSpec".
 */
export interface OracleSpec {
  actions?: (HttpAction | UiAction | CommandAction | SqlObserveAction | WaitAction | EventAction)[];
  commands?: {
    [k: string]: ApprovedCommand | undefined;
  };
  description?: string | null;
  /**
   * @minItems 1
   */
  expected: [
    (
      | HttpStatusCheck
      | JsonFieldCheck
      | CompareCheck
      | UiVisibleCheck
      | UiTextCheck
      | SqlValueCheck
      | CommandExitCheck
      | CommandJsonCheck
      | NoMarkerCheck
    ),
    ...(
      | HttpStatusCheck
      | JsonFieldCheck
      | CompareCheck
      | UiVisibleCheck
      | UiTextCheck
      | SqlValueCheck
      | CommandExitCheck
      | CommandJsonCheck
      | NoMarkerCheck
    )[],
  ];
  /**
   * Approved FP-14 fault proxies the runner places in front of these sandbox services for every evaluation of this oracle: reproduction attempts, negative control, offline replay and fix verification (at most 4, one per service). They are part of the approved plan; each evaluation starts a new proxy attempt, and the proxy decisions are recorded as bugclone.fault-events.v1 evidence. Omitted from the wire while empty.
   */
  fault_proxies?: FaultProfile[];
  match?: MatchPolicy;
  negative_control?: NegativeControl | null;
  normalization?: Normalization;
  observe?: (HttpAction | UiAction | CommandAction | SqlObserveAction | WaitAction | EventAction)[];
  oracle_id: string;
  preconditions?: (
    | HttpStatusCheck
    | JsonFieldCheck
    | CompareCheck
    | UiVisibleCheck
    | UiTextCheck
    | SqlValueCheck
    | CommandExitCheck
    | CommandJsonCheck
    | NoMarkerCheck
  )[];
  reference_failure: ReferenceFailure;
  repetitions?: number;
  requests?: {
    [k: string]: HttpRequestSpec | undefined;
  };
  schema_version?: "bugclone.oracle.v1";
  setup?: (HttpAction | UiAction | CommandAction | SqlObserveAction | WaitAction | EventAction)[];
  sql_observations?: {
    [k: string]: SqlObservation | undefined;
  };
  /**
   * Explicit human decision that only a visible symptom is checked
   */
  symptom_only?: boolean;
  /**
   * Values for {var} path placeholders
   */
  variables?: {
    [k: string]: unknown | undefined;
  };
}
/**
 * This interface was referenced by `ApiDtos`'s JSON-Schema
 * via the `definition` "HttpAction".
 */
export interface HttpAction {
  kind?: "http";
  request: string;
  /**
   * Variable name storing the JSON response
   */
  save_as?: string | null;
}
/**
 * This interface was referenced by `ApiDtos`'s JSON-Schema
 * via the `definition` "UiAction".
 */
export interface UiAction {
  actor?: string | null;
  browser?: "chromium" | "firefox" | "webkit";
  kind?: "ui";
  service?: string;
  /**
   * @minItems 1
   */
  steps: [UiStep, ...UiStep[]];
  /**
   * @minItems 2
   * @maxItems 2
   */
  viewport?: [number, number];
}
/**
 * This interface was referenced by `ApiDtos`'s JSON-Schema
 * via the `definition` "UiStep".
 */
export interface UiStep {
  action:
    | "goto"
    | "click"
    | "fill"
    | "select"
    | "press"
    | "check"
    | "expect_visible"
    | "expect_text"
    | "screenshot"
    | "wait_for";
  target?: Selector | null;
  timeout_ms?: number;
  /**
   * Path relative to the UI service, e.g. /orders/1
   */
  url?: string | null;
  value?: string | null;
}
/**
 * Prefer role/testid (FR-23); text/css are fallbacks inside the approved viewport only.
 *
 * This interface was referenced by `ApiDtos`'s JSON-Schema
 * via the `definition` "Selector".
 */
export interface Selector {
  css?: string | null;
  name?: string | null;
  nth?: number | null;
  role?: string | null;
  testid?: string | null;
  text?: string | null;
}
/**
 * This interface was referenced by `ApiDtos`'s JSON-Schema
 * via the `definition` "CommandAction".
 */
export interface CommandAction {
  command: string;
  kind?: "command";
}
/**
 * This interface was referenced by `ApiDtos`'s JSON-Schema
 * via the `definition` "SqlObserveAction".
 */
export interface SqlObserveAction {
  kind?: "sql_observe";
  observation: string;
}
/**
 * This interface was referenced by `ApiDtos`'s JSON-Schema
 * via the `definition` "WaitAction".
 */
export interface WaitAction {
  kind?: "wait";
  ms: number;
}
/**
 * This interface was referenced by `ApiDtos`'s JSON-Schema
 * via the `definition` "EventAction".
 */
export interface EventAction {
  event_plan_ref: string;
  kind?: "event";
}
/**
 * Generic command oracle (§6.4): approved argv, timeout, cwd relative to checkout, JSON result.
 *
 * This interface was referenced by `ApiDtos`'s JSON-Schema
 * via the `definition` "ApprovedCommand".
 */
export interface ApprovedCommand {
  /**
   * @minItems 1
   */
  argv: [string, ...string[]];
  command_id: string;
  cwd_relative?: string;
  expects_json?: boolean;
  /**
   * Container in which the command runs
   */
  service: string;
  timeout_ms?: number;
}
/**
 * This interface was referenced by `ApiDtos`'s JSON-Schema
 * via the `definition` "HttpStatusCheck".
 */
export interface HttpStatusCheck {
  description?: string | null;
  equals?: number | null;
  /**
   * Stable rule id; compiler assigns rule-N when absent
   */
  id?: string | null;
  kind?: "http_status";
  one_of?: number[] | null;
  request: string;
}
/**
 * This interface was referenced by `ApiDtos`'s JSON-Schema
 * via the `definition` "JsonFieldCheck".
 */
export interface JsonFieldCheck {
  description?: string | null;
  equals?: unknown;
  exists?: boolean | null;
  /**
   * Stable rule id; compiler assigns rule-N when absent
   */
  id?: string | null;
  kind?: "json_field";
  path: string;
  request: string;
}
/**
 * This interface was referenced by `ApiDtos`'s JSON-Schema
 * via the `definition` "CompareCheck".
 */
export interface CompareCheck {
  description?: string | null;
  /**
   * Stable rule id; compiler assigns rule-N when absent
   */
  id?: string | null;
  kind?: "compare";
  left: ValueRef | string | number | boolean | null;
  operator: "eq" | "ne" | "lt" | "le" | "gt" | "ge" | "contains" | "not_contains" | "matches";
  right: ValueRef | string | number | boolean | null;
}
/**
 * Addressable safe value source. Shorthand strings are accepted by :func:`parse_value_ref`.
 *
 * This interface was referenced by `ApiDtos`'s JSON-Schema
 * via the `definition` "ValueRef".
 */
export interface ValueRef {
  path?: string | null;
  ref?: string | null;
  source: "response" | "status" | "sql" | "ui" | "command" | "var" | "literal";
  value?: unknown;
}
/**
 * This interface was referenced by `ApiDtos`'s JSON-Schema
 * via the `definition` "UiVisibleCheck".
 */
export interface UiVisibleCheck {
  description?: string | null;
  /**
   * Stable rule id; compiler assigns rule-N when absent
   */
  id?: string | null;
  kind?: "ui_visible";
  target: Selector;
  visible?: boolean;
}
/**
 * This interface was referenced by `ApiDtos`'s JSON-Schema
 * via the `definition` "UiTextCheck".
 */
export interface UiTextCheck {
  contains?: string | null;
  description?: string | null;
  equals?: string | null;
  /**
   * Stable rule id; compiler assigns rule-N when absent
   */
  id?: string | null;
  kind?: "ui_text";
  regex?: string | null;
  target: Selector;
}
/**
 * This interface was referenced by `ApiDtos`'s JSON-Schema
 * via the `definition` "SqlValueCheck".
 */
export interface SqlValueCheck {
  description?: string | null;
  /**
   * Stable rule id; compiler assigns rule-N when absent
   */
  id?: string | null;
  kind?: "sql_value";
  observation: string;
  operator?: "eq" | "ne" | "lt" | "le" | "gt" | "ge" | "contains" | "not_contains" | "matches";
  path?: string;
  value?: unknown;
}
/**
 * This interface was referenced by `ApiDtos`'s JSON-Schema
 * via the `definition` "CommandExitCheck".
 */
export interface CommandExitCheck {
  command: string;
  description?: string | null;
  equals?: number;
  /**
   * Stable rule id; compiler assigns rule-N when absent
   */
  id?: string | null;
  kind?: "command_exit";
}
/**
 * This interface was referenced by `ApiDtos`'s JSON-Schema
 * via the `definition` "CommandJsonCheck".
 */
export interface CommandJsonCheck {
  command: string;
  description?: string | null;
  /**
   * Stable rule id; compiler assigns rule-N when absent
   */
  id?: string | null;
  kind?: "command_json";
  operator?: "eq" | "ne" | "lt" | "le" | "gt" | "ge" | "contains" | "not_contains" | "matches";
  path: string;
  value?: unknown;
}
/**
 * Asserts a marker (e.g. an exception class name) does NOT appear in logs / response text.
 *
 * This interface was referenced by `ApiDtos`'s JSON-Schema
 * via the `definition` "NoMarkerCheck".
 */
export interface NoMarkerCheck {
  description?: string | null;
  /**
   * Stable rule id; compiler assigns rule-N when absent
   */
  id?: string | null;
  kind?: "no_marker";
  marker: string;
  request?: string | null;
  service?: string | null;
  source?: "logs" | "response";
}
/**
 * The approved fault scenarios for one sandbox service (FP-14). See the module docstring.
 *
 * This interface was referenced by `ApiDtos`'s JSON-Schema
 * via the `definition` "FaultProfile".
 */
export interface FaultProfile {
  direction?: "inbound" | "outbound";
  /**
   * Recorded FaultEvents per attempt (bound)
   */
  max_events?: number;
  /**
   * Service port; null = its internal_port
   */
  port?: number | null;
  /**
   * tcp: only delay and failure (reset/timeout), without method/path filters
   */
  protocol?: "http" | "tcp";
  /**
   * 1..16 scenarios, applied in order
   */
  scenarios: (
    DelayScenario | FailureScenario | RetryScenario | DuplicateScenario | ReorderScenario
  )[];
  seed?: number;
  /**
   * Sandbox service behind the fault proxy
   */
  target_service: string;
}
/**
 * Delay matching traffic by ``delay_ms`` plus a seeded uniform jitter in ``[0, jitter_ms]``.
 *
 * This interface was referenced by `ApiDtos`'s JSON-Schema
 * via the `definition` "DelayScenario".
 */
export interface DelayScenario {
  delay_ms: number;
  jitter_ms?: number;
  kind?: "delay";
  /**
   * Empty = every method (HTTP only)
   */
  methods?: ("GET" | "HEAD" | "OPTIONS" | "POST" | "PUT" | "PATCH" | "DELETE")[];
  /**
   * HTTP only
   */
  path_prefix?: string | null;
}
/**
 * Fail a seeded fraction ``rate`` of matching requests: connection reset, HTTP 503 or a timeout
 * (the proxy holds the request until the caller gives up, bounded by the sandbox TTL).
 *
 * This interface was referenced by `ApiDtos`'s JSON-Schema
 * via the `definition` "FailureScenario".
 */
export interface FailureScenario {
  kind?: "failure";
  /**
   * Empty = every method (HTTP only)
   */
  methods?: ("GET" | "HEAD" | "OPTIONS" | "POST" | "PUT" | "PATCH" | "DELETE")[];
  mode: "reset" | "http_503" | "timeout";
  /**
   * HTTP only
   */
  path_prefix?: string | null;
  rate: number;
}
/**
 * Fail the first ``fail_first_n`` matching requests of each method + path with ``mode``, then let them
 * through: exercises the caller's retry policy deterministically (HTTP only).
 *
 * This interface was referenced by `ApiDtos`'s JSON-Schema
 * via the `definition` "RetryScenario".
 */
export interface RetryScenario {
  fail_first_n: number;
  kind?: "retry";
  /**
   * Empty = every method
   */
  methods?: ("GET" | "HEAD" | "OPTIONS" | "POST" | "PUT" | "PATCH" | "DELETE")[];
  mode?: "reset" | "http_503" | "timeout";
  path_prefix?: string | null;
}
/**
 * Deliver a seeded fraction ``rate`` of matching requests twice (HTTP only).
 *
 * Only the listed methods are duplicated; the default is the idempotent ``GET``/``PUT``/``DELETE``.
 * Listing ``POST`` or ``PATCH`` is an explicit statement that the protocol allows redelivery (for
 * example an at-least-once event webhook) and is part of what the approval reviews.
 *
 * This interface was referenced by `ApiDtos`'s JSON-Schema
 * via the `definition` "DuplicateScenario".
 */
export interface DuplicateScenario {
  kind?: "duplicate";
  /**
   * Methods that may be redelivered (at least one)
   */
  only_methods?: ("GET" | "HEAD" | "OPTIONS" | "POST" | "PUT" | "PATCH" | "DELETE")[];
  path_prefix?: string | null;
  rate: number;
}
/**
 * Collect up to ``window`` concurrent matching requests (waiting at most ``hold_ms``) and forward them
 * in a seeded permutation (HTTP only). Sequential traffic is never reordered.
 *
 * This interface was referenced by `ApiDtos`'s JSON-Schema
 * via the `definition` "ReorderScenario".
 */
export interface ReorderScenario {
  hold_ms?: number;
  kind?: "reorder";
  /**
   * Empty = every method
   */
  methods?: ("GET" | "HEAD" | "OPTIONS" | "POST" | "PUT" | "PATCH" | "DELETE")[];
  path_prefix?: string | null;
  window: number;
}
/**
 * This interface was referenced by `ApiDtos`'s JSON-Schema
 * via the `definition` "MatchPolicy".
 */
export interface MatchPolicy {
  require_no_infra_failure?: boolean;
  require_preconditions?: boolean;
  require_same_operation?: boolean;
  require_same_predicate?: boolean;
  require_stable_markers?: boolean;
}
/**
 * This interface was referenced by `ApiDtos`'s JSON-Schema
 * via the `definition` "NegativeControl".
 */
export interface NegativeControl {
  description?: string | null;
  expected_outcome?: "pass";
  /**
   * 'generated:negative' or an artifact id of a known-good fixture
   */
  fixture_ref: string;
}
/**
 * This interface was referenced by `ApiDtos`'s JSON-Schema
 * via the `definition` "Normalization".
 */
export interface Normalization {
  /**
   * JSONPaths whose values are volatile
   */
  dynamic_fields?: string[];
  patterns?: ("uuid" | "timestamp" | "integer_id" | "hex_id")[];
}
/**
 * This interface was referenced by `ApiDtos`'s JSON-Schema
 * via the `definition` "ReferenceFailure".
 */
export interface ReferenceFailure {
  category:
    | "invariant_violation"
    | "http_error"
    | "exception"
    | "ui_state"
    | "visual"
    | "command_failure"
    | "event_order"
    | "contract_violation";
  error_code?: string | null;
  failed_check_ids?: string[];
  http_status?: number | null;
  operation_id?: string | null;
  predicate: string;
  stable_markers?: string[];
}
/**
 * This interface was referenced by `ApiDtos`'s JSON-Schema
 * via the `definition` "HttpRequestSpec".
 */
export interface HttpRequestSpec {
  /**
   * Synthetic account id; credential injected at runtime
   */
  actor?: string | null;
  body?: unknown;
  body_ref?: string | null;
  headers?: {
    [k: string]: string | undefined;
  };
  method?: "GET" | "POST" | "PUT" | "PATCH" | "DELETE" | "HEAD";
  operation_id?: string | null;
  /**
   * Service-relative path, may contain {var} placeholders
   */
  path: string;
  query?: {
    [k: string]: string | undefined;
  };
  service?: string;
  timeout_ms?: number;
}
/**
 * This interface was referenced by `ApiDtos`'s JSON-Schema
 * via the `definition` "SqlObservation".
 */
export interface SqlObservation {
  max_rows?: number;
  params?: {
    [k: string]: unknown | undefined;
  };
  service?: string;
  sql: string;
}
/**
 * This interface was referenced by `ApiDtos`'s JSON-Schema
 * via the `definition` "PlanProvenance".
 */
export interface PlanProvenance {
  model?: string | null;
  planner?: "deterministic" | "llm" | "human" | "template" | "discovery";
  prompt_version?: string | null;
  provider?: string | null;
}
/**
 * This interface was referenced by `ApiDtos`'s JSON-Schema
 * via the `definition` "ApprovalDecision".
 */
export interface ApprovalDecision {
  comment?: string | null;
  decision: "approve" | "reject";
  /**
   * The scope hash the human actually reviewed
   */
  reviewed_scope_hash: string;
}
/**
 * This interface was referenced by `ApiDtos`'s JSON-Schema
 * via the `definition` "ApprovalOut".
 */
export interface ApprovalOut {
  approval_type: ApprovalType;
  approved_by?: string | null;
  case_id?: string | null;
  consumed_at?: string | null;
  created_at: string;
  decided_at?: string | null;
  expires_at: string;
  id: string;
  project_id: string;
  reason?: string;
  requested_by: string;
  review_url?: string | null;
  run_id?: string | null;
  scope: ApprovalScope;
  scope_hash: string;
  single_use?: boolean;
  status: ApprovalStatus;
}
/**
 * This interface was referenced by `ApiDtos`'s JSON-Schema
 * via the `definition` "ApprovalScope".
 */
export interface ApprovalScope {
  /**
   * Machine action name, e.g. launch_run, export_capsule
   */
  action: string;
  approval_type: ApprovalType;
  case_id?: string | null;
  /**
   * Where data goes (provider, repo, file)
   */
  destinations?: string[];
  expected_effect?: string;
  /**
   * Artifact ids / refs involved
   */
  materials?: string[];
  project_id: string;
  run_id?: string | null;
  /**
   * Hash of the exact spec/manifest/plan being approved
   */
  spec_hash: string;
}
/**
 * This interface was referenced by `ApiDtos`'s JSON-Schema
 * via the `definition` "ArtifactOut".
 */
export interface ArtifactOut {
  bytes: number;
  classification: DataClassification;
  created_at: string;
  id: string;
  media_type: string;
  original_name?: string | null;
  project_id: string;
  retention_at?: string | null;
  role: ArtifactRole;
  sanitized_artifact_id?: string | null;
  scan?: ArtifactScan;
  sha256: string;
  status: ArtifactStatus;
  uploader_id: string;
}
/**
 * This interface was referenced by `ApiDtos`'s JSON-Schema
 * via the `definition` "ArtifactScan".
 */
export interface ArtifactScan {
  blocked_external?: boolean;
  finding_kinds?: string[];
  findings_count?: number;
  /**
   * Privacy leak-gate decision of the scan; null when the content was not scanned
   */
  gate?: ExportGate | null;
  notes?: string[];
  truncated?: boolean;
}
/**
 * This interface was referenced by `ApiDtos`'s JSON-Schema
 * via the `definition` "AuditEventOut".
 */
export interface AuditEventOut {
  id: string;
  metadata?: {
    [k: string]: unknown | undefined;
  };
  occurred_at: string;
  operation: string;
  outcome: "allowed" | "denied" | "error";
  principal_id?: string | null;
  project_id?: string | null;
  request_id?: string | null;
  subject_ref?: string | null;
}
/**
 * This interface was referenced by `ApiDtos`'s JSON-Schema
 * via the `definition` "AuditExportCreate".
 */
export interface AuditExportCreate {
  since?: string | null;
  until?: string | null;
}
/**
 * ``POST /projects/{id}/audit-exports``: a verified JSONL export of the project's audit chain (FR-43, FP-25).
 *
 * ``chain_verified`` reports whether the hash chain verified up to ``head_hash`` when the export was
 * taken; the export itself is a ``PROJECT_SANITIZED`` artifact (``artifact_id``).
 *
 * This interface was referenced by `ApiDtos`'s JSON-Schema
 * via the `definition` "AuditExportOut".
 */
export interface AuditExportOut {
  artifact_id?: string | null;
  chain_verified?: boolean;
  created_at: string;
  event_count?: number;
  head_hash?: string | null;
  id: string;
  project_id: string;
  since?: string | null;
  status: "QUEUED" | "RUNNING" | "COMPLETED" | "FAILED";
  until?: string | null;
}
/**
 * This interface was referenced by `ApiDtos`'s JSON-Schema
 * via the `definition` "BudgetUsage".
 */
export interface BudgetUsage {
  candidate_limit?: number;
  candidate_runs?: number;
  llm_call_limit?: number;
  llm_calls?: number;
  token_limit?: number;
  tokens?: number;
  wall_seconds_limit?: number;
  wall_seconds_used?: number;
}
/**
 * This interface was referenced by `ApiDtos`'s JSON-Schema
 * via the `definition` "CampaignCreate".
 */
export interface CampaignCreate {
  idempotency_key: string;
  spec: DiscoverySpec;
}
/**
 * This interface was referenced by `ApiDtos`'s JSON-Schema
 * via the `definition` "DiscoverySpec".
 */
export interface DiscoverySpec {
  actor_profiles?: string[];
  allowed_capabilities?: DiscoveryCapability[];
  allowed_operations?: string[];
  allowed_routes?: string[];
  app_spec_ref?: string | null;
  base_fixture_ref?: string | null;
  budget?: DiscoveryBudget;
  /**
   * invariant ids (latest approved version)
   */
  invariants?: string[];
  mode?: "autonomous_discovery";
  policy_ref?: string;
  /**
   * Certified discovery profile id
   */
  profile?: string;
  project_id: string;
  seed?: number;
  /**
   * Source id or authorized commit reference
   */
  source_ref: string;
  strategies?: DiscoveryStrategy[];
  version?: 1;
}
/**
 * This interface was referenced by `ApiDtos`'s JSON-Schema
 * via the `definition` "DiscoveryBudget".
 */
export interface DiscoveryBudget {
  max_actions?: number;
  max_episodes?: number;
  max_llm_calls?: number;
  max_parallel_sessions?: number;
  max_storage_mib?: number;
  max_wall_seconds?: number;
}
/**
 * This interface was referenced by `ApiDtos`'s JSON-Schema
 * via the `definition` "CampaignOut".
 */
export interface CampaignOut {
  actions_done?: number;
  coverage_summary?: {
    [k: string]: unknown | undefined;
  };
  created_at: string;
  created_by: string;
  episodes_done?: number;
  findings_count?: number;
  finished_at?: string | null;
  id: string;
  /**
   * Model calls the campaign made; null = not counted (added in 0.11)
   */
  llm_calls?: number | null;
  pending_approval_id?: string | null;
  /**
   * Type of pending_approval_id while WAITING_APPROVAL (added in 0.11)
   */
  pending_approval_type?: ApprovalType | null;
  project_id: string;
  spec: DiscoverySpec;
  spec_hash: string;
  started_at?: string | null;
  status: CampaignStatus;
  stop_reason?: string | null;
  verified_findings?: number;
}
/**
 * This interface was referenced by `ApiDtos`'s JSON-Schema
 * via the `definition` "CandidateOut".
 */
export interface CandidateOut {
  accepted: boolean;
  bytes: number;
  candidate_hash: string;
  constraint_state: string;
  id: string;
  oracle_outcome?: string | null;
  origin: string;
  parent_hash?: string | null;
  row_count: number;
}
/**
 * This interface was referenced by `ApiDtos`'s JSON-Schema
 * via the `definition` "CapabilitiesOut".
 */
export interface CapabilitiesOut {
  components: CapabilityReport[];
  tool_version: string;
}
/**
 * This interface was referenced by `ApiDtos`'s JSON-Schema
 * via the `definition` "CapsuleCreate".
 */
export interface CapsuleCreate {
  idempotency_key: string;
  include_source?: boolean;
  variant?: CapsuleVariant;
}
/**
 * ``GET /capsules/{capsule_id}/manifest``: the stored manifest and its hash (added in 0.11).
 *
 * ``manifest_hash`` is ``CapsuleManifest.manifest_hash()`` (sha256 of the canonical manifest without its
 * signature); clients recompute it to detect tampering.
 *
 * This interface was referenced by `ApiDtos`'s JSON-Schema
 * via the `definition` "CapsuleManifestOut".
 */
export interface CapsuleManifestOut {
  manifest: CapsuleManifest;
  manifest_hash: string;
}
/**
 * This interface was referenced by `ApiDtos`'s JSON-Schema
 * via the `definition` "CapsuleManifest".
 */
export interface CapsuleManifest {
  capsule_id: string;
  capsule_variant: CapsuleVariant;
  case_id: string;
  created_at: string;
  data_mode?: DataMode;
  entrypoints?: {
    [k: string]: string | undefined;
  };
  /**
   * Packaged experiment summaries (added in 0.11)
   */
  experiments?: ExperimentSummary[];
  files: CapsuleFile[];
  fixture_hash?: string | null;
  limitations?: string[];
  /**
   * Capsule path of the negative-control oracle, listed in files (added in 0.11)
   */
  negative_control_oracle_path?: string | null;
  oracle_sha256: string;
  oracle_version?: string;
  /**
   * bugclone.portability.v1 document, also stored as app/portability.json (added in 0.11)
   */
  portability?: CapsulePortability | null;
  privacy: CapsulePrivacy;
  reference_signature_id?: string | null;
  run_id: string;
  runtime: CapsuleRuntime;
  schema_version?: "bugclone.capsule.v1";
  seed?: number | null;
  signature?: CapsuleSignature | null;
  source: CapsuleSource;
  tool_version: string;
  verdict: Verdict;
  verification: CapsuleVerification;
}
/**
 * An experiment packaged with the capsule (added in 0.11). The full ``ExperimentResult`` JSON is the
 * capsule file ``result_path``; a fault-injection experiment adds its ``bugclone.fault-events.v1`` log at
 * ``fault_events_path``. Both must be listed in ``CapsuleManifest.files``. ``strict_verdict`` is the
 * verification gate's verdict for the experiment; the capsule verdict is decided separately.
 *
 * This interface was referenced by `ApiDtos`'s JSON-Schema
 * via the `definition` "ExperimentSummary".
 */
export interface ExperimentSummary {
  confidence_interval?: [number, number] | null;
  experiment_id: string;
  fault_events_path?: string | null;
  fault_profile_fingerprint?: string | null;
  kind:
    | "flaky_repeat"
    | "fault_injection"
    | "cross_browser"
    | "event_order"
    | "fix_compare"
    | "differential"
    | "version_variant";
  match_count?: number;
  profile_fingerprint: string;
  result_path?: string | null;
  sample_count?: number;
  strict_verdict: string;
  variants?: ExperimentVariantResult[];
}
/**
 * One arm of a comparative experiment (added in 0.11): a browser engine (``cross_browser``), a source
 * revision (``differential``) or a dependency/runtime variant (``version_variant``), plus the
 * ``baseline`` arm. ``strict_verdict`` comes only from the verification gate
 * (``bugclone_oracle.aggregate_verification``) for this arm; the counts are the statistical view next to
 * it. A bug may be specific to one arm (FP-07): arms are judged separately, never pooled.
 *
 * This interface was referenced by `ApiDtos`'s JSON-Schema
 * via the `definition` "ExperimentVariantResult".
 */
export interface ExperimentVariantResult {
  blocked_reasons?: string[];
  confidence_interval?: [number, number] | null;
  kind?: "baseline" | "browser" | "revision" | "variant";
  match_count?: number;
  /**
   * baseline, a browser, a revision or a variant
   */
  name: string;
  negative_control?: "PASS" | "FAIL" | "NOT_RUN";
  /**
   * Exact browser/runtime profile of the arm
   */
  profile_fingerprint?: string | null;
  /**
   * Revision ref or variant spec of this arm
   */
  ref?: string | null;
  run_ids?: string[];
  sample_count?: number;
  /**
   * Verdict value of the gate for this arm
   */
  strict_verdict?: string;
}
/**
 * This interface was referenced by `ApiDtos`'s JSON-Schema
 * via the `definition` "CapsuleFile".
 */
export interface CapsuleFile {
  bytes: number;
  /**
   * Executed only by the BugClone replay safe runner
   */
  executable?: boolean;
  path: string;
  role?:
    | "manifest_doc"
    | "app_spec"
    | "launch_template"
    | "source_lock"
    | "source_archive"
    | "schema"
    | "fixture"
    | "negative_fixture"
    | "dataset_spec"
    | "oracle"
    | "test"
    | "evidence"
    | "report"
    | "readme"
    | "limitations"
    | "other";
  sha256: string;
}
/**
 * ``bugclone.portability.v1`` (FP-28, FT-24): what a replay on another host checks before it executes
 * anything. Field-for-field the document ``bugclone_capsule`` writes to ``app/portability.json``.
 *
 * This interface was referenced by `ApiDtos`'s JSON-Schema
 * via the `definition` "CapsulePortability".
 */
export interface CapsulePortability {
  /**
   * @minItems 1
   */
  adapters: [PortabilityAdapterRef, ...PortabilityAdapterRef[]];
  dependency_graph: PortabilityDependencyGraph;
  device_prerequisites?: PortabilityDevicePrerequisite[];
  event_scripts?: PortabilityEventScript[];
  fixture_sets?: PortabilityFixtureSet[];
  host_requirements?: string[];
  images?: PortabilityImageRef[];
  requires_model_provider?: false;
  run_profile: RunProfile;
  runner_image?: string | null;
  schema_version?: "bugclone.portability.v1";
  source: PortabilitySourcePin;
  /**
   * @minItems 1
   */
  support_profile_ids: [string, ...string[]];
}
/**
 * This interface was referenced by `ApiDtos`'s JSON-Schema
 * via the `definition` "PortabilityAdapterRef".
 */
export interface PortabilityAdapterRef {
  kind: "app" | "datastore" | "dependency" | "device";
  name: string;
  version: string;
}
/**
 * This interface was referenced by `ApiDtos`'s JSON-Schema
 * via the `definition` "PortabilityDependencyGraph".
 */
export interface PortabilityDependencyGraph {
  lockfiles?: PortabilityFileDigest[];
  services?: PortabilityServiceNode[];
  start_order?: string[];
}
/**
 * This interface was referenced by `ApiDtos`'s JSON-Schema
 * via the `definition` "PortabilityFileDigest".
 */
export interface PortabilityFileDigest {
  /**
   * Capsule path, or source path for lockfiles
   */
  path: string;
  /**
   * Lower-case hex; filled by the builder for capsule files
   */
  sha256?: string | null;
}
/**
 * This interface was referenced by `ApiDtos`'s JSON-Schema
 * via the `definition` "PortabilityServiceNode".
 */
export interface PortabilityServiceNode {
  depends_on?: string[];
  name: string;
  role: string;
}
/**
 * This interface was referenced by `ApiDtos`'s JSON-Schema
 * via the `definition` "PortabilityDevicePrerequisite".
 */
export interface PortabilityDevicePrerequisite {
  automation_driver: string;
  /**
   * Executables the host must provide
   */
  host_tools?: string[];
  image_ref?: string | null;
  os_version: string;
  platform: "android" | "ios" | "electron";
  profile_id: string;
}
/**
 * This interface was referenced by `ApiDtos`'s JSON-Schema
 * via the `definition` "PortabilityEventScript".
 */
export interface PortabilityEventScript {
  file: PortabilityFileDigest;
  id: string;
  protocol?: string;
}
/**
 * This interface was referenced by `ApiDtos`'s JSON-Schema
 * via the `definition` "PortabilityFixtureSet".
 */
export interface PortabilityFixtureSet {
  adapter_version?: string | null;
  /**
   * Service name of the datastore
   */
  datastore: string;
  /**
   * Canonical engine name, e.g. postgresql, mongodb, redis
   */
  engine: string;
  /**
   * @minItems 1
   */
  files: [PortabilityFileDigest, ...PortabilityFileDigest[]];
}
/**
 * This interface was referenced by `ApiDtos`'s JSON-Schema
 * via the `definition` "PortabilityImageRef".
 */
export interface PortabilityImageRef {
  build_context?: string | null;
  /**
   * sha256:<hex> when the reference is digest-pinned
   */
  digest?: string | null;
  dockerfile?: string | null;
  origin: "digest" | "tag" | "build";
  /**
   * Image reference as declared
   */
  ref?: string | null;
  service: string;
}
/**
 * This interface was referenced by `ApiDtos`'s JSON-Schema
 * via the `definition` "PortabilitySourcePin".
 */
export interface PortabilitySourcePin {
  commit?: string | null;
  kind: string;
  requires_authorized_checkout?: boolean;
  snapshot_sha256?: string | null;
  subdir?: string | null;
}
/**
 * This interface was referenced by `ApiDtos`'s JSON-Schema
 * via the `definition` "CapsulePrivacy".
 */
export interface CapsulePrivacy {
  findings_count?: number;
  gate?: ExportGate;
  scope?: string;
}
/**
 * This interface was referenced by `ApiDtos`'s JSON-Schema
 * via the `definition` "CapsuleRuntime".
 */
export interface CapsuleRuntime {
  adapter?: string | null;
  adapter_version?: string | null;
  images?: string[];
  profile?: RunProfile;
  runner_image?: string | null;
  support_profile_ids?: string[];
}
/**
 * This interface was referenced by `ApiDtos`'s JSON-Schema
 * via the `definition` "CapsuleSignature".
 */
export interface CapsuleSignature {
  algorithm?: "ed25519";
  key_id: string;
  value: string;
}
/**
 * This interface was referenced by `ApiDtos`'s JSON-Schema
 * via the `definition` "CapsuleSource".
 */
export interface CapsuleSource {
  commit?: string | null;
  kind: SourceKind;
  repo_uri_redacted?: string | null;
  requires_authorized_checkout?: boolean;
  snapshot_sha256?: string | null;
  source_included?: boolean;
}
/**
 * This interface was referenced by `ApiDtos`'s JSON-Schema
 * via the `definition` "CapsuleVerification".
 */
export interface CapsuleVerification {
  matched_replays?: number;
  negative_control?: "PASS" | "FAIL" | "NOT_RUN";
  total_replays?: number;
}
/**
 * This interface was referenced by `ApiDtos`'s JSON-Schema
 * via the `definition` "CapsuleOut".
 */
export interface CapsuleOut {
  artifact_id?: string | null;
  case_id: string;
  created_at: string;
  export_gate: ExportGate;
  id: string;
  manifest?: {
    [k: string]: unknown | undefined;
  } | null;
  manifest_hash?: string | null;
  pending_approval_id?: string | null;
  revoked?: boolean;
  run_id: string;
  variant: CapsuleVariant;
  verification_state: CapsuleVerificationState;
}
/**
 * This interface was referenced by `ApiDtos`'s JSON-Schema
 * via the `definition` "CaseArtifactOut".
 */
export interface CaseArtifactOut {
  artifact: ArtifactOut;
  case_id: string;
  role: ArtifactRole;
}
/**
 * This interface was referenced by `ApiDtos`'s JSON-Schema
 * via the `definition` "CaseAttach".
 */
export interface CaseAttach {
  artifact_id: string;
  locator?: {
    [k: string]: unknown | undefined;
  } | null;
  role: ArtifactRole;
}
/**
 * This interface was referenced by `ApiDtos`'s JSON-Schema
 * via the `definition` "CaseCreate".
 */
export interface CaseCreate {
  budgets?: Budgets | null;
  category?: CaseCategory;
  data_mode?: DataMode;
  description?: string | null;
  expected?: PredicateText | null;
  external_provider_allowed?: boolean;
  idempotency_key?: string | null;
  observed?: PredicateText | null;
  run_profile?: RunProfile;
  source_id?: string | null;
  title: string;
}
/**
 * Per case/run budget (NFR-07). Enforced before every activity start.
 *
 * This interface was referenced by `ApiDtos`'s JSON-Schema
 * via the `definition` "Budgets".
 */
export interface Budgets {
  max_candidates?: number;
  max_cost_usd?: number | null;
  max_llm_calls?: number;
  max_tokens?: number;
  wall_seconds?: number;
}
/**
 * Human statement of expected/observed behaviour. It is an observation, not a root cause.
 *
 * This interface was referenced by `ApiDtos`'s JSON-Schema
 * via the `definition` "PredicateText".
 */
export interface PredicateText {
  kind?: "predicate" | "text" | "value";
  text: string;
}
/**
 * This interface was referenced by `ApiDtos`'s JSON-Schema
 * via the `definition` "CaseOut".
 */
export interface CaseOut {
  artifact_count?: number;
  budgets: Budgets;
  category: CaseCategory;
  created_at: string;
  created_by: string;
  data_mode: DataMode;
  description_sanitized?: string | null;
  expected?: PredicateText | null;
  external_provider_allowed: boolean;
  id: string;
  latest_run_id?: string | null;
  latest_verdict?: Verdict | null;
  observed?: PredicateText | null;
  project_id: string;
  run_profile: RunProfile;
  source_id?: string | null;
  state: CaseState;
  title: string;
  updated_at: string;
  version: number;
}
/**
 * This interface was referenced by `ApiDtos`'s JSON-Schema
 * via the `definition` "CasePatch".
 */
export interface CasePatch {
  budgets?: Budgets | null;
  category?: CaseCategory | null;
  data_mode?: DataMode | null;
  description?: string | null;
  expected?: PredicateText | null;
  expected_version: number;
  observed?: PredicateText | null;
  source_id?: string | null;
  title?: string | null;
}
/**
 * ``POST /cases/{case_id}/conflicts/{conflict_id}/resolution`` (FT-06; added in 0.11).
 *
 * A human states which modality to trust (``both``: the discrepancy itself is the defect). The decision
 * is recorded as a ``REPORTED`` observation; it never sets a verdict. The author is the caller.
 *
 * This interface was referenced by `ApiDtos`'s JSON-Schema
 * via the `definition` "ConflictResolutionCreate".
 */
export interface ConflictResolutionCreate {
  idempotency_key: string;
  note?: string;
  trusted: "visual" | "machine" | "reported" | "both";
}
/**
 * The recorded resolution. ``id`` is the id of the ``REPORTED`` resolution observation.
 *
 * This interface was referenced by `ApiDtos`'s JSON-Schema
 * via the `definition` "ConflictResolutionOut".
 */
export interface ConflictResolutionOut {
  /**
   * Principal id of the human who resolved the conflict
   */
  author: string;
  case_id: string;
  conflict_id: string;
  created_at: string;
  /**
   * EvidenceConflict.fingerprint
   */
  fingerprint?: string | null;
  id: string;
  note?: string;
  trusted: "visual" | "machine" | "reported" | "both";
}
/**
 * This interface was referenced by `ApiDtos`'s JSON-Schema
 * via the `definition` "CoverageOut".
 */
export interface CoverageOut {
  campaign_id: string;
  metrics?: CoverageMetric[];
  notes?: string[];
  unsupported?: string[];
  unvisited?: string[];
}
/**
 * This interface was referenced by `ApiDtos`'s JSON-Schema
 * via the `definition` "CoverageMetric".
 */
export interface CoverageMetric {
  /**
   * None when the universe is unknown
   */
  denominator?: number | null;
  exclusions?: string[];
  metric_kind:
    "states" | "transitions" | "actions" | "roles" | "routes" | "endpoints" | "branches" | "lines";
  numerator: number;
  source?: "semantic_runner" | "openapi" | "ui_tree" | "instrumentation" | "unknown";
  universe_version?: string;
}
/**
 * This interface was referenced by `ApiDtos`'s JSON-Schema
 * via the `definition` "DatasetOut".
 */
export interface DatasetOut {
  candidates?: CandidateOut[];
  /**
   * Tables/relations metadata only, never raw values
   */
  graph?: {
    [k: string]: unknown | undefined;
  };
  report: DatasetReport;
  run_id: string;
}
/**
 * FR-35: no hiding of unreached reduction or failed checks.
 *
 * This interface was referenced by `ApiDtos`'s JSON-Schema
 * via the `definition` "DatasetReport".
 */
export interface DatasetReport {
  baseline_bytes?: number | null;
  baseline_rows?: number | null;
  cache_hits?: number;
  candidates?: CandidateMetrics[];
  coverage?: MinimizationCoverage;
  data_mode?: DataMode;
  final_bytes?: number | null;
  final_rows?: number | null;
  generator_version?: string | null;
  iterations?: number;
  limitations?: string[];
  reduction_ratio?: number | null;
  seed?: number | null;
  status?: "one_minimal" | "best_found" | "budget_exhausted" | "not_run" | "unsupported";
  synthetic?: boolean;
  unsupported_constraints?: string[];
}
/**
 * This interface was referenced by `ApiDtos`'s JSON-Schema
 * via the `definition` "CandidateMetrics".
 */
export interface CandidateMetrics {
  accepted?: boolean;
  bytes: number;
  cache_hit?: boolean;
  candidate_hash: string;
  constraint_state?: "ok" | "violations" | "unsupported";
  oracle_outcome?: string | null;
  origin: "reference" | "reduction" | "synthetic" | "mutation" | "negative_control";
  parent_hash?: string | null;
  row_count: number;
}
/**
 * This interface was referenced by `ApiDtos`'s JSON-Schema
 * via the `definition` "MinimizationCoverage".
 */
export interface MinimizationCoverage {
  one_minimal?: boolean;
  tested_removals?: number;
  total_removals?: number;
}
/**
 * What a structured case/project deletion removed, per store (§9.3, T-25). Recorded in the audit chain.
 *
 * This interface was referenced by `ApiDtos`'s JSON-Schema
 * via the `definition` "DeletionManifest".
 */
export interface DeletionManifest {
  bytes_removed?: number;
  done: boolean;
  notes?: string[];
  pending_reason?: string | null;
  revoked_tokens?: number;
  scope: "case" | "project";
  /**
   * Rows/objects removed per store
   */
  stores?: {
    [k: string]: number | undefined;
  };
  subject_id: string;
}
/**
 * This interface was referenced by `ApiDtos`'s JSON-Schema
 * via the `definition` "DownloadLinkOut".
 */
export interface DownloadLinkOut {
  expires_at: string;
  url: string;
}
/**
 * This interface was referenced by `ApiDtos`'s JSON-Schema
 * via the `definition` "ErrorBody".
 */
export interface ErrorBody {
  code: ErrorCode;
  details?: {
    [k: string]: unknown | undefined;
  };
  message: string;
  request_id?: string | null;
}
/**
 * This interface was referenced by `ApiDtos`'s JSON-Schema
 * via the `definition` "ErrorEnvelope".
 */
export interface ErrorEnvelope {
  error: ErrorBody;
}
/**
 * ``POST /cases/{case_id}/experiments`` (FP-07, FP-14, FP-15, BD-12, BD-13).
 *
 * Added in 0.11 (all optional; rules apply only to the new fields):
 *
 * * ``fault`` - the typed :class:`~bugclone_domain.models.faults.FaultProfile` of a ``fault_injection``
 *   experiment. ``fault_profile`` (free-form) stays accepted: when ``fault`` is absent the API validates
 *   ``fault_profile`` against ``FaultProfile`` and rejects a non-conforming one with 422. Setting both is
 *   an error.
 * * ``kind="version_variant"`` with ``variants`` - each entry ``<service>=<image>`` (pinned by tag or
 *   digest, never ``latest``) is one arm that replaces that service's image; the approved launch
 *   manifest is the baseline arm. Variant images go through the launch approval like any image.
 * * ``baseline_ref`` / ``variant_ref`` - pinned revisions (``source:<id>``, ``commit:<sha>``,
 *   ``snapshot:sha256:<hex>``) a ``differential`` experiment compares with identical fixtures and
 *   profile (BD-13); ``baseline_ref`` may also pin the baseline of ``version_variant``. Without
 *   ``baseline_ref`` the case's current revision is the baseline. A ``differential`` experiment without
 *   ``variant_ref`` has nothing to compare and ends ``BLOCKED``.
 *
 * This interface was referenced by `ApiDtos`'s JSON-Schema
 * via the `definition` "ExperimentCreate".
 */
export interface ExperimentCreate {
  attempts?: number;
  /**
   * Pinned baseline revision (added in 0.11)
   */
  baseline_ref?: string | null;
  browsers?: ("chromium" | "firefox" | "webkit")[];
  /**
   * Typed FP-14 fault profile (added in 0.11)
   */
  fault?: FaultProfile | null;
  fault_profile?: {
    [k: string]: unknown | undefined;
  };
  idempotency_key: string;
  kind:
    | "flaky_repeat"
    | "fault_injection"
    | "cross_browser"
    | "event_order"
    | "differential"
    | "version_variant";
  seeds?: number[];
  /**
   * Pinned revision to compare (added in 0.11)
   */
  variant_ref?: string | null;
  /**
   * version_variant arms, at most 8: '<service>=<pinned image>' (added in 0.11)
   */
  variants?: string[];
}
/**
 * This interface was referenced by `ApiDtos`'s JSON-Schema
 * via the `definition` "ExperimentOut".
 */
export interface ExperimentOut {
  /**
   * Requested number of attempts
   */
  attempts?: number | null;
  case_id: string;
  created_at: string;
  finished_at?: string | null;
  id: string;
  /**
   * Experiment kind as requested (ExperimentCreate.kind)
   */
  kind?: string | null;
  project_id?: string | null;
  result?: ExperimentResult | null;
  status: RunStatus;
}
/**
 * Result of an experiment (§19.4). Added in 0.11 (serialized only when set): ``variants`` - per-arm
 * results of comparative kinds; ``fault_events_artifact_id`` - the ``bugclone.fault-events.v1`` JSON
 * artifact of a fault-injection experiment.
 *
 * This interface was referenced by `ApiDtos`'s JSON-Schema
 * via the `definition` "ExperimentResult".
 */
export interface ExperimentResult {
  attempts?: AttemptSummary[];
  blocked_reasons?: string[];
  case_id: string;
  confidence_interval?: [number, number] | null;
  cost?: {
    [k: string]: unknown | undefined;
  };
  experiment_id: string;
  /**
   * bugclone.fault-events.v1 artifact (added in 0.11)
   */
  fault_events_artifact_id?: string | null;
  kind:
    | "flaky_repeat"
    | "fault_injection"
    | "cross_browser"
    | "event_order"
    | "fix_compare"
    | "differential"
    | "version_variant";
  match_count?: number;
  parameters?: {
    [k: string]: unknown | undefined;
  };
  profile_fingerprint: string;
  run_ids?: string[];
  sample_count?: number;
  strict_verdict: string;
  /**
   * Per-arm results (added in 0.11)
   */
  variants?: ExperimentVariantResult[];
}
/**
 * This interface was referenced by `ApiDtos`'s JSON-Schema
 * via the `definition` "AttemptSummary".
 */
export interface AttemptSummary {
  attempt: number;
  duration_ms?: number;
  evidence_refs?: string[];
  outcome: string;
  parameters?: {
    [k: string]: unknown | undefined;
  };
  seed?: number | null;
}
/**
 * This interface was referenced by `ApiDtos`'s JSON-Schema
 * via the `definition` "FindingOut".
 */
export interface FindingOut {
  actions?: {
    [k: string]: unknown | undefined;
  }[];
  actual: string;
  campaign_id: string;
  capsule_id?: string | null;
  case_id?: string | null;
  confidence: string;
  duplicate_of?: string | null;
  evidence_refs?: string[];
  expected: string;
  fingerprint: string;
  first_seen_at?: string | null;
  id: string;
  invariant_id?: string | null;
  invariant_version?: number | null;
  last_seen_at?: string | null;
  occurrence_count: number;
  /**
   * Latest reproduction run of case_id started for this finding (added in 0.11)
   */
  reproduction_run_id?: string | null;
  severity?: string | null;
  status: FindingStatus;
}
/**
 * This interface was referenced by `ApiDtos`'s JSON-Schema
 * via the `definition` "FindingReproduce".
 */
export interface FindingReproduce {
  idempotency_key: string;
}
/**
 * ``POST /discovery/findings/{id}/reproduce``: a deduplicated case/run handle or a pending approval (BD-17).
 *
 * ``status`` is ``QUEUED`` (a case exists and reproduction was enqueued), ``WAITING_APPROVAL``
 * (``approval_id`` must be decided by a human first) or ``DEDUPLICATED`` (an earlier request for the
 * same finding already owns ``case_id``/``run_id``; ``deduplicated`` is then true). It is a string,
 * not an enum, until the producing endpoint has shipped, so clients must tolerate further values.
 *
 * This interface was referenced by `ApiDtos`'s JSON-Schema
 * via the `definition` "FindingReproduceOut".
 */
export interface FindingReproduceOut {
  approval_id?: string | null;
  case_id?: string | null;
  deduplicated?: boolean;
  /**
   * The finding after the hand-off (added in 0.11)
   */
  finding?: FindingOut | null;
  finding_id: string;
  /**
   * Test plan of the reproduction run (added in 0.11)
   */
  plan_id?: string | null;
  run_id?: string | null;
  /**
   * QUEUED | WAITING_APPROVAL | DEDUPLICATED
   */
  status?: string;
}
/**
 * This interface was referenced by `ApiDtos`'s JSON-Schema
 * via the `definition` "FindingReview".
 */
export interface FindingReview {
  comment?: string | null;
  decision: "confirm_rule" | "expected_behavior" | "dismiss" | "duplicate" | "split";
  duplicate_of?: string | null;
}
/**
 * This interface was referenced by `ApiDtos`'s JSON-Schema
 * via the `definition` "FixProposalCreate".
 */
export interface FixProposalCreate {
  idempotency_key: string;
  max_context_files?: number;
  run_id: string;
}
/**
 * A review-only fix proposal (FP-17). ``PENDING`` until the generator reports, ``FAILED`` when it could not.
 *
 * This interface was referenced by `ApiDtos`'s JSON-Schema
 * via the `definition` "FixProposalOut".
 */
export interface FixProposalOut {
  case_id: string;
  created_at?: string | null;
  diff_artifact_id?: string | null;
  evidence_refs?: string[];
  /**
   * Proposed full file contents (JSON artifact)
   */
  files_artifact_id?: string | null;
  finished_at?: string | null;
  id: string;
  max_context_files?: number | null;
  rationale?: string;
  requires_approval_for_pr?: boolean;
  run_id: string;
  status: "PENDING" | "PROPOSED" | "NEEDS_INPUT" | "REJECTED" | "FAILED";
}
/**
 * This interface was referenced by `ApiDtos`'s JSON-Schema
 * via the `definition` "GithubIssueImport".
 */
export interface GithubIssueImport {
  idempotency_key?: string | null;
  issue_number: number;
  project_id: string;
  repo: string;
}
/**
 * This interface was referenced by `ApiDtos`'s JSON-Schema
 * via the `definition` "GithubIssuePublish".
 */
export interface GithubIssuePublish {
  capsule_id?: string | null;
  idempotency_key: string;
  issue_number: number;
  repo: string;
  run_id: string;
}
/**
 * ``POST /cases/{case_id}/visual-timeline/ground``: locate an expected text and/or a DOM selector.
 *
 * This interface was referenced by `ApiDtos`'s JSON-Schema
 * via the `definition` "GroundingRequest".
 */
export interface GroundingRequest {
  frame_id?: string | null;
  selector?: string | null;
  text?: string | null;
}
/**
 * Grounding result for the case. ``recorded``: the result was appended to the timeline's groundings.
 *
 * This interface was referenced by `ApiDtos`'s JSON-Schema
 * via the `definition` "GroundingResultOut".
 */
export interface GroundingResultOut {
  case_id: string;
  matches?: GroundingMatch[];
  query: GroundingQuery;
  reason?: string | null;
  recorded?: boolean;
  status: "FOUND" | "AMBIGUOUS" | "NOT_FOUND" | "BLOCKED";
}
/**
 * This interface was referenced by `ApiDtos`'s JSON-Schema
 * via the `definition` "GroundingMatch".
 */
export interface GroundingMatch {
  /**
   * @minItems 4
   * @maxItems 4
   */
  bbox: [number, number, number, number];
  element?: DomElement | null;
  evidence: EvidenceLink;
  frame_id: string;
  matched_text: string;
  observation_ids: string[];
  score: number;
}
/**
 * One element of a DOM snapshot. ``line`` is the 1-based line of its start tag.
 *
 * This interface was referenced by `ApiDtos`'s JSON-Schema
 * via the `definition` "DomElement".
 */
export interface DomElement {
  depth?: number;
  element_id?: string | null;
  index: number;
  label?: string | null;
  line: number;
  own_text?: boolean;
  path: string;
  role?: string | null;
  selector: string;
  tag: string;
  testid?: string | null;
  text_sanitized?: string;
}
/**
 * Where an observation comes from: the artifact and an exact locator into it (FR-08).
 *
 * This interface was referenced by `ApiDtos`'s JSON-Schema
 * via the `definition` "EvidenceLink".
 */
export interface EvidenceLink {
  artifact_id: string;
  locator: Locator;
  /**
   * ArtifactRole value of the source artifact
   */
  role: string;
}
/**
 * Expected text and/or a DOM selector to locate; ``frame_id`` restricts the search to one frame.
 *
 * This interface was referenced by `ApiDtos`'s JSON-Schema
 * via the `definition` "GroundingQuery".
 */
export interface GroundingQuery {
  frame_id?: string | null;
  selector?: string | null;
  text?: string | null;
}
/**
 * This interface was referenced by `ApiDtos`'s JSON-Schema
 * via the `definition` "HealthOut".
 */
export interface HealthOut {
  build_version: string;
  status?: "ok";
}
/**
 * This interface was referenced by `ApiDtos`'s JSON-Schema
 * via the `definition` "IntegrationConfig".
 */
export interface IntegrationConfig {
  enabled?: boolean;
  /**
   * Reference (env:NAME / file:path / keyring:name)
   */
  secret_ref?: string | null;
  /**
   * Non-secret settings
   */
  settings?: {
    [k: string]: unknown | undefined;
  };
  webhook_secret_ref?: string | null;
}
/**
 * This interface was referenced by `ApiDtos`'s JSON-Schema
 * via the `definition` "IntegrationOut".
 */
export interface IntegrationOut {
  enabled: boolean;
  has_secret?: boolean;
  last_test_ok?: boolean | null;
  live_verified?: boolean;
  project_id: string;
  provider: string;
  settings?: {
    [k: string]: unknown | undefined;
  };
}
/**
 * ``POST /projects/{project_id}/integrations/{provider}/publish`` (FP-21, FP-22; moved to the domain in 0.11).
 *
 * Publishes the sanitized report of ``run_id`` to one target. The wire form is unchanged.
 *
 * This interface was referenced by `ApiDtos`'s JSON-Schema
 * via the `definition` "IntegrationPublishRequest".
 */
export interface IntegrationPublishRequest {
  capsule_id?: string | null;
  idempotency_key: string;
  run_id: string;
  target: IssueCommentTarget | CheckRunTarget | ChatMessageTarget;
}
/**
 * One BugClone comment (created or updated in place) on an issue / ticket.
 *
 * This interface was referenced by `ApiDtos`'s JSON-Schema
 * via the `definition` "IssueCommentTarget".
 */
export interface IssueCommentTarget {
  /**
   * GitHub owner/repo or GitLab project path
   */
  container?: string | null;
  /**
   * Issue number (GitHub), IID (GitLab), key (Jira) or identifier (Linear)
   */
  item: string;
  kind?: "issue_comment";
  provider: "github" | "gitlab" | "jira" | "linear";
}
/**
 * A GitHub check run on a commit.
 *
 * This interface was referenced by `ApiDtos`'s JSON-Schema
 * via the `definition` "CheckRunTarget".
 */
export interface CheckRunTarget {
  conclusion?: "success" | "failure" | "neutral" | "action_required" | "skipped";
  details_url?: string | null;
  head_sha: string;
  kind?: "check_run";
  name?: string;
  provider?: "github";
  repo: string;
}
/**
 * A Slack message (channel id for ``chat.postMessage``; none means the incoming webhook).
 *
 * This interface was referenced by `ApiDtos`'s JSON-Schema
 * via the `definition` "ChatMessageTarget".
 */
export interface ChatMessageTarget {
  /**
   * Channel id for chat.postMessage; None = incoming webhook
   */
  channel?: string | null;
  kind?: "chat_message";
  provider?: "slack";
}
/**
 * This interface was referenced by `ApiDtos`'s JSON-Schema
 * via the `definition` "IntegrationTestOut".
 */
export interface IntegrationTestOut {
  detail: string;
  ok: boolean;
  provider: string;
  scopes?: string[];
}
/**
 * This interface was referenced by `ApiDtos`'s JSON-Schema
 * via the `definition` "InvariantCreate".
 */
export interface InvariantCreate {
  spec: InvariantSpec;
}
/**
 * This interface was referenced by `ApiDtos`'s JSON-Schema
 * via the `definition` "InvariantSpec".
 */
export interface InvariantSpec {
  /**
   * API/UI checks over observations
   */
  checks?: (
    | HttpStatusCheck
    | JsonFieldCheck
    | CompareCheck
    | UiVisibleCheck
    | UiTextCheck
    | SqlValueCheck
    | CommandExitCheck
    | CommandJsonCheck
    | NoMarkerCheck
  )[];
  description?: string;
  invariant_id: string;
  negative_control_recipe?: string | null;
  observation_requests?: {
    [k: string]: HttpRequestSpec | undefined;
  };
  provenance: InvariantProvenance;
  review_status?: InvariantReviewStatus;
  scope: "ui" | "api" | "store" | "event";
  severity?: "low" | "medium" | "high" | "critical";
  /**
   * read-only store checks
   */
  store_predicates?: ScopedPredicate[];
  time_window_ms?: number | null;
  tolerance?: number | null;
  version?: number;
}
/**
 * A business/failure condition evaluated per row of ``scope_table``.
 *
 * ``quantifier='exists'``: at least one scope row satisfies it (failure trigger);
 * ``'forall'``: every scope row satisfies it (domain rule). ``negate`` flips it, which is how
 * negative-control fixtures are generated (the trigger must NOT hold anywhere).
 *
 * This interface was referenced by `ApiDtos`'s JSON-Schema
 * via the `definition` "ScopedPredicate".
 */
export interface ScopedPredicate {
  description?: string | null;
  id: string;
  negate?: boolean;
  predicate:
    | CmpPred
    | InPred
    | RegexPred
    | NullPred
    | UniquePred
    | DateRangePred
    | TransitionPred
    | BoolPred;
  quantifier?: "exists" | "forall";
  scope_table?: string | null;
}
/**
 * This interface was referenced by `ApiDtos`'s JSON-Schema
 * via the `definition` "CmpPred".
 */
export interface CmpPred {
  kind?: "cmp";
  left: ColExpr | LitExpr | AggExpr | ArithExpr | LenExpr;
  op: "eq" | "ne" | "lt" | "le" | "gt" | "ge";
  right: ColExpr | LitExpr | AggExpr | ArithExpr | LenExpr;
}
/**
 * This interface was referenced by `ApiDtos`'s JSON-Schema
 * via the `definition` "ColExpr".
 */
export interface ColExpr {
  column: string;
  kind?: "col";
  table: string;
}
/**
 * This interface was referenced by `ApiDtos`'s JSON-Schema
 * via the `definition` "LitExpr".
 */
export interface LitExpr {
  kind?: "lit";
  value: unknown;
}
/**
 * Aggregate over child rows of ``table`` linked to the scope row via foreign key ``via_fk``.
 *
 * This interface was referenced by `ApiDtos`'s JSON-Schema
 * via the `definition` "AggExpr".
 */
export interface AggExpr {
  column?: string | null;
  fn: "sum" | "count" | "min" | "max";
  kind?: "agg";
  table: string;
  via_fk: string;
}
/**
 * This interface was referenced by `ApiDtos`'s JSON-Schema
 * via the `definition` "ArithExpr".
 */
export interface ArithExpr {
  kind?: "arith";
  left: ColExpr | LitExpr | AggExpr | ArithExpr | LenExpr;
  op: "add" | "sub" | "mul";
  right: ColExpr | LitExpr | AggExpr | ArithExpr | LenExpr;
}
/**
 * This interface was referenced by `ApiDtos`'s JSON-Schema
 * via the `definition` "LenExpr".
 */
export interface LenExpr {
  arg: ColExpr | LitExpr | AggExpr | ArithExpr | LenExpr;
  kind?: "len";
}
/**
 * This interface was referenced by `ApiDtos`'s JSON-Schema
 * via the `definition` "InPred".
 */
export interface InPred {
  expr: ColExpr | LitExpr | AggExpr | ArithExpr | LenExpr;
  kind?: "in";
  /**
   * @minItems 1
   * @maxItems 1000
   */
  values: [unknown, ...unknown[]];
}
/**
 * This interface was referenced by `ApiDtos`'s JSON-Schema
 * via the `definition` "RegexPred".
 */
export interface RegexPred {
  expr: ColExpr | LitExpr | AggExpr | ArithExpr | LenExpr;
  kind?: "regex";
  max_length?: number;
  pattern: string;
}
/**
 * This interface was referenced by `ApiDtos`'s JSON-Schema
 * via the `definition` "NullPred".
 */
export interface NullPred {
  expr: ColExpr | LitExpr | AggExpr | ArithExpr | LenExpr;
  kind: "is_null" | "not_null";
}
/**
 * This interface was referenced by `ApiDtos`'s JSON-Schema
 * via the `definition` "UniquePred".
 */
export interface UniquePred {
  /**
   * @minItems 1
   */
  columns: [string, ...string[]];
  kind?: "unique";
  table: string;
}
/**
 * This interface was referenced by `ApiDtos`'s JSON-Schema
 * via the `definition` "DateRangePred".
 */
export interface DateRangePred {
  expr: ColExpr | LitExpr | AggExpr | ArithExpr | LenExpr;
  kind?: "date_range";
  max?: string | null;
  min?: string | null;
}
/**
 * This interface was referenced by `ApiDtos`'s JSON-Schema
 * via the `definition` "TransitionPred".
 */
export interface TransitionPred {
  allowed: [string, string][];
  column: string;
  kind?: "transition";
  table: string;
}
/**
 * This interface was referenced by `ApiDtos`'s JSON-Schema
 * via the `definition` "BoolPred".
 */
export interface BoolPred {
  /**
   * @minItems 1
   */
  args: [
    (
      | CmpPred
      | InPred
      | RegexPred
      | NullPred
      | UniquePred
      | DateRangePred
      | TransitionPred
      | BoolPred
    ),
    ...(
      | CmpPred
      | InPred
      | RegexPred
      | NullPred
      | UniquePred
      | DateRangePred
      | TransitionPred
      | BoolPred
    )[],
  ];
  kind: "and" | "or" | "not";
}
/**
 * This interface was referenced by `ApiDtos`'s JSON-Schema
 * via the `definition` "InvariantOut".
 */
export interface InvariantOut {
  /**
   * APPROVE_INVARIANT approval of this version, if one was opened (added in 0.11)
   */
  approval_id?: string | null;
  approved_by?: string | null;
  created_at: string;
  created_by: string;
  id: string;
  invariant_id: string;
  project_id: string;
  review_status: string;
  spec: InvariantSpec;
  version: number;
}
/**
 * ``POST /cases/{case_id}/visual-timeline/corrections`` (FP-09 manual correction).
 *
 * ``replace_text`` needs ``text``; ``set_bbox`` needs ``bbox`` (normalized ``(x0, y0, x1, y1)``); the
 * author is the caller. The API answers with the updated timeline.
 *
 * This interface was referenced by `ApiDtos`'s JSON-Schema
 * via the `definition` "ManualCorrectionCreate".
 */
export interface ManualCorrectionCreate {
  action: "confirm" | "reject" | "replace_text" | "set_bbox";
  bbox?: [number, number, number, number] | null;
  idempotency_key?: string | null;
  observation_id: string;
  reason?: string;
  text?: string | null;
}
/**
 * ``GET /artifacts/{id}/masked-view``: a JSON dataset/evidence artifact as the caller's role may see it.
 *
 * Field values classified above the role's ``max_visible_level`` are masked (never hashed); ``secret`` values
 * are always masked. Callers without ``artifact:restricted-read`` see only ``public`` fields of restricted
 * artifacts.
 *
 * This interface was referenced by `ApiDtos`'s JSON-Schema
 * via the `definition` "MaskedArtifactViewOut".
 */
export interface MaskedArtifactViewOut {
  artifact_id: string;
  content?: {
    [k: string]: unknown | undefined;
  };
  mask: "redact" | "type_only" | "drop";
  masked_fields?: MaskedFieldOut[];
  max_visible_level: FieldLevel;
  notes?: string[];
  project_id: string;
  role?: Role | null;
  truncated?: boolean;
}
/**
 * This interface was referenced by `ApiDtos`'s JSON-Schema
 * via the `definition` "MaskedFieldOut".
 */
export interface MaskedFieldOut {
  column: string;
  level: FieldLevel;
  table: string;
  values_masked?: number;
}
/**
 * ``GET /me``: the calling principal plus everything that decides what it may do (FR-01, FP-25).
 *
 * Effective rights are the intersection of the principal's roles and the token's scopes; the UI uses
 * this only to hide controls, the server enforces independently.
 *
 * Roles shape: ``system_roles`` is a list of deployment-wide role names (``operator``, ...);
 * ``project_roles`` maps a project id to the principal's :class:`~bugclone_domain.enums.Role` there
 * (``{"prj_1": "developer"}``). A scope value this client does not know (a newer server) is moved to
 * ``unknown_scopes`` instead of failing the whole response (added in 0.11); clients treat unknown
 * scopes as granting nothing.
 *
 * This interface was referenced by `ApiDtos`'s JSON-Schema
 * via the `definition` "MeOut".
 */
export interface MeOut {
  auth_method?: "token" | "oidc" | "system";
  disabled?: boolean;
  display_name: string;
  id: string;
  is_bootstrap_admin?: boolean;
  kind: PrincipalKind;
  /**
   * project_id -> role
   */
  project_roles?: {
    [k: string]: Role | undefined;
  };
  subject: string;
  /**
   * Deployment-wide roles, e.g. operator
   */
  system_roles?: string[];
  /**
   * Projects the token is restricted to; null = every project of the principal
   */
  token_project_ids?: string[] | null;
  /**
   * Scopes of the presented token
   */
  token_scopes?: Scope[];
  /**
   * Token scopes this client version does not know (added in 0.11)
   */
  unknown_scopes?: string[];
}
/**
 * This interface was referenced by `ApiDtos`'s JSON-Schema
 * via the `definition` "MemberOut".
 */
export interface MemberOut {
  additional_scopes?: Scope[];
  display_name?: string | null;
  principal_id: string;
  project_id: string;
  role: Role;
}
/**
 * This interface was referenced by `ApiDtos`'s JSON-Schema
 * via the `definition` "MemberSet".
 */
export interface MemberSet {
  additional_scopes?: Scope[];
  principal_id: string;
  role: Role;
}
/**
 * Rendered overlays (``Overlay.artifact_id`` serves each PNG) and the differences they show.
 *
 * This interface was referenced by `ApiDtos`'s JSON-Schema
 * via the `definition` "OverlayOut".
 */
export interface OverlayOut {
  case_id: string;
  differences?: VisualDifference[];
  notes?: string[];
  overlays?: Overlay[];
}
/**
 * Expected (reference) vs actual frame: pixel regions and OCR text differences.
 *
 * ``comparable`` is false for frames of different dimensions (frames are never resized).
 *
 * This interface was referenced by `ApiDtos`'s JSON-Schema
 * via the `definition` "VisualDifference".
 */
export interface VisualDifference {
  actual: EvidenceLink;
  actual_frame_id: string;
  comparable: boolean;
  compared_pixels?: number | null;
  /**
   * Stored diff PNG artifact
   */
  diff_artifact_id?: string | null;
  /**
   * Worker-local diff PNG; API: file name only
   */
  diff_image_path?: string | null;
  diff_ratio?: number | null;
  differing_pixels?: number | null;
  expected: EvidenceLink;
  expected_frame_id: string;
  id: string;
  identical?: boolean | null;
  masks?: [number, number, number, number][];
  reason?: string | null;
  regions?: [number, number, number, number][];
  text_differences?: TextDifference[];
  threshold?: number;
}
/**
 * This interface was referenced by `ApiDtos`'s JSON-Schema
 * via the `definition` "TextDifference".
 */
export interface TextDifference {
  actual?: string | null;
  actual_bbox?: [number, number, number, number] | null;
  expected?: string | null;
  expected_bbox?: [number, number, number, number] | null;
  kind: "changed" | "missing" | "extra";
}
/**
 * A PNG copy of a frame with outlined boxes (see ``legend``) and shaded masks.
 *
 * This interface was referenced by `ApiDtos`'s JSON-Schema
 * via the `definition` "Overlay".
 */
export interface Overlay {
  /**
   * Stored overlay PNG artifact
   */
  artifact_id?: string | null;
  boxes: number;
  frame_id: string;
  legend?: {
    [k: string]: string | undefined;
  };
  /**
   * Worker-local overlay PNG; API responses carry only its file name
   */
  path: string;
}
/**
 * ``POST /cases/{case_id}/visual-timeline/overlays``: render overlays of frames (empty = every frame of
 * the timeline) with masks, optionally after a new expected/actual comparison.
 *
 * This interface was referenced by `ApiDtos`'s JSON-Schema
 * via the `definition` "OverlayRequest".
 */
export interface OverlayRequest {
  compare?: VisualCompareRequest | null;
  /**
   * @maxItems 50
   */
  frame_ids?: string[];
  idempotency_key?: string | null;
  /**
   * @maxItems 32
   */
  masks?: [number, number, number, number][];
}
/**
 * Expected (reference) frame vs actual frame, with dynamic-region masks (normalized boxes).
 *
 * This interface was referenced by `ApiDtos`'s JSON-Schema
 * via the `definition` "VisualCompareRequest".
 */
export interface VisualCompareRequest {
  actual_frame_id: string;
  expected_frame_id: string;
  /**
   * @maxItems 32
   */
  masks?: [number, number, number, number][];
  /**
   * Per-channel difference tolerated as equal
   */
  threshold?: number;
}
/**
 * Cursor pagination envelope (limit default 20, max 100). `items` holds the DTO named by the endpoint; pass `next_cursor` as `cursor` to fetch the next page; null means the last page. Cursors are opaque.
 *
 * This interface was referenced by `ApiDtos`'s JSON-Schema
 * via the `definition` "Page".
 */
export interface Page {
  items: unknown[];
  next_cursor?: string | null;
}
/**
 * A human-edited or human-written TestPlan submitted for approval.
 *
 * This interface was referenced by `ApiDtos`'s JSON-Schema
 * via the `definition` "PlanSubmit".
 */
export interface PlanSubmit {
  plan: TestPlan;
}
/**
 * This interface was referenced by `ApiDtos`'s JSON-Schema
 * via the `definition` "PrincipalOut".
 */
export interface PrincipalOut {
  disabled?: boolean;
  display_name: string;
  id: string;
  kind: PrincipalKind;
  subject: string;
}
/**
 * This interface was referenced by `ApiDtos`'s JSON-Schema
 * via the `definition` "ProjectCreate".
 */
export interface ProjectCreate {
  name: string;
  policy?: ProjectPolicy | null;
  profile?: RunProfile;
  slug?: string | null;
}
/**
 * This interface was referenced by `ApiDtos`'s JSON-Schema
 * via the `definition` "ProjectPolicy".
 */
export interface ProjectPolicy {
  allow_private_source_export?: boolean;
  allowed_profiles?: RunProfile[];
  allowed_providers?: string[];
  budgets?: Budgets;
  build_egress_allowlist?: string[];
  capture_origin_allowlist?: string[];
  /**
   * Per-project data policy: field classification, masked views, download approval, secret uploads (FP-32, FT-23; added in 0.10). Absent = no field masking and no download approval.
   */
  data_governance?: DataGovernancePolicy | null;
  default_profile?: RunProfile;
  external_provider_allowed?: boolean;
  limits?: ResourceLimits;
  max_concurrent_runs?: number;
  policy_version?: number;
  require_hardened?: boolean;
  retention?: RetentionPolicy;
  uploads?: UploadLimits;
}
/**
 * Per-project data policy (FP-32, FT-23).
 *
 * * ``field_classifications`` classify dataset columns; unclassified columns get ``default_field_level``.
 * * ``masked_views`` configure what each role sees of classified values (``DEFAULT_MASKED_VIEWS`` otherwise).
 * * ``download_approval_classifications``: downloading an artifact of one of these classifications needs a
 *   single-use ``DOWNLOAD_ARTIFACT`` approval bound to the artifact, its content hash and the requester.
 * * ``secret_upload_action``: what happens to an upload whose privacy scan finds credentials
 *   (``SECRET_FINDING_KINDS``): ``restrict`` keeps it ``PROJECT_RESTRICTED`` and blocked from external use,
 *   ``reject`` refuses it (422) and removes the quarantined bytes.
 *
 * This interface was referenced by `ApiDtos`'s JSON-Schema
 * via the `definition` "DataGovernancePolicy".
 */
export interface DataGovernancePolicy {
  default_field_level?: FieldLevel;
  download_approval_classifications?: DataClassification[];
  /**
   * @maxItems 5000
   */
  field_classifications?: FieldClassification[];
  /**
   * @maxItems 5
   */
  masked_views?: MaskedView[];
  secret_upload_action?: "restrict" | "reject";
}
/**
 * Classification of one dataset column (``store``/``table``/``column``; ``*`` matches any store or table).
 *
 * This interface was referenced by `ApiDtos`'s JSON-Schema
 * via the `definition` "FieldClassification".
 */
export interface FieldClassification {
  column: string;
  level: FieldLevel;
  note?: string;
  /**
   * Datastore/service name or *
   */
  store?: string;
  /**
   * Table name as written in fixtures, or *
   */
  table: string;
}
/**
 * What one project role sees of classified fields in evidence views.
 *
 * Values classified above ``max_visible_level`` are masked with ``mask``: ``redact`` replaces the value by
 * ``[MASKED:<level>]``, ``type_only`` by ``<type>``, ``drop`` removes the field. A mask never contains a hash
 * or any other derivative of the value (§9.3). ``secret`` values are masked for every role.
 *
 * This interface was referenced by `ApiDtos`'s JSON-Schema
 * via the `definition` "MaskedView".
 */
export interface MaskedView {
  mask?: "redact" | "type_only" | "drop";
  max_visible_level?: "public" | "internal" | "sensitive";
  role: Role;
}
/**
 * Sandbox limits (NFR-06).
 *
 * This interface was referenced by `ApiDtos`'s JSON-Schema
 * via the `definition` "ResourceLimits".
 */
export interface ResourceLimits {
  cpu_cores?: number;
  disk_mib?: number;
  memory_mib?: number;
  pids?: number;
  ttl_seconds?: number;
}
/**
 * §9.3 defaults: restricted 7 days, sanitized 30 days, metadata/audit 90 days.
 *
 * This interface was referenced by `ApiDtos`'s JSON-Schema
 * via the `definition` "RetentionPolicy".
 */
export interface RetentionPolicy {
  metadata_days?: number;
  restricted_days?: number;
  sanitized_days?: number;
}
/**
 * NFR-08.
 *
 * This interface was referenced by `ApiDtos`'s JSON-Schema
 * via the `definition` "UploadLimits".
 */
export interface UploadLimits {
  max_archive_entries?: number;
  max_archive_expanded_mib?: number;
  max_case_mib?: number;
  max_file_mib?: number;
  max_image_megapixels?: number;
  /**
   * PDFs with more pages are rejected before any page is decoded (added in 0.9)
   */
  max_pdf_pages?: number;
  max_video_frames?: number;
  max_video_seconds?: number;
}
/**
 * This interface was referenced by `ApiDtos`'s JSON-Schema
 * via the `definition` "ProjectOut".
 */
export interface ProjectOut {
  created_at: string;
  id: string;
  my_role?: Role | null;
  name: string;
  owner_id: string;
  policy: ProjectPolicy;
  policy_version: number;
  slug: string;
  status: ProjectStatus;
  version: number;
}
/**
 * This interface was referenced by `ApiDtos`'s JSON-Schema
 * via the `definition` "ProjectPatch".
 */
export interface ProjectPatch {
  name?: string | null;
  policy?: ProjectPolicy | null;
}
/**
 * An outbound integration publication (issue comment, check run, chat message, pull request) (FP-21).
 *
 * This interface was referenced by `ApiDtos`'s JSON-Schema
 * via the `definition` "PublicationOut".
 */
export interface PublicationOut {
  approval_id?: string | null;
  case_id?: string | null;
  created_at: string;
  destination: string;
  error?: string | null;
  id: string;
  kind: string;
  project_id: string;
  provider: string;
  published_at?: string | null;
  receipt?: {
    [k: string]: unknown | undefined;
  } | null;
  run_id?: string | null;
  spec_hash: string;
  /**
   * PENDING_APPROVAL | QUEUED | PUBLISHED | FAILED | REJECTED
   */
  status: string;
  subject_ref?: string | null;
}
/**
 * ``POST /fix-proposals/{id}/pull-request``: request an approval-gated *draft* pull request (FP-17).
 *
 * This interface was referenced by `ApiDtos`'s JSON-Schema
 * via the `definition` "PullRequestCreate".
 */
export interface PullRequestCreate {
  base: string;
  head_branch: string;
  idempotency_key: string;
  /**
   * owner/name
   */
  repo: string;
  title?: string | null;
}
/**
 * This interface was referenced by `ApiDtos`'s JSON-Schema
 * via the `definition` "ReadyOut".
 */
export interface ReadyOut {
  dependencies?: {
    [k: string]: boolean | undefined;
  };
  ready: boolean;
}
/**
 * This interface was referenced by `ApiDtos`'s JSON-Schema
 * via the `definition` "ReplayRequest".
 */
export interface ReplayRequest {
  idempotency_key: string;
  profile?: RunProfile;
  repetitions?: number | null;
  /**
   * Required for SOURCE_REFERENCE capsules
   */
  source_id?: string | null;
}
/**
 * This interface was referenced by `ApiDtos`'s JSON-Schema
 * via the `definition` "ReportOut".
 */
export interface ReportOut {
  budget?: BudgetUsage;
  case_id: string;
  dataset?: DatasetReport | null;
  evidence_refs?: string[];
  export_gate: ExportGate;
  fix_verdict: FixVerdict;
  hypotheses?: Hypothesis[];
  kind: RunKind;
  limitations?: string[];
  observations?: Observation[];
  oracle_results?: OracleResult[];
  plan_id?: string | null;
  privacy_report?: {
    [k: string]: unknown | undefined;
  };
  reference_signature_id?: string | null;
  root_cause: RootCauseAssessment;
  run_id: string;
  status: RunStatus;
  summary: string;
  verdict: Verdict | null;
  verification: VerificationSummary;
}
/**
 * This interface was referenced by `ApiDtos`'s JSON-Schema
 * via the `definition` "OracleResult".
 */
export interface OracleResult {
  assertions?: AssertionResult[];
  candidate_hash?: string | null;
  duration_ms?: number;
  evidence_refs?: string[];
  infrastructure_ok?: boolean;
  is_negative_control?: boolean;
  normalization_applied?: string[];
  notes?: string[];
  observed_signature?: FailureSignature | null;
  outcome: OracleOutcome;
  preconditions_pass?: boolean;
  reference_signature_id?: string | null;
  run_id: string;
  run_index?: number;
  schema_version?: "bugclone.oracle-result.v1";
}
/**
 * This interface was referenced by `ApiDtos`'s JSON-Schema
 * via the `definition` "AssertionResult".
 */
export interface AssertionResult {
  actual?: unknown;
  evidence_id?: string | null;
  expected?: unknown;
  id: string;
  message?: string;
  passed: boolean;
  phase: "precondition" | "expected";
}
/**
 * This interface was referenced by `ApiDtos`'s JSON-Schema
 * via the `definition` "FailureSignature".
 */
export interface FailureSignature {
  error_code?: string | null;
  failed_check_ids?: string[];
  http_status?: number | null;
  kind: string;
  operation_id?: string | null;
  predicate?: string | null;
  stable_markers?: string[];
}
/**
 * This interface was referenced by `ApiDtos`'s JSON-Schema
 * via the `definition` "VerificationSummary".
 */
export interface VerificationSummary {
  match_rate?: number | null;
  matched_replays?: number;
  negative_control?: "PASS" | "FAIL" | "NOT_RUN";
  outcomes?: OracleOutcome[];
  reasons?: string[];
  total_replays?: number;
  verdict?: Verdict;
}
/**
 * This interface was referenced by `ApiDtos`'s JSON-Schema
 * via the `definition` "RetentionRunCreate".
 */
export interface RetentionRunCreate {
  /**
   * Report what would be deleted without deleting anything
   */
  dry_run?: boolean;
}
/**
 * Result of one execution of the retention policy for a project (§9.3, FP-32).
 *
 * This interface was referenced by `ApiDtos`'s JSON-Schema
 * via the `definition` "RetentionRunOut".
 */
export interface RetentionRunOut {
  artifacts_deleted?: number;
  /**
   * Due artifacts still used by live runs
   */
  artifacts_kept_in_use?: number;
  audit_event_id?: string | null;
  bytes_removed?: number;
  cutoffs?: {
    [k: string]: string | undefined;
  };
  dry_run: boolean;
  finished_at: string;
  metadata_rows_pruned?: {
    [k: string]: number | undefined;
  };
  project_id: string;
  /**
   * Due artifacts left for the next run (batch limit)
   */
  remaining_due?: number;
  started_at: string;
}
/**
 * RunSpecRequest.
 *
 * This interface was referenced by `ApiDtos`'s JSON-Schema
 * via the `definition` "RunCreate".
 */
export interface RunCreate {
  budgets?: Budgets | null;
  data_mode?: DataMode | null;
  idempotency_key: string;
  kind?: RunKind;
  plan_id?: string | null;
  profile?: RunProfile | null;
  reason?: string | null;
  reference_dataset_artifact_id?: string | null;
}
/**
 * This interface was referenced by `ApiDtos`'s JSON-Schema
 * via the `definition` "RunEventOut".
 */
export interface RunEventOut {
  event_type: RunEventType;
  occurred_at: string;
  payload?: {
    [k: string]: unknown | undefined;
  };
  run_id: string;
  seq: number;
  stage?: Stage | null;
  state?: RunStatus | null;
}
/**
 * This interface was referenced by `ApiDtos`'s JSON-Schema
 * via the `definition` "RunOut".
 */
export interface RunOut {
  attempt_no?: number;
  budget?: BudgetUsage;
  capsule_id?: string | null;
  case_id: string;
  created_at: string;
  created_by: string;
  export_gate?: ExportGate;
  finished_at?: string | null;
  fix_verdict?: FixVerdict;
  id: string;
  kind: RunKind;
  next_poll_seconds?: number;
  parent_run_id?: string | null;
  pending_approval_id?: string | null;
  progress?: RunProgress;
  project_id: string;
  root_cause?: RootCauseAssessment;
  run_spec_id?: string | null;
  started_at?: string | null;
  status: RunStatus;
  verdict?: Verdict | null;
  version?: number;
  waiting_reason?: string | null;
  workflow_id: string;
}
/**
 * This interface was referenced by `ApiDtos`'s JSON-Schema
 * via the `definition` "RunProgress".
 */
export interface RunProgress {
  done?: number;
  message?: string | null;
  stage?: Stage | null;
  total?: number | null;
}
/**
 * ``POST /runs/{id}/resume``: continue a ``WAITING_INPUT`` run after the missing input was supplied.
 *
 * This interface was referenced by `ApiDtos`'s JSON-Schema
 * via the `definition` "RunResume".
 */
export interface RunResume {
  /**
   * What was supplied (audited, sanitized)
   */
  reason?: string;
}
/**
 * This interface was referenced by `ApiDtos`'s JSON-Schema
 * via the `definition` "RunRetry".
 */
export interface RunRetry {
  idempotency_key: string;
  reason: string;
}
/**
 * This interface was referenced by `ApiDtos`'s JSON-Schema
 * via the `definition` "ScheduleCreate".
 */
export interface ScheduleCreate {
  cron: string;
  enabled?: boolean;
  severity_threshold?: "low" | "medium" | "high" | "critical";
  spec: DiscoverySpec;
}
/**
 * This interface was referenced by `ApiDtos`'s JSON-Schema
 * via the `definition` "ScheduleOut".
 */
export interface ScheduleOut {
  approval_status: ApprovalStatus;
  created_at: string;
  cron: string;
  enabled: boolean;
  id: string;
  next_run_at?: string | null;
  project_id: string;
  severity_threshold: string;
  spec: DiscoverySpec;
}
/**
 * ``GET /capsules/signing-key``: the public half of the deployment's capsule signing key (added in 0.11).
 *
 * ``fingerprint_sha256`` is the lower-case hex sha256 of the raw 32-byte Ed25519 public key and
 * ``key_id`` is ``"sha256:" + fingerprint_sha256`` - the value of ``CapsuleSignature.key_id``. The
 * private key never leaves the orchestrator's home.
 *
 * This interface was referenced by `ApiDtos`'s JSON-Schema
 * via the `definition` "SigningKeyOut".
 */
export interface SigningKeyOut {
  algorithm?: "ed25519";
  fingerprint_sha256: string;
  key_id: string;
  /**
   * SubjectPublicKeyInfo PEM
   */
  public_key_pem: string;
}
/**
 * This interface was referenced by `ApiDtos`'s JSON-Schema
 * via the `definition` "SourceCreate".
 */
export interface SourceCreate {
  adapter_id?: string | null;
  commit?: string | null;
  include_uncommitted?: boolean;
  kind: SourceKind;
  license_note?: string | null;
  ref?: string | null;
  /**
   * Local checkout path (local profile only)
   */
  repo_path?: string | null;
  repo_uri?: string | null;
  snapshot_artifact_id?: string | null;
  /**
   * Relative app directory inside the repository
   */
  subdir?: string | null;
}
/**
 * This interface was referenced by `ApiDtos`'s JSON-Schema
 * via the `definition` "SourceOut".
 */
export interface SourceOut {
  adapter_id?: string | null;
  commit_sha?: string | null;
  created_at: string;
  id: string;
  kind: SourceKind;
  license_note?: string | null;
  project_id: string;
  repo_uri_redacted?: string | null;
  snapshot_artifact_id?: string | null;
  snapshot_sha256?: string | null;
  subdir?: string | null;
}
/**
 * This interface was referenced by `ApiDtos`'s JSON-Schema
 * via the `definition` "TokenCreate".
 */
export interface TokenCreate {
  expires_in_days?: number;
  kind?: PrincipalKind;
  name: string;
  project_ids?: string[];
  role?: Role;
  scopes?: Scope[];
}
/**
 * This interface was referenced by `ApiDtos`'s JSON-Schema
 * via the `definition` "TokenOut".
 */
export interface TokenOut {
  expires_at: string;
  id: string;
  name: string;
  principal_id: string;
  revoked_at?: string | null;
  scopes: Scope[];
  /**
   * Plaintext, returned exactly once on creation
   */
  token?: string | null;
}
/**
 * This interface was referenced by `ApiDtos`'s JSON-Schema
 * via the `definition` "VerifyFixRequest".
 */
export interface VerifyFixRequest {
  idempotency_key: string;
  source_id: string;
}
/**
 * This interface was referenced by `ApiDtos`'s JSON-Schema
 * via the `definition` "VisualComparisonOut".
 */
export interface VisualComparisonOut {
  actual_artifact_id?: string | null;
  case_id: string;
  conclusion?: "DIFFERENT" | "SAME" | "INCONCLUSIVE";
  diff_artifact_id?: string | null;
  dom_differences?: string[];
  expected_artifact_id?: string | null;
  notes?: string[];
  pixel_diff_ratio?: number | null;
  regions?: {
    [k: string]: unknown | undefined;
  }[];
  viewport?: [number, number] | null;
}
/**
 * ``GET /cases/{case_id}/visual-timeline`` (FP-09; added in 0.11).
 *
 * ``NOT_BUILT``: the case has no visual evidence yet or no build was requested; ``PENDING``: a build is
 * queued or running; ``READY``: ``timeline`` holds the document; ``FAILED``: ``reason`` says why. In
 * ``timeline`` the worker-local ``*_path`` fields carry only file names; images are served through the
 * ``*artifact_id`` fields.
 *
 * This interface was referenced by `ApiDtos`'s JSON-Schema
 * via the `definition` "VisualTimelineOut".
 */
export interface VisualTimelineOut {
  case_id: string;
  reason?: string | null;
  status: "NOT_BUILT" | "PENDING" | "READY" | "FAILED";
  timeline?: VisualTimeline | null;
  /**
   * Stored bugclone.visual-timeline.v1 JSON
   */
  timeline_artifact_id?: string | null;
  updated_at?: string | null;
}
/**
 * The visual laboratory document of one case (``bugclone.visual-timeline.v1``).
 *
 * This interface was referenced by `ApiDtos`'s JSON-Schema
 * via the `definition` "VisualTimeline".
 */
export interface VisualTimeline {
  capabilities?: CapabilityReport[];
  case_id: string;
  corrections?: ManualCorrection[];
  differences?: VisualDifference[];
  dom_artifact_id?: string | null;
  dom_elements?: DomElement[];
  dom_matches?: DomMatch[];
  frames?: TimelineFrame[];
  groundings?: GroundingResult[];
  notes?: string[];
  observations?: VisualObservation[];
  overlays?: Overlay[];
  schema_version?: "bugclone.visual-timeline.v1";
  truncated?: boolean;
}
/**
 * A human review of one observation (FP-09 manual correction). ``author`` is a principal id.
 *
 * ``confirm`` -> ``CONFIRMED``; ``reject`` -> excluded from grounding, DOM correlation and exported
 * facts; ``replace_text`` (needs ``text``) -> sanitized new text; ``set_bbox`` (needs ``bbox``) -> new box.
 *
 * This interface was referenced by `ApiDtos`'s JSON-Schema
 * via the `definition` "ManualCorrection".
 */
export interface ManualCorrection {
  action: "confirm" | "reject" | "replace_text" | "set_bbox";
  author: string;
  bbox?: [number, number, number, number] | null;
  observation_id: string;
  reason?: string;
  text?: string | null;
}
/**
 * An OCR line correlated with a DOM-snapshot element.
 *
 * This interface was referenced by `ApiDtos`'s JSON-Schema
 * via the `definition` "DomMatch".
 */
export interface DomMatch {
  element: DomElement;
  evidence: EvidenceLink;
  match: "exact" | "contains" | "tokens";
  observation_id: string;
  score: number;
}
/**
 * One image on the case timeline: a reference screenshot (expected), a screenshot or a video keyframe.
 *
 * This interface was referenced by `ApiDtos`'s JSON-Schema
 * via the `definition` "TimelineFrame".
 */
export interface TimelineFrame {
  /**
   * Source artifact (the screenshot, or the video of a keyframe)
   */
  artifact_id: string;
  evidence: EvidenceLink;
  frame_index?: number | null;
  height: number;
  id: string;
  /**
   * Stored frame image (screenshots: the source artifact; keyframes: a derived PNG artifact)
   */
  image_artifact_id?: string | null;
  /**
   * Worker-local image file; API responses carry only its file name
   */
  image_path: string;
  kind: "reference" | "screenshot" | "keyframe";
  label?: string | null;
  /**
   * OK | BLOCKED | FAILED | TIMEOUT | SKIPPED
   */
  ocr_status?: string | null;
  time_ms?: number | null;
  width: number;
}
/**
 * ``FOUND`` | ``AMBIGUOUS`` (several equally good regions or selector elements) | ``NOT_FOUND`` |
 * ``BLOCKED`` (no frame could be OCR-ed: the tool is missing; ``reason`` says why).
 *
 * This interface was referenced by `ApiDtos`'s JSON-Schema
 * via the `definition` "GroundingResult".
 */
export interface GroundingResult {
  matches?: GroundingMatch[];
  query: GroundingQuery;
  reason?: string | null;
  status: "FOUND" | "AMBIGUOUS" | "NOT_FOUND" | "BLOCKED";
}
/**
 * An observation on a frame. ``status`` tracks manual review (FP-09 manual correction).
 *
 * This interface was referenced by `ApiDtos`'s JSON-Schema
 * via the `definition` "VisualObservation".
 */
export interface VisualObservation {
  bbox?: [number, number, number, number] | null;
  confidence?: number | null;
  confidence_class?: ConfidenceClass;
  data?: {
    [k: string]: unknown | undefined;
  };
  evidence: EvidenceLink;
  frame_id: string;
  id: string;
  kind: "ocr_text" | "dom_element";
  status?: "auto" | "confirmed" | "rejected" | "corrected";
  text_sanitized: string;
  /**
   * per-word boxes (empty after a correction)
   */
  word_boxes?: OcrWord[];
}
/**
 * One recognised word with its normalized ``(x0, y0, x1, y1)`` box (used for region grounding).
 *
 * This interface was referenced by `ApiDtos`'s JSON-Schema
 * via the `definition` "OcrWord".
 */
export interface OcrWord {
  /**
   * @minItems 4
   * @maxItems 4
   */
  bbox: [number, number, number, number];
  confidence: number;
  text: string;
}
/**
 * ``POST /integrations/{provider}/webhooks`` acknowledgement (FP-22, FT-17).
 *
 * The signature is verified before anything else. ``duplicate``: the delivery id was seen before and
 * nothing was processed again; ``ignored``: the event type is not handled. Providers that expect a
 * specific body (e.g. a URL-verification challenge) receive it instead; such bodies parse as
 * ``accepted``. An empty response body also means ``accepted``.
 *
 * This interface was referenced by `ApiDtos`'s JSON-Schema
 * via the `definition` "WebhookAck".
 */
export interface WebhookAck {
  /**
   * True when status is accepted (set by the API)
   */
  accepted?: boolean | null;
  delivery_id?: string | null;
  provider?: string | null;
  reason?: string | null;
  receipt_id?: string | null;
  status?: "accepted" | "duplicate" | "ignored";
}
/**
 * This interface was referenced by `ApiDtos`'s JSON-Schema
 * via the `definition` "WorkerOut".
 */
export interface WorkerOut {
  active_leases?: number;
  active_sandboxes?: number;
  capabilities?: string[];
  heartbeat_age_seconds: number;
  id: string;
  kind: string;
  pool: string;
  reason?: string | null;
  state: "healthy" | "degraded" | "unhealthy" | "draining";
}
/**
 * This interface was referenced by `ApiDtos`'s JSON-Schema
 * via the `definition` "WorkerPoolOut".
 */
export interface WorkerPoolOut {
  capacity?: number;
  pool_id: string;
  queue_depth?: number;
  workers: WorkerOut[];
}
