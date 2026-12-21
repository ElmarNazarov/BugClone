// SPDX-License-Identifier: Apache-2.0
"use client";

import { useState } from "react";

import { ErrorView } from "@/components/error-view";
import { AppLink } from "@/components/link";
import {
  DataTable,
  EmptyState,
  EnumBadge,
  LinkButton,
  LoadMore,
  Loading,
  PageHeader,
  SelectField,
  Td,
} from "@/components/ui";
import { projectHref, useProject } from "@/features/projects/project-context";
import { useI18n } from "@/i18n/provider";
import { api } from "@/lib/api/endpoints";
import { type CaseState } from "@/lib/api/types";
import { usePaged } from "@/lib/hooks/use-resource";
import { can } from "@/lib/permissions";

const STATES: CaseState[] = ["DRAFT", "NEEDS_INPUT", "READY", "IN_PROGRESS", "CLOSED", "DELETING"];

export function caseHref(caseId: string): string {
  return `/cases/${encodeURIComponent(caseId)}`;
}

export function CaseList() {
  const { t, tEnum, formatDateTime } = useI18n();
  const { project } = useProject();
  const [state, setState] = useState<CaseState | "">("");
  const cases = usePaged(`cases:${project.id}:${state}`, (cursor, signal) =>
    api.listCases(project.id, { cursor, signal, state }),
  );
  return (
    <div className="space-y-4">
      <PageHeader
        level={2}
        title={t("cases.title")}
        actions={
          can(project.my_role, "case:write") ? (
            <LinkButton variant="primary" href={projectHref(project.id, "/cases/new")}>
              {t("cases.new")}
            </LinkButton>
          ) : null
        }
      />
      <SelectField
        className="max-w-xs"
        label={t("cases.filterState")}
        value={state}
        onChange={(event) => setState(event.target.value as CaseState | "")}
        options={[{ value: "", label: t("common.all") }, ...STATES.map((s) => ({ value: s, label: tEnum("caseState", s) }))]}
      />
      {cases.error ? <ErrorView error={cases.error} onRetry={cases.reload} /> : null}
      {cases.loading && cases.items.length === 0 ? <Loading /> : null}
      {!cases.loading && !cases.error && cases.items.length === 0 ? <EmptyState>{t("cases.empty")}</EmptyState> : null}
      {cases.items.length > 0 ? (
        <DataTable
          caption={t("cases.title")}
          headers={[
            t("cases.col.title"),
            t("cases.col.state"),
            t("cases.col.category"),
            t("cases.col.verdict"),
            t("cases.col.artifacts"),
            t("cases.col.updated"),
          ]}
        >
          {cases.items.map((c) => (
            <tr key={c.id}>
              <Td>
                <AppLink href={caseHref(c.id)} className="font-medium">
                  {c.title}
                </AppLink>
              </Td>
              <Td>
                <EnumBadge kind="caseState" value={c.state} />
              </Td>
              <Td>{tEnum("category", c.category)}</Td>
              <Td>
                <EnumBadge kind="verdict" value={c.latest_verdict ?? null} />
              </Td>
              <Td className="tabular-nums">{c.artifact_count ?? 0}</Td>
              <Td className="whitespace-nowrap text-muted">{formatDateTime(c.updated_at)}</Td>
            </tr>
          ))}
        </DataTable>
      ) : null}
      <LoadMore hasMore={cases.hasMore} loading={cases.loading} onClick={cases.loadMore} />
    </div>
  );
}
