"use client";

import { useRouter } from "next/navigation";
import { useState } from "react";

import { ErrorView } from "@/components/error-view";
import { Button, EmptyState, FilterBar, LiveStatus, LoadMore, Loading, PageHeader, SelectField } from "@/components/ui";
import { RunsTable } from "@/features/cases/case-runs";
import { projectHref, useProject } from "@/features/projects/project-context";
import { useI18n } from "@/i18n/provider";
import { api } from "@/lib/api/endpoints";
import { RUN_KINDS, RUN_STATUSES, RUN_TERMINAL_STATUSES, type RunKind, type RunStatus } from "@/lib/api/types";
import { usePaged } from "@/lib/hooks/use-resource";
import { useInterval } from "@/lib/hooks/use-interval";
import { pickEnum, queryString, type SearchParams } from "@/lib/query";

export interface RunFilters {
  status: RunStatus | "";
  kind: RunKind | "";
}

export function runFiltersFrom(search: SearchParams): RunFilters {
  return { status: pickEnum(search.status, RUN_STATUSES), kind: pickEnum(search.kind, RUN_KINDS) };
}

const POLL_MS = 10_000;

/** `GET /projects/{id}/runs?status=&kind=`: every run of the project, newest first (FR-40 dashboards). */
export function ProjectRuns({ initialFilters }: { initialFilters?: RunFilters }) {
  const { t, tEnum } = useI18n();
  const { project } = useProject();
  const router = useRouter();
  const [filters, setFilters] = useState<RunFilters>(initialFilters ?? { status: "", kind: "" });
  const runs = usePaged(`project-runs:${project.id}:${filters.status}:${filters.kind}`, (cursor, signal) =>
    api.listProjectRuns(project.id, { cursor, signal, ...filters }),
  );
  const [pagedBeyondFirst, setPagedBeyondFirst] = useState(false);
  const active = runs.items.some((run) => !RUN_TERMINAL_STATUSES.has(run.status));
  // Refresh the first page while runs are in flight so status changes are visible (and announced)
  // without reloading; once the user loads further pages, polling stops so their position is kept.
  useInterval(runs.reload, active && !runs.loading && !pagedBeyondFirst ? POLL_MS : null);

  const change = (next: RunFilters) => {
    setPagedBeyondFirst(false);
    setFilters(next);
    router.replace(`${projectHref(project.id, "/runs")}${queryString({ ...next })}`, { scroll: false });
  };

  return (
    <div className="space-y-4">
      <PageHeader
        level={2}
        title={t("runs.projectTitle")}
        subtitle={t("runs.projectSubtitle")}
        actions={
          <Button variant="ghost" onClick={runs.reload}>
            {t("common.refresh")}
          </Button>
        }
      />
      <FilterBar legend={t("runs.filters")} columns={2}>
        <SelectField
          label={t("runs.filter.status")}
          value={filters.status}
          onChange={(e) => change({ ...filters, status: e.target.value as RunFilters["status"] })}
          options={[{ value: "", label: t("common.all") }, ...RUN_STATUSES.map((s) => ({ value: s, label: tEnum("runStatus", s) }))]}
        />
        <SelectField
          label={t("runs.filter.kind")}
          value={filters.kind}
          onChange={(e) => change({ ...filters, kind: e.target.value as RunFilters["kind"] })}
          options={[{ value: "", label: t("common.all") }, ...RUN_KINDS.map((k) => ({ value: k, label: tEnum("runKind", k) }))]}
        />
      </FilterBar>
      <LiveStatus message={runs.loading ? t("common.loading") : t("runs.count", { count: runs.items.length })} />
      {runs.error ? <ErrorView error={runs.error} onRetry={runs.reload} /> : null}
      {runs.loading && runs.items.length === 0 ? <Loading /> : null}
      {!runs.loading && !runs.error && runs.items.length === 0 ? <EmptyState>{t("runs.emptyFiltered")}</EmptyState> : null}
      {runs.items.length > 0 ? <RunsTable runs={runs.items} caption={t("runs.projectTitle")} captionHidden showCase /> : null}
      <LoadMore
        hasMore={runs.hasMore}
        loading={runs.loading}
        onClick={() => {
          setPagedBeyondFirst(true);
          runs.loadMore();
        }}
      />
    </div>
  );
}
