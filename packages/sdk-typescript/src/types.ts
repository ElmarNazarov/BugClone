/**
 * Public API types. Every contract published in /schemas/api is generated (./generated/api-types.ts),
 * including `ErrorEnvelope`, `ErrorBody`, `ErrorCode`, `ApprovalDecision`, `MeOut`, `AuditExportOut`,
 * `FindingReproduceOut` and `WebhookAck`. Hand-written here: the generic `Page<T>` (JSON Schema
 * cannot carry the type parameter), runtime constants, request-body helpers, and the response shapes
 * the API serves that /schemas/api does not publish yet (bottom of this file).
 */
import type {
  AdapterOut,
  CapabilityReport,
  CapsuleManifest,
  ErrorCode,
  FixProposalOut,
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

// ------------------------------------------------------------------------------- contract gaps
// Shapes the API serves that `/schemas/api` does not publish yet (see "Contract gaps" in the README).
// They mirror `bugclone_sdk.models` and `apps/api` and are replaced by generated types once published.
/** `GET /capsules/{id}/manifest`: the manifest (paths, hashes, verdict, privacy gate) and its hash. */
export interface CapsuleManifestOut {
  manifest_hash?: string | null;
  manifest: CapsuleManifest;
}

/** Fix proposal states served by `/fix-proposals` (`PENDING` while queued, `FAILED` when the generator failed). */
export const FIX_PROPOSAL_STATUSES = ["PENDING", "PROPOSED", "NEEDS_INPUT", "REJECTED", "FAILED"] as const;
/** States after which a proposal no longer changes on its own (`waitForFixProposal` stops there). */
export const FIX_PROPOSAL_FINAL_STATUSES = ["PROPOSED", "NEEDS_INPUT", "REJECTED", "FAILED"] as const;
/** Open on purpose: the API may add states, and the generated literal lacks the queue states. */
export type FixProposalStatus = (typeof FIX_PROPOSAL_STATUSES)[number] | (string & {});

/** `/fix-proposals` responses: the generated `FixProposalOut` plus the queue fields the API serves. */
export interface FixProposalRecord extends Omit<FixProposalOut, "status"> {
  status: FixProposalStatus;
  files_artifact_id?: string | null;
  max_context_files?: number;
  created_at?: string | null;
  finished_at?: string | null;
}

/** `POST /fix-proposals/{id}/pull-request`: a draft PR target (opened only after a human approval). */
export interface PullRequestCreate {
  /** GitHub `owner/repo`. */
  repo: string;
  base: string;
  head_branch: string;
  title?: string | null;
  idempotency_key: string;
}

/** One BugClone comment on an issue or ticket. */
export interface IssueCommentTarget {
  kind: "issue_comment";
  provider: "github" | "gitlab" | "jira" | "linear";
  /** GitHub `owner/repo` or GitLab project path. */
  container?: string | null;
  /** Issue number, IID, key or identifier. */
  item: string;
}

/** A GitHub check run on a commit. */
export interface CheckRunTarget {
  kind: "check_run";
  provider?: "github";
  repo: string;
  /** 40 lowercase hex characters. */
  head_sha: string;
  name?: string;
  conclusion?: "success" | "failure" | "neutral" | "action_required" | "skipped";
  details_url?: string | null;
}

/** A Slack message (`channel` for `chat.postMessage`; none means the incoming webhook). */
export interface ChatMessageTarget {
  kind: "chat_message";
  provider?: "slack";
  channel?: string | null;
}

export type PublishTarget = IssueCommentTarget | CheckRunTarget | ChatMessageTarget;

/** `POST /projects/{id}/integrations/{provider}/publish`: publish a terminal run's sanitized report. */
export interface IntegrationPublishRequest {
  run_id: string;
  target: PublishTarget;
  capsule_id?: string | null;
  idempotency_key: string;
}

/** An outbound publication (report comment, check run, chat message or draft PR) and its state. */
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

/**
 * `POST /adapters/validate`: `AdapterOut` plus the trust evidence. `approval_id` is set (HTTP 202)
 * when an allow-listed but unpinned adapter needs an `INSTALL_ADAPTER` approval a human decides.
 */
export interface AdapterValidationOut extends AdapterOut {
  distribution?: string | null;
  distribution_version?: string | null;
  trust_verdict?: string | null;
  trust_reason?: string | null;
  approval_id?: string | null;
  problems?: string[];
  reports?: CapabilityReport[];
}

/** A visual-comparison mask: a normalized box `[x0, y0, x1, y1]` (0..1) or the string `"x0,y0,x1,y1"`. */
export type VisualMask = readonly [number, number, number, number] | string;

/** Severities accepted by the findings filter. */
export const FINDING_SEVERITIES = ["low", "medium", "high", "critical"] as const;
export type FindingSeverity = (typeof FINDING_SEVERITIES)[number];
