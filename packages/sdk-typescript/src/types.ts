/**
 * Public API types. Everything published in /schemas/api is generated (./generated/api-types.ts).
 * The hand-written types below cover contracts that bugclone_domain defines but does not export
 * to /schemas/api yet; they are listed under "Contract gaps" in the README.
 */
import type { PrincipalOut } from "./generated/api-types.js";

export type * from "./generated/api-types.js";

/** `bugclone_domain.enums.ErrorCode` (stable error envelope codes, Master spec §10.1). */
export const ERROR_CODES = [
  "INVALID_REQUEST",
  "UNAUTHENTICATED",
  "FORBIDDEN",
  "POLICY_DENIED",
  "NOT_FOUND",
  "CONFLICT",
  "IDEMPOTENCY_CONFLICT",
  "VERSION_CONFLICT",
  "PAYLOAD_TOO_LARGE",
  "VALIDATION_FAILED",
  "UNSUPPORTED_MEDIA",
  "QUOTA_EXCEEDED",
  "BACKEND_UNAVAILABLE",
  "APPROVAL_REQUIRED",
  "APPROVAL_EXPIRED",
  "APPROVAL_SCOPE_MISMATCH",
  "UNSUPPORTED_CONSTRAINT",
  "UNSUPPORTED_PROFILE",
  "BUDGET_EXHAUSTED",
  "DEPENDENCY_MISMATCH",
  "INTEGRITY_ERROR",
  "ENGINE_ERROR",
  "SCHEMA_MISMATCH",
  "INTERNAL",
] as const;
export type ErrorCode = (typeof ERROR_CODES)[number];

/** `bugclone_domain.errors.ErrorBody`. */
export interface ErrorBody {
  code: string;
  message: string;
  request_id?: string | null;
  details?: Record<string, unknown>;
}

/** `bugclone_domain.errors.ErrorEnvelope`: every non-2xx API response body. */
export interface ErrorEnvelope {
  error: ErrorBody;
}

/** `bugclone_domain.models.approvals.ApprovalDecision` (`POST /approvals/{id}/decide`). */
export interface ApprovalDecision {
  decision: "approve" | "reject";
  /** The scope hash the human actually reviewed. */
  reviewed_scope_hash: string;
  comment?: string | null;
}

/** `bugclone_domain.models.api.Page[T]`: cursor pagination envelope. */
export interface Page<T> {
  items: T[];
  next_cursor?: string | null;
}

/** `GET /me`: principal plus its roles (guide §7: "PrincipalOut + roles"). */
export type MeOut = PrincipalOut & {
  roles?: Record<string, string> | Array<Record<string, unknown>> | null;
  scopes?: string[];
};

/** `POST /projects/{id}/audit-exports` acknowledgement. */
export interface AuditExportOut {
  id?: string | null;
  status?: string | null;
  artifact_id?: string | null;
  approval_id?: string | null;
  event_count?: number | null;
  [key: string]: unknown;
}

/** `POST /discovery/findings/{id}/reproduce`: deduplicated case/run handle or pending approval. */
export interface FindingReproduceOut {
  finding_id?: string | null;
  case_id?: string | null;
  run_id?: string | null;
  approval_id?: string | null;
  status?: string | null;
  deduplicated?: boolean;
  [key: string]: unknown;
}

/** `POST /integrations/{provider}/webhooks` acknowledgement. */
export interface WebhookAck {
  accepted?: boolean | null;
  receipt_id?: string | null;
  [key: string]: unknown;
}

/** Request bodies whose `idempotency_key` the SDK fills in when omitted. */
export type WithOptionalKey<T> = Omit<T, "idempotency_key"> & { idempotency_key?: string | null };

/** Terminal run states (`bugclone_domain.state.RUN_TERMINAL`). */
export const RUN_TERMINAL_STATUSES = ["COMPLETED", "CANCELLED", "FAILED", "BUDGET_EXHAUSTED", "POLICY_DENIED"] as const;

/** Terminal campaign states (`bugclone_domain.state.CAMPAIGN_TERMINAL`). */
export const CAMPAIGN_TERMINAL_STATUSES = [
  "COMPLETED",
  "CANCELLED",
  "FAILED",
  "BUDGET_EXHAUSTED",
  "POLICY_DENIED",
] as const;
