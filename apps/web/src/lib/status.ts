// SPDX-License-Identifier: Apache-2.0
/**
 * Status → visual tone. Process status and quality verdict are separate axes (§7.1): a finished run
 * is never shown as a success by itself — only a verified verdict gets the "ok" tone.
 */
export type Tone = "neutral" | "info" | "ok" | "warn" | "danger" | "accent";

export type EnumKind =
  | "runStatus"
  | "verdict"
  | "outcome"
  | "approvalStatus"
  | "approvalType"
  | "artifactStatus"
  | "caseState"
  | "exportGate"
  | "capsuleState"
  | "level"
  | "workerState"
  | "campaignStatus"
  | "findingStatus"
  | "fixVerdict"
  | "rootCause"
  | "factKind"
  | "confidence"
  | "hypothesisState"
  | "stage"
  | "eventType"
  | "category"
  | "dataMode"
  | "profile"
  | "runKind"
  | "role"
  | "projectStatus"
  | "sourceKind"
  | "auditOutcome"
  | "conclusion"
  | "fixStatus"
  | "publicationStatus"
  | "invariantStatus"
  | "trustVerdict"
  | "negativeControl";

const TONES: Partial<Record<EnumKind, Record<string, Tone>>> = {
  // A passing negative control means the control arm did NOT fail (the oracle is discriminating).
  negativeControl: { PASS: "ok", FAIL: "danger", NOT_RUN: "neutral" },
  runStatus: {
    DRAFT: "neutral",
    QUEUED: "info",
    INGESTING: "info",
    PLANNING: "info",
    WAITING_APPROVAL: "warn",
    WAITING_INPUT: "warn",
    PROVISIONING: "info",
    BASELINE: "info",
    SEARCHING: "info",
    VERIFYING: "info",
    PACKAGING: "info",
    RETRYING: "warn",
    CANCELLING: "warn",
    COMPLETED: "neutral",
    CANCELLED: "neutral",
    FAILED: "danger",
    BUDGET_EXHAUSTED: "warn",
    POLICY_DENIED: "danger",
  },
  verdict: {
    VERIFIED_REPRODUCTION: "ok",
    SYMPTOM_REPRODUCED: "info",
    CANDIDATE: "warn",
    FLAKY: "warn",
    INCONCLUSIVE: "warn",
    NO_REPRODUCTION: "neutral",
    HYPOTHESIS_ONLY: "neutral",
    NEEDS_INPUT: "warn",
    NOT_EVALUATED: "neutral",
  },
  outcome: {
    MATCHED_FAILURE: "accent",
    PASS: "ok",
    DIFFERENT_FAILURE: "warn",
    INCONCLUSIVE: "warn",
    TIMEOUT: "warn",
    INFRA_ERROR: "danger",
    POLICY_DENIED: "danger",
    CANCELLED: "neutral",
  },
  approvalStatus: {
    PENDING: "warn",
    APPROVED: "ok",
    REJECTED: "danger",
    EXPIRED: "neutral",
    CONSUMED: "neutral",
    SUPERSEDED: "neutral",
  },
  artifactStatus: {
    QUARANTINED: "warn",
    VALIDATED: "ok",
    REJECTED: "danger",
    PUBLISHED: "ok",
    REVOKED: "neutral",
    DELETED: "neutral",
  },
  caseState: {
    DRAFT: "neutral",
    NEEDS_INPUT: "warn",
    READY: "info",
    IN_PROGRESS: "info",
    CLOSED: "neutral",
    DELETING: "warn",
    DELETED: "neutral",
  },
  exportGate: { PASSED: "ok", BLOCKED: "danger", NEEDS_REVIEW: "warn", NOT_RUN: "neutral" },
  capsuleState: { VERIFIED: "ok", QUALIFIED: "warn", BLOCKED: "danger", PENDING: "neutral" },
  level: { supported: "ok", experimental: "warn", unsupported: "neutral", blocked: "danger" },
  workerState: { healthy: "ok", degraded: "warn", unhealthy: "danger", draining: "neutral" },
  campaignStatus: {
    WAITING_APPROVAL: "warn",
    WAITING_INPUT: "warn",
    PAUSED: "warn",
    CANCELLING: "warn",
    COMPLETED: "neutral",
    CANCELLED: "neutral",
    FAILED: "danger",
    BUDGET_EXHAUSTED: "warn",
    POLICY_DENIED: "danger",
    DRAFT: "neutral",
  },
  findingStatus: {
    VERIFIED_DEFECT: "danger",
    CANDIDATE: "warn",
    NEEDS_ORACLE_REVIEW: "warn",
    FLAKY: "warn",
    INCONCLUSIVE: "warn",
    INFRA_ERROR: "danger",
  },
  fixVerdict: { VERIFIED_ON_PATCH: "ok", REGRESSION_FOUND: "danger", INCONCLUSIVE: "warn", NOT_TESTED: "neutral" },
  rootCause: { SUPPORTED_BY_EXPERIMENT: "info" },
  factKind: { OBSERVED: "info", CONFLICT: "warn", MISSING: "warn" },
  confidence: { CONFIRMED: "ok", LIKELY: "info", UNCERTAIN: "neutral" },
  hypothesisState: { SUPPORTED: "info", REFUTED: "neutral", HYPOTHESIS: "neutral", UNKNOWN: "neutral" },
  auditOutcome: { allowed: "ok", denied: "warn", error: "danger" },
  conclusion: { DIFFERENT: "warn", SAME: "ok", INCONCLUSIVE: "neutral" },
  // A proposed patch is never "ok": only a fix-verification run can verify it (FP-17).
  fixStatus: { PENDING: "info", PROPOSED: "info", NEEDS_INPUT: "warn", REJECTED: "neutral", FAILED: "danger" },
  publicationStatus: { AWAITING_APPROVAL: "warn", QUEUED: "info", PUBLISHED: "ok", FAILED: "danger", REJECTED: "neutral", EXPIRED: "neutral" },
  invariantStatus: { PROPOSED: "warn", APPROVED: "ok", REJECTED: "neutral", SUPERSEDED: "neutral" },
  trustVerdict: {
    trusted_builtin: "ok",
    trusted_pinned: "ok",
    approved_unpinned: "warn",
    approval_required: "warn",
    rejected: "danger",
  },
};

const DEFAULT_TONE: Partial<Record<EnumKind, Tone>> = { campaignStatus: "info" };

export function toneFor(kind: EnumKind, value: string | null | undefined): Tone {
  if (!value) return "neutral";
  return TONES[kind]?.[value] ?? DEFAULT_TONE[kind] ?? "neutral";
}
