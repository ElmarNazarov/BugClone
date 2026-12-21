// SPDX-License-Identifier: Apache-2.0
/**
 * Public API types. Every contract published in /schemas/api is generated (./generated/api-types.ts),
 * including the contracts 0.11 shapes (`CapsuleManifestOut`, `FixProposalOut`, `PullRequestCreate`,
 * `IntegrationPublishRequest` and its targets, `PublicationOut`, `AdapterValidationOut`,
 * `FindingReproduceOut`, `SigningKeyOut`, the visual laboratory DTOs, `EvidenceConflict`,
 * `ConflictResolution*`, `FaultProfile`, `RunResume`, `MaskedArtifactViewOut`, `RetentionRunOut`).
 * Hand-written here: the generic `Page<T>` (JSON Schema cannot carry the type parameter), runtime
 * constants, request-body helpers and SDK aliases kept for backwards compatibility.
 */
import type {
  ConflictResolutionCreate,
  ErrorCode,
  FixProposalOut,
  IntegrationPublishRequest,
  Page as PageEnvelope,
} from "./generated/api-types.js";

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

// ------------------------------------------------------------------------------- list pages
/** Anything with `items` and `next_cursor`: a `Page<T>` or a `ListPage<T>` (what `paginate` accepts). */
export interface PageLike<T> {
  readonly items: readonly T[];
  readonly next_cursor?: string | null | undefined;
}

/**
 * One page of a list that historically was a plain array (tokens, members, case artifacts, case
 * approvals, run events): still an array, plus non-enumerable `items` and `next_cursor`, so
 * existing callers keep iterating and `JSON.stringify` still writes an array.
 */
export type ListPage<T> = T[] & { readonly items: T[]; readonly next_cursor: string | null };

// ------------------------------------------------------------------------------- SDK aliases
/** Fix proposal states (`FixProposalOut.status`): `PENDING` while queued, `FAILED` when the generator failed. */
export type FixProposalStatus = FixProposalOut["status"];
/** Every fix proposal state, in lifecycle order. */
export const FIX_PROPOSAL_STATUSES = [
  "PENDING",
  "PROPOSED",
  "NEEDS_INPUT",
  "REJECTED",
  "FAILED",
] as const satisfies readonly FixProposalStatus[];
/** States after which a proposal no longer changes on its own (`waitForFixProposal` stops there). */
export const FIX_PROPOSAL_FINAL_STATUSES = [
  "PROPOSED",
  "NEEDS_INPUT",
  "REJECTED",
  "FAILED",
] as const satisfies readonly FixProposalStatus[];

/** `/fix-proposals` responses: the generated `FixProposalOut` (name kept from 0.10 for compatibility). */
export type FixProposalRecord = FixProposalOut;

/** Where `publishReport` sends a report: an issue comment, a GitHub check run or a Slack message. */
export type PublishTarget = IntegrationPublishRequest["target"];

/** Decisions a human can make on an evidence conflict (`ConflictResolutionCreate.trusted`). */
export type ConflictTrust = ConflictResolutionCreate["trusted"];
export const CONFLICT_TRUST = ["visual", "machine", "reported", "both"] as const satisfies readonly ConflictTrust[];

/** A visual-comparison mask: a normalized box `[x0, y0, x1, y1]` (0..1) or the string `"x0,y0,x1,y1"`. */
export type VisualMask = readonly [number, number, number, number] | string;

/** Severities accepted by the findings filter. */
export const FINDING_SEVERITIES = ["low", "medium", "high", "critical"] as const;
export type FindingSeverity = (typeof FINDING_SEVERITIES)[number];
