/**
 * Public API types for the UI: the generated DTOs plus a few local contracts that are not (yet)
 * exported to /schemas/api. Every local type is listed under "Contract gaps" in the README.
 */
export * from "@/lib/api/types.gen";

import type {
  ApprovalType,
  OracleOutcome,
  PrincipalOut,
  Role,
  RunEventType,
  RunStatus,
  Scope,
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

/** GET /me returns PrincipalOut "+ roles"; the role shape is not part of the exported schema. */
export interface MeOut extends PrincipalOut {
  roles?: Record<string, Role> | Array<{ project_id: string; role: Role }>;
  scopes?: Scope[];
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
