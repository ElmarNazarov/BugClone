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
    case "BACKEND_UNAVAILABLE":
      return "error.backendUnavailable";
    case "UNEXPECTED_RESPONSE":
      return "error.unexpected";
    default:
      return error.status === 404 ? "error.notFound" : "error.title";
  }
}

/** Uniform rendering of API failures; APPROVAL_REQUIRED links straight to the approval review. */
export function ErrorView({ error, onRetry }: { error: unknown; onRetry?: () => void }) {
  const { t } = useI18n();
  if (!error) return null;
  const apiError = error instanceof ApiError ? error : null;
  const approvalId = apiError?.approvalId ?? null;
  const detail = apiError && apiError.code !== "NETWORK_ERROR" ? apiError.message : null;
  return (
    <Notice tone={approvalId ? "warn" : "danger"} title={t(errorTitleKey(error))} live>
      {detail ? <p>{detail}</p> : null}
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
