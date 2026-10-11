"use client";

import { useState } from "react";

import { ErrorView, isNotFound } from "@/components/error-view";
import { AppLink } from "@/components/link";
import { CheckboxField, DataTable, EmptyState, EnumBadge, Loading, Notice, PageHeader, ShortId, Td } from "@/components/ui";
import { approvalHref, isExpired } from "@/features/approvals/approval-review";
import { useProject } from "@/features/projects/project-context";
import { useI18n } from "@/i18n/provider";
import { api } from "@/lib/api/endpoints";
import { type ApprovalOut } from "@/lib/api/types";
import { useResource } from "@/lib/hooks/use-resource";

const CASE_SCAN_LIMIT = 50;

export function ApprovalsTable({ approvals, caption }: { approvals: ApprovalOut[]; caption: string }) {
  const { t, tEnum, formatDateTime } = useI18n();
  return (
    <DataTable
      caption={caption}
      headers={[t("approvals.col.type"), t("common.status"), t("approvals.col.target"), t("approvals.col.requested"), t("approvals.col.expires"), t("common.actions")]}
    >
      {approvals.map((approval) => (
        <tr key={approval.id}>
          <Td>{tEnum("approvalType", approval.approval_type)}</Td>
          <Td>
            <span className="flex flex-wrap items-center gap-1">
              <EnumBadge kind="approvalStatus" value={approval.status} />
              {approval.status === "PENDING" && isExpired(approval) ? <EnumBadge kind="approvalStatus" value="EXPIRED" /> : null}
            </span>
          </Td>
          <Td className="text-xs">
            {approval.case_id ? (
              <div>
                {t("approval.case")}:{" "}
                <AppLink href={`/cases/${encodeURIComponent(approval.case_id)}`}>
                  <ShortId value={approval.case_id} />
                </AppLink>
              </div>
            ) : null}
            {approval.run_id ? (
              <div>
                {t("approval.run")}:{" "}
                <AppLink href={`/runs/${encodeURIComponent(approval.run_id)}`}>
                  <ShortId value={approval.run_id} />
                </AppLink>
              </div>
            ) : null}
            {!approval.case_id && !approval.run_id ? <span>{t("approval.project")}</span> : null}
          </Td>
          <Td className="whitespace-nowrap text-muted">{formatDateTime(approval.created_at)}</Td>
          <Td className="whitespace-nowrap text-muted">{formatDateTime(approval.expires_at)}</Td>
          <Td>
            <AppLink href={approvalHref(approval.id)} className="font-medium">
              {t("approval.title")}: {t("common.view")}
            </AppLink>
          </Td>
        </tr>
      ))}
    </DataTable>
  );
}

interface InboxData {
  approvals: ApprovalOut[];
  aggregated: boolean;
}

/**
 * Project inbox. Uses GET /projects/{id}/approvals when the API offers it; otherwise collects the
 * approvals of the most recent cases (GET /cases/{id}/approvals), which the REST table guarantees.
 */
async function loadInbox(projectId: string, signal: AbortSignal): Promise<InboxData> {
  try {
    const page = await api.listProjectApprovals(projectId, { limit: 100, signal });
    return { approvals: page.items, aggregated: false };
  } catch (error) {
    if (!isNotFound(error)) throw error;
  }
  const cases = await api.listCases(projectId, { limit: CASE_SCAN_LIMIT, signal });
  const pages = await Promise.all(cases.items.map((c) => api.listCaseApprovals(c.id, { limit: 100, signal })));
  const seen = new Set<string>();
  const approvals = pages
    .flatMap((p) => p.items)
    .filter((a) => (seen.has(a.id) ? false : (seen.add(a.id), true)))
    .sort((a, b) => b.created_at.localeCompare(a.created_at));
  return { approvals, aggregated: true };
}

export function ApprovalsInbox() {
  const { t } = useI18n();
  const { project } = useProject();
  const [pendingOnly, setPendingOnly] = useState(true);
  const inbox = useResource(`inbox:${project.id}`, (signal) => loadInbox(project.id, signal));
  const items = (inbox.data?.approvals ?? []).filter((a) => !pendingOnly || (a.status === "PENDING" && !isExpired(a)));
  return (
    <div className="space-y-4">
      <PageHeader level={2} title={t("approvals.title")} />
      <CheckboxField label={t("approvals.pendingOnly")} checked={pendingOnly} onChange={(event) => setPendingOnly(event.target.checked)} />
      {inbox.data?.aggregated ? <Notice tone="neutral">{t("approvals.aggregated")}</Notice> : null}
      {inbox.loading ? <Loading /> : null}
      {inbox.error ? <ErrorView error={inbox.error} onRetry={inbox.reload} /> : null}
      {inbox.data && items.length === 0 ? <EmptyState>{t("approvals.empty")}</EmptyState> : null}
      {items.length > 0 ? <ApprovalsTable approvals={items} caption={t("approvals.title")} /> : null}
    </div>
  );
}
