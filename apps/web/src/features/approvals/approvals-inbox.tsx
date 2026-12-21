// SPDX-License-Identifier: Apache-2.0
"use client";

import { useRouter } from "next/navigation";
import { useState } from "react";

import { ErrorView, isNotFound } from "@/components/error-view";
import { AppLink } from "@/components/link";
import {
  Button,
  DataTable,
  EmptyState,
  EnumBadge,
  FilterBar,
  LiveStatus,
  LoadMore,
  Loading,
  Mono,
  Notice,
  PageHeader,
  SelectField,
  ShortId,
  Td,
} from "@/components/ui";
import { ApprovalExpiry, approvalHref, isExpired } from "@/features/approvals/approval-review";
import { projectHref, useProject } from "@/features/projects/project-context";
import { useI18n } from "@/i18n/provider";
import { api } from "@/lib/api/endpoints";
import { APPROVAL_STATUSES, APPROVAL_TYPES, type ApprovalOut } from "@/lib/api/types";
import { usePaged } from "@/lib/hooks/use-resource";
import { type InboxFilters, type InboxStatus } from "@/lib/list-filters";
import { queryString } from "@/lib/query";

const CASE_SCAN_LIMIT = 50;

/** Short hash prefix for tables; the full value is in the title attribute and on the review page. */
function HashPrefix({ value, label }: { value: string; label: string }) {
  return (
    <span className="block">
      <span className="text-muted">{label}: </span>
      <Mono className="text-xs" title={value}>
        {value.slice(0, 12)}
      </Mono>
    </span>
  );
}

export function ApprovalsTable({ approvals, caption }: { approvals: ApprovalOut[]; caption: string }) {
  const { t, tEnum, formatDateTime } = useI18n();
  return (
    <DataTable
      caption={caption}
      headers={[
        t("approvals.col.type"),
        t("approvals.col.what"),
        t("approvals.col.binding"),
        t("common.status"),
        t("approvals.col.target"),
        t("approvals.col.requested"),
        t("approvals.col.expires"),
        t("common.actions"),
      ]}
    >
      {approvals.map((approval) => {
        const scope = approval.scope;
        const materials = scope.materials ?? [];
        const destinations = scope.destinations ?? [];
        return (
          <tr key={approval.id}>
            <Td>
              <span className="block font-medium">{tEnum("approvalType", approval.approval_type)}</span>
              <Mono className="text-xs">{scope.action}</Mono>
            </Td>
            <Td className="max-w-xs text-xs">
              <span className="block">{scope.expected_effect || t("approvals.noEffect")}</span>
              <span className="block text-muted">
                {t("approvals.materialsCount", { count: materials.length })} ·{" "}
                {destinations.length > 0 ? t("approvals.destinationsList", { list: destinations.join(", ") }) : t("approvals.noDestinations")}
              </span>
            </Td>
            <Td className="text-xs">
              <HashPrefix label={t("approval.scopeHash")} value={approval.scope_hash} />
              <HashPrefix label={t("approval.specHash")} value={scope.spec_hash} />
              {approval.single_use ? <span className="block text-muted">{t("approval.singleUse")}</span> : null}
            </Td>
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
            <Td>
              <ApprovalExpiry approval={approval} />
            </Td>
            <Td>
              {(() => {
                // The accessible name starts with the visible text (WCAG 2.5.3 label in name).
                const action = approval.status === "PENDING" && !isExpired(approval) ? t("approvals.review") : t("common.view");
                return (
                  <AppLink
                    href={approvalHref(approval.id)}
                    className="font-medium"
                    aria-label={t("approvals.reviewNamed", { action, type: tEnum("approvalType", approval.approval_type), id: approval.id })}
                  >
                    {action}
                  </AppLink>
                );
              })()}
            </Td>
          </tr>
        );
      })}
    </DataTable>
  );
}

/** `all` shows every status; a missing parameter means the actionable default (PENDING). */
/** Client-side equivalent of the server filter (effective status: lapsed PENDING reads as EXPIRED). */
function matches(approval: ApprovalOut, filters: InboxFilters, now: number): boolean {
  if (filters.type && approval.approval_type !== filters.type) return false;
  if (filters.status === "all") return true;
  const effective = approval.status === "PENDING" && isExpired(approval, now) ? "EXPIRED" : approval.status;
  return effective === filters.status;
}

interface InboxPage {
  items: ApprovalOut[];
  next_cursor: string | null;
  aggregated: boolean;
}

/**
 * Project inbox: `GET /projects/{id}/approvals?status=&approval_type=` (effective status, server
 * side). Older APIs without that route answer 404; the inbox then collects the approvals of the
 * most recent cases (`GET /cases/{id}/approvals`) and filters them in the browser.
 */
async function loadInbox(projectId: string, filters: InboxFilters, cursor: string | null, signal: AbortSignal): Promise<InboxPage> {
  try {
    const page = await api.listProjectApprovals(projectId, {
      limit: 100,
      cursor,
      signal,
      status: filters.status === "all" ? undefined : filters.status,
      approvalType: filters.type || undefined,
    });
    return { items: page.items, next_cursor: page.next_cursor ?? null, aggregated: false };
  } catch (error) {
    if (!isNotFound(error)) throw error;
  }
  const cases = await api.listCases(projectId, { limit: CASE_SCAN_LIMIT, signal });
  const pages = await Promise.all(cases.items.map((c) => api.listCaseApprovals(c.id, { limit: 100, signal })));
  const seen = new Set<string>();
  const now = Date.now();
  const items = pages
    .flatMap((p) => p.items)
    .filter((a) => (seen.has(a.id) ? false : (seen.add(a.id), true)))
    .filter((a) => matches(a, filters, now))
    .sort((a, b) => b.created_at.localeCompare(a.created_at));
  return { items, next_cursor: null, aggregated: true };
}

/** Status (effective: a lapsed PENDING reads EXPIRED) and type filters, applied by the API. */
export function ApprovalFilterBar({ filters, onChange }: { filters: InboxFilters; onChange: (next: InboxFilters) => void }) {
  const { t, tEnum } = useI18n();
  return (
    <FilterBar legend={t("approvals.filters")} columns={2}>
      <SelectField
        label={t("approvals.filter.status")}
        value={filters.status}
        onChange={(e) => onChange({ ...filters, status: e.target.value as InboxStatus })}
        options={[
          ...APPROVAL_STATUSES.map((s) => ({ value: s, label: tEnum("approvalStatus", s) })),
          { value: "all", label: t("common.all") },
        ]}
      />
      <SelectField
        label={t("approvals.filter.type")}
        value={filters.type}
        onChange={(e) => onChange({ ...filters, type: e.target.value as InboxFilters["type"] })}
        options={[{ value: "", label: t("common.all") }, ...APPROVAL_TYPES.map((a) => ({ value: a, label: tEnum("approvalType", a) }))]}
      />
    </FilterBar>
  );
}

/**
 * Approvals of one case (`GET /cases/{id}/approvals?status=&approval_type=`): the whole history by
 * default, narrowed with the same filters as the project inbox.
 */
export function CaseApprovals({ caseId }: { caseId: string }) {
  const { t } = useI18n();
  const [filters, setFilters] = useState<InboxFilters>({ status: "all", type: "" });
  const approvals = usePaged(`case-approvals:${caseId}:${filters.status}:${filters.type}`, (cursor, signal) =>
    api.listCaseApprovals(caseId, {
      cursor,
      signal,
      status: filters.status === "all" ? undefined : filters.status,
      approvalType: filters.type || undefined,
    }),
  );
  return (
    <div className="space-y-3">
      <ApprovalFilterBar filters={filters} onChange={setFilters} />
      <LiveStatus message={approvals.loading ? t("common.loading") : t("approvals.count", { count: approvals.items.length })} />
      {approvals.loading && approvals.items.length === 0 ? <Loading /> : null}
      {approvals.error ? <ErrorView error={approvals.error} onRetry={approvals.reload} /> : null}
      {!approvals.loading && !approvals.error && approvals.items.length === 0 ? <EmptyState>{t("approvals.empty")}</EmptyState> : null}
      {approvals.items.length > 0 ? <ApprovalsTable approvals={approvals.items} caption={t("case.tab.approvals")} /> : null}
      <LoadMore hasMore={approvals.hasMore} loading={approvals.loading} onClick={approvals.loadMore} />
    </div>
  );
}

export function ApprovalsInbox({ initialFilters }: { initialFilters?: InboxFilters }) {
  const { t } = useI18n();
  const { project } = useProject();
  const router = useRouter();
  const [filters, setFilters] = useState<InboxFilters>(initialFilters ?? { status: "PENDING", type: "" });
  const [aggregated, setAggregated] = useState(false);
  const inbox = usePaged(`inbox:${project.id}:${filters.status}:${filters.type}`, async (cursor, signal) => {
    const page = await loadInbox(project.id, filters, cursor, signal);
    if (!signal.aborted) setAggregated(page.aggregated);
    return page;
  });

  const change = (next: InboxFilters) => {
    setFilters(next);
    const status = next.status === "PENDING" ? null : next.status;
    router.replace(`${projectHref(project.id, "/approvals")}${queryString({ status, type: next.type })}`, { scroll: false });
  };

  return (
    <div className="space-y-4">
      <PageHeader
        level={2}
        title={t("approvals.title")}
        subtitle={t("approvals.subtitle")}
        actions={
          <Button variant="ghost" onClick={inbox.reload}>
            {t("common.refresh")}
          </Button>
        }
      />
      <ApprovalFilterBar filters={filters} onChange={change} />
      <LiveStatus message={inbox.loading ? t("common.loading") : t("approvals.count", { count: inbox.items.length })} />
      {aggregated ? <Notice tone="neutral">{t("approvals.aggregated")}</Notice> : null}
      {inbox.loading && inbox.items.length === 0 ? <Loading /> : null}
      {inbox.error ? <ErrorView error={inbox.error} onRetry={inbox.reload} /> : null}
      {!inbox.loading && !inbox.error && inbox.items.length === 0 ? (
        <EmptyState>{filters.status === "PENDING" ? t("approvals.emptyPending") : t("approvals.empty")}</EmptyState>
      ) : null}
      {inbox.items.length > 0 ? <ApprovalsTable approvals={inbox.items} caption={t("approvals.title")} /> : null}
      <LoadMore hasMore={inbox.hasMore} loading={inbox.loading} onClick={inbox.loadMore} />
    </div>
  );
}
