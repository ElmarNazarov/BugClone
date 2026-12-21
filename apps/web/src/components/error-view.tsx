// SPDX-License-Identifier: Apache-2.0
"use client";

import { AppLink } from "@/components/link";
import { Button, Notice } from "@/components/ui";
import { type MessageKey } from "@/i18n/core";
import { useI18n } from "@/i18n/provider";
import { ApiError } from "@/lib/api/client";

export function errorTitleKey(error: unknown): MessageKey {
  if (!(error instanceof ApiError)) return "error.title";
  switch (error.code) {
    case "NETWORK_ERROR":
      return "error.network";
    case "UNAUTHENTICATED":
      return "error.unauthenticated";
    case "APPROVAL_REQUIRED":
      return "error.approvalRequired";
    case "POLICY_DENIED":
      return "error.policyDenied";
    case "FORBIDDEN":
    case "APPROVAL_EXPIRED":
    case "APPROVAL_SCOPE_MISMATCH":
      return "error.forbidden";
    case "NOT_FOUND":
      return "error.notFound";
    case "CONFLICT":
    case "VERSION_CONFLICT":
    case "IDEMPOTENCY_CONFLICT":
      return "error.conflict";
    case "VALIDATION_FAILED":
    case "INVALID_REQUEST":
    case "UNSUPPORTED_MEDIA":
    case "SCHEMA_MISMATCH":
      return "error.validation";
    case "PAYLOAD_TOO_LARGE":
      return "error.tooLarge";
    case "QUOTA_EXCEEDED":
    case "BUDGET_EXHAUSTED":
      return "error.quota";
    case "UNSUPPORTED_CONSTRAINT":
    case "UNSUPPORTED_PROFILE":
      return "error.unsupported";
    case "DEPENDENCY_MISMATCH":
      return "error.dependencyMismatch";
    case "BACKEND_UNAVAILABLE":
      return "error.backendUnavailable";
    case "UNEXPECTED_RESPONSE":
      return "error.unexpected";
    default:
      return error.status === 404 ? "error.notFound" : "error.title";
  }
}

function stringList(value: unknown): string[] {
  return Array.isArray(value) ? value.filter((v): v is string => typeof v === "string" && v.trim() !== "") : [];
}

/**
 * Exact, human-readable blocking reasons from an error envelope (FP-31: "human-readable exact
 * blocked reasons"): `details.remediation` plus any `reasons` / `blocked_reasons` / `problems`.
 */
export function errorGuidance(error: unknown): { remediation: string | null; reasons: string[] } {
  if (!(error instanceof ApiError)) return { remediation: null, reasons: [] };
  const details = error.details;
  const remediation = typeof details.remediation === "string" && details.remediation.trim() ? details.remediation : null;
  const reasons = [...stringList(details.reasons), ...stringList(details.blocked_reasons), ...stringList(details.problems)];
  return { remediation, reasons };
}

/** Uniform rendering of API failures; APPROVAL_REQUIRED links straight to the approval review. */
export function ErrorView({ error, onRetry }: { error: unknown; onRetry?: () => void }) {
  const { t } = useI18n();
  if (!error) return null;
  const apiError = error instanceof ApiError ? error : null;
  const approvalId = apiError?.approvalId ?? null;
  const detail = apiError && apiError.code !== "NETWORK_ERROR" ? apiError.message : null;
  const { remediation, reasons } = errorGuidance(error);
  return (
    <Notice tone={approvalId ? "warn" : "danger"} title={t(errorTitleKey(error))} live>
      {detail ? <p>{detail}</p> : null}
      {reasons.length > 0 ? (
        <ul className="mt-1 list-disc pl-5">
          {reasons.map((reason, index) => (
            <li key={index}>{reason}</li>
          ))}
        </ul>
      ) : null}
      {remediation ? (
        <p className="mt-1">
          <span className="font-medium">{t("blocked.remediation")}:</span> {remediation}
        </p>
      ) : null}
      {apiError?.requestId ? (
        <p className="mt-1 font-mono text-xs opacity-80">{t("error.requestId", { id: apiError.requestId })}</p>
      ) : null}
      {approvalId || onRetry ? (
        <div className="mt-2 flex flex-wrap gap-2">
          {approvalId ? (
            <AppLink href={`/approvals/${encodeURIComponent(approvalId)}`} className="font-medium">
              {t("error.reviewApproval")}
            </AppLink>
          ) : null}
          {onRetry ? (
            <Button variant="secondary" className="px-2 py-0.5 text-xs" onClick={onRetry}>
              {t("common.retry")}
            </Button>
          ) : null}
        </div>
      ) : null}
    </Notice>
  );
}

export function isNotFound(error: unknown): boolean {
  return error instanceof ApiError && (error.status === 404 || error.status === 405);
}

/** For routes that later waves add (e.g. discovery): a 404 means "not available yet", not an error. */
export function FeatureUnavailable({ message }: { message?: string }) {
  const { t } = useI18n();
  return <Notice tone="neutral" title={t("error.featureUnavailable")}>{message}</Notice>;
}

/**
 * A typed BLOCKED / unsupported state (missing host tool, policy, capability): the exact reason
 * and the remediation, never a fake success (FP-31, NFR-27).
 */
export function BlockedNotice({
  title,
  reason,
  remediation,
  tone = "warn",
}: {
  title?: string;
  reason: string;
  remediation?: string | null;
  tone?: "warn" | "neutral" | "danger";
}) {
  const { t } = useI18n();
  return (
    <Notice tone={tone} title={title ?? t("blocked.title")}>
      <p>{reason}</p>
      {remediation ? (
        <p className="mt-1">
          <span className="font-medium">{t("blocked.remediation")}:</span> {remediation}
        </p>
      ) : null}
    </Notice>
  );
}
