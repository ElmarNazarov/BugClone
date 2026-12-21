// SPDX-License-Identifier: Apache-2.0
"use client";

import { useState } from "react";

import { ErrorView } from "@/components/error-view";
import { AppLink } from "@/components/link";
import { useSession } from "@/components/session";
import { Button, CheckboxField, EnumBadge, KeyValues, Loading, Mono, Notice, Panel, ShortId, TextField } from "@/components/ui";
import { PlanSummary } from "@/features/cases/oracle-spec-viewer";
import { useI18n } from "@/i18n/provider";
import { api } from "@/lib/api/endpoints";
import { type ApprovalOut } from "@/lib/api/types";
import { useNow } from "@/lib/hooks/use-now";
import { useResource } from "@/lib/hooks/use-resource";

export function approvalHref(id: string): string {
  return `/approvals/${encodeURIComponent(id)}`;
}

export function isExpired(approval: ApprovalOut, now = Date.now()): boolean {
  return new Date(approval.expires_at).getTime() <= now;
}

const SOON_MS = 15 * 60 * 1000;

/** Expiry with a relative hint; approvals that are about to lapse are highlighted (TH-11). */
export function ApprovalExpiry({ approval, now: fixedNow }: { approval: ApprovalOut; now?: number }) {
  const { t, formatDateTime, formatRelative } = useI18n();
  const ticking = useNow();
  const now = fixedNow ?? ticking;
  const expired = isExpired(approval, now);
  const remaining = new Date(approval.expires_at).getTime() - now;
  const soon = !expired && remaining <= SOON_MS;
  return (
    <span className="block whitespace-nowrap">
      <time dateTime={approval.expires_at}>{formatDateTime(approval.expires_at)}</time>
      <span className={soon || expired ? "block text-xs font-medium text-warn-fg" : "block text-xs text-muted"}>
        {expired ? t("approvals.expiredAgo", { when: formatRelative(approval.expires_at, now) }) : formatRelative(approval.expires_at, now)}
      </span>
    </span>
  );
}

/** Plan preview for LAUNCH_PLAN approvals: the plan the approval is bound to (by plan_approval_id). */
function LaunchPlanPreview({ approval }: { approval: ApprovalOut }) {
  const { t } = useI18n();
  const caseId = approval.case_id;
  const analysis = useResource(caseId ? `analysis:${caseId}` : null, (signal) => api.getAnalysis(caseId as string, { signal }));
  if (!caseId) return null;
  if (analysis.loading) return <Loading />;
  if (analysis.error) return <ErrorView error={analysis.error} onRetry={analysis.reload} />;
  const plan = analysis.data?.plan;
  if (!plan || (analysis.data?.plan_approval_id && analysis.data.plan_approval_id !== approval.id)) return null;
  return (
    <Panel title={t("approval.planPreview")}>
      <PlanSummary plan={plan} />
    </Panel>
  );
}

/**
 * Typed approval review (§9.4, TH-11). The human confirms the exact scope hash they reviewed;
 * service principals can never decide. Write/export approvals are single-use on the server.
 */
export function ApprovalDecisionPanel({
  approval,
  onDecided,
}: {
  approval: ApprovalOut;
  onDecided: (approval: ApprovalOut) => void;
}) {
  const { t, tEnum } = useI18n();
  const { isService } = useSession();
  const [reviewed, setReviewed] = useState(false);
  const [comment, setComment] = useState("");
  const [busy, setBusy] = useState<"approve" | "reject" | null>(null);
  const [error, setError] = useState<unknown>(null);
  const [done, setDone] = useState<string | null>(null);

  if (done) {
    return (
      <Notice tone="ok" live>
        {done}
      </Notice>
    );
  }
  if (approval.status !== "PENDING") {
    return <Notice tone="neutral">{t("approval.notPending", { status: tEnum("approvalStatus", approval.status) })}</Notice>;
  }
  if (isExpired(approval)) return <Notice tone="warn">{t("approval.expiredNow")}</Notice>;
  if (isService) return <Notice tone="warn">{t("approval.serviceCannotDecide")}</Notice>;

  const decide = async (decision: "approve" | "reject") => {
    setBusy(decision);
    setError(null);
    try {
      const updated = await api.decideApproval(approval.id, {
        decision,
        reviewed_scope_hash: approval.scope_hash,
        comment: comment.trim() || null,
      });
      setDone(t("approval.decided", { status: tEnum("approvalStatus", updated.status) }));
      onDecided(updated);
    } catch (err) {
      setError(err);
    } finally {
      setBusy(null);
    }
  };

  return (
    <div className="space-y-3">
      <CheckboxField
        label={t("approval.confirm", { hash: approval.scope_hash.slice(0, 16) })}
        checked={reviewed}
        onChange={(event) => setReviewed(event.target.checked)}
      />
      <TextField
        label={t("approval.comment")}
        multiline
        rows={2}
        maxLength={2000}
        value={comment}
        onChange={(event) => setComment(event.target.value)}
      />
      <div className="flex flex-wrap gap-2">
        <Button variant="primary" disabled={!reviewed || busy !== null} busy={busy === "approve"} onClick={() => decide("approve")}>
          {t("approval.approve")}
        </Button>
        <Button variant="danger" disabled={busy !== null} busy={busy === "reject"} onClick={() => decide("reject")}>
          {t("approval.reject")}
        </Button>
      </div>
      {error ? <ErrorView error={error} /> : null}
    </div>
  );
}

export function ApprovalDetails({ approval }: { approval: ApprovalOut }) {
  const { t, tEnum, formatDateTime } = useI18n();
  const scope = approval.scope;
  return (
    <KeyValues
      items={[
        [t("approvals.col.type"), tEnum("approvalType", approval.approval_type)],
        [t("common.status"), <EnumBadge key="s" kind="approvalStatus" value={approval.status} />],
        [t("approval.scopeHash"), <Mono key="h" className="break-all">{approval.scope_hash}</Mono>],
        [t("approval.specHash"), <Mono key="sh" className="break-all">{scope.spec_hash}</Mono>],
        [t("approval.action"), <Mono key="a">{scope.action}</Mono>],
        [t("approval.materials"), (scope.materials ?? []).join(", ") || "—"],
        [t("approval.destinations"), (scope.destinations ?? []).join(", ") || "—"],
        [t("approval.effect"), scope.expected_effect || "—"],
        [t("approval.reason"), approval.reason || "—"],
        [t("approval.project"), <ShortId key="p" value={approval.project_id} />],
        approval.case_id
          ? [t("approval.case"), <AppLink key="c" href={`/cases/${encodeURIComponent(approval.case_id)}`}><ShortId value={approval.case_id} /></AppLink>]
          : null,
        approval.run_id
          ? [t("approval.run"), <AppLink key="r" href={`/runs/${encodeURIComponent(approval.run_id)}`}><ShortId value={approval.run_id} /></AppLink>]
          : null,
        [t("approval.requestedBy"), approval.requested_by],
        approval.approved_by ? [t("approval.decidedBy"), approval.approved_by] : null,
        [t("approvals.col.requested"), formatDateTime(approval.created_at)],
        [t("approval.expires"), <ApprovalExpiry key="e" approval={approval} />],
        [t("approval.singleUse"), approval.single_use ? t("common.yes") : t("common.no")],
      ]}
    />
  );
}

/** Full review: details + decision. Used on /approvals/[id] and inline where an action needs approval. */
export function ApprovalReview({
  approvalId,
  onDecided,
  showPlan = true,
  headingLevel = 2,
}: {
  approvalId: string;
  onDecided?: (approval: ApprovalOut) => void;
  showPlan?: boolean;
  headingLevel?: 2 | 3;
}) {
  const { t } = useI18n();
  const { data, error, loading, reload, setData } = useResource(`approval:${approvalId}`, (signal) =>
    api.getApproval(approvalId, { signal }),
  );
  if (loading && !data) return <Loading />;
  if (error || !data) return <ErrorView error={error} onRetry={reload} />;
  return (
    <div className="space-y-4">
      <Panel headingLevel={headingLevel} title={t("approval.scope")}>
        <ApprovalDetails approval={data} />
      </Panel>
      {showPlan && data.approval_type === "LAUNCH_PLAN" ? <LaunchPlanPreview approval={data} /> : null}
      <Panel headingLevel={headingLevel} title={t("approval.title")}>
        <ApprovalDecisionPanel
          approval={data}
          onDecided={(updated) => {
            setData(updated);
            onDecided?.(updated);
          }}
        />
      </Panel>
    </div>
  );
}
