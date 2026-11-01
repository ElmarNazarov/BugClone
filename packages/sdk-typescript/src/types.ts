/**
 * Public API types. Every contract published in /schemas/api is generated (./generated/api-types.ts),
 * including `ErrorEnvelope`, `ErrorBody`, `ErrorCode`, `ApprovalDecision`, `MeOut`, `AuditExportOut`,
 * `FindingReproduceOut` and `WebhookAck`. Hand-written here: the generic `Page<T>` (JSON Schema
 * cannot carry the type parameter), runtime constants and request-body helpers.
 */
import type { ErrorCode, Page as PageEnvelope } from "./generated/api-types.js";

export type * from "./generated/api-types.js";

/**
 * `bugclone_domain.enums.ErrorCode` as a runtime list. `satisfies` rejects codes the schema does not
 * know; tests/config.test.ts checks that no schema code is missing.
 */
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
] as const satisfies readonly ErrorCode[];

/** `bugclone_domain.models.api.Page[T]`: the generated `Page` envelope with typed `items`. */
export interface Page<T = unknown> extends Omit<PageEnvelope, "items"> {
  items: T[];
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
