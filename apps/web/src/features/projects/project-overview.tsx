// SPDX-License-Identifier: Apache-2.0
"use client";

import { ErrorView } from "@/components/error-view";
import { AppLink } from "@/components/link";
import { EmptyState, EnumBadge, KeyValues, LinkButton, Loading, Panel, ShortId } from "@/components/ui";
import { GettingStarted } from "@/features/projects/onboarding";
import { projectHref, useProject } from "@/features/projects/project-context";
import { useI18n } from "@/i18n/provider";
import { api } from "@/lib/api/endpoints";
import { type CaseOut, type RunOut } from "@/lib/api/types";
import { useResource } from "@/lib/hooks/use-resource";
import { can } from "@/lib/permissions";

const ACTIVE_CASE_STATES = new Set(["DRAFT", "NEEDS_INPUT", "READY", "IN_PROGRESS"]);
const FAILED_RUN_STATUSES = new Set(["FAILED", "BUDGET_EXHAUSTED", "POLICY_DENIED"]);
const RECENT_RUN_PROBE = 10;

interface OverviewData {
  empty: boolean;
  active: CaseOut[];
  failed: Array<{ run: RunOut; caseTitle: string }>;
}

async function loadOverview(projectId: string, signal: AbortSignal): Promise<OverviewData> {
  const page = await api.listCases(projectId, { limit: 50, signal });
  const active = page.items.filter((c) => ACTIVE_CASE_STATES.has(c.state));
  const withRuns = page.items.filter((c) => c.latest_run_id).slice(0, RECENT_RUN_PROBE);
  const runs = await Promise.allSettled(withRuns.map((c) => api.getRun(c.latest_run_id as string, { signal })));
  const failed = runs.flatMap((result, index) =>
    result.status === "fulfilled" && FAILED_RUN_STATUSES.has(result.value.status)
      ? [{ run: result.value, caseTitle: withRuns[index]?.title ?? "" }]
      : [],
  );
  return { empty: page.items.length === 0, active, failed };
}

function Capabilities() {
  const { t } = useI18n();
  const caps = useResource("capabilities", (signal) => api.capabilities({ signal }));
  if (caps.loading) return <Loading />;
  if (caps.error) return <ErrorView error={caps.error} onRetry={caps.reload} />;
  const components = caps.data?.components ?? [];
  if (components.length === 0) return <EmptyState>{t("common.none")}</EmptyState>;
  return (
    <ul className="space-y-1.5 text-sm">
      {components.map((component) => (
        <li key={component.component} className="flex flex-wrap items-center justify-between gap-2">
          <span className="font-mono text-xs">{component.component}</span>
          <span className="flex items-center gap-2">
            {component.remediation ? (
              <span className="max-w-xs truncate text-xs text-muted" title={component.remediation}>
                {component.remediation}
              </span>
            ) : null}
            <EnumBadge kind="level" value={component.level} />
          </span>
        </li>
      ))}
    </ul>
  );
}

export function ProjectOverview() {
  const { t, tEnum, formatNumber } = useI18n();
  const { project } = useProject();
  const overview = useResource(`overview:${project.id}`, (signal) => loadOverview(project.id, signal));
  const policy = project.policy;
  const budgets = policy?.budgets;

  return (
    <div className="grid grid-cols-1 gap-4 lg:grid-cols-3">
      <div className="space-y-4 lg:col-span-2">
        {overview.data?.empty ? <GettingStarted project={project} /> : null}
        <Panel
          headingLevel={3}
          title={t("overview.activeCases")}
          actions={
            can(project.my_role, "case:write") ? (
              <LinkButton href={projectHref(project.id, "/cases/new")} variant="primary">
                {t("cases.new")}
              </LinkButton>
            ) : null
          }
        >
          {overview.loading ? <Loading /> : null}
          {overview.error ? <ErrorView error={overview.error} onRetry={overview.reload} /> : null}
          {overview.data && overview.data.active.length === 0 ? (
            <EmptyState>{t("overview.noActiveCases")}</EmptyState>
          ) : null}
          {overview.data && overview.data.active.length > 0 ? (
            <ul className="divide-y divide-line text-sm">
              {overview.data.active.map((c) => (
                <li key={c.id} className="flex flex-wrap items-center justify-between gap-2 py-2">
                  <AppLink href={`/cases/${encodeURIComponent(c.id)}`} className="font-medium">
                    {c.title}
                  </AppLink>
                  <span className="flex items-center gap-2">
                    <EnumBadge kind="caseState" value={c.state} />
                    {c.latest_verdict ? <EnumBadge kind="verdict" value={c.latest_verdict} /> : null}
                  </span>
                </li>
              ))}
            </ul>
          ) : null}
        </Panel>
        <Panel headingLevel={3} title={t("overview.failedRuns")}>
          {overview.data && overview.data.failed.length === 0 ? (
            <EmptyState>{t("overview.noFailedRuns")}</EmptyState>
          ) : null}
          {overview.data && overview.data.failed.length > 0 ? (
            <ul className="divide-y divide-line text-sm">
              {overview.data.failed.map(({ run, caseTitle }) => (
                <li key={run.id} className="flex flex-wrap items-center justify-between gap-2 py-2">
                  <span>
                    <AppLink href={`/runs/${encodeURIComponent(run.id)}`}>
                      <ShortId value={run.id} />
                    </AppLink>{" "}
                    <span className="text-muted">{caseTitle}</span>
                  </span>
                  <span className="flex items-center gap-2">
                    <EnumBadge kind="runStatus" value={run.status} />
                    {run.waiting_reason ? <span className="text-xs text-muted">{run.waiting_reason}</span> : null}
                  </span>
                </li>
              ))}
            </ul>
          ) : null}
        </Panel>
      </div>
      <div className="space-y-4">
        <Panel headingLevel={3} title={t("overview.budget")}>
          <KeyValues
            items={[
              [t("budget.wall"), budgets ? t("common.seconds", { value: formatNumber(budgets.wall_seconds) }) : "—"],
              [t("budget.candidates"), formatNumber(budgets?.max_candidates)],
              [t("budget.llm"), formatNumber(budgets?.max_llm_calls)],
              [t("budget.tokens"), formatNumber(budgets?.max_tokens)],
            ]}
          />
        </Panel>
        <Panel headingLevel={3} title={t("overview.policy")}>
          <KeyValues
            items={[
              [t("common.version"), t("projects.policyVersion", { version: project.policy_version })],
              [
                t("overview.profiles"),
                (policy?.allowed_profiles ?? []).map((p) => tEnum("profile", p)).join(", ") || "—",
              ],
              [t("overview.requireHardened"), policy?.require_hardened ? t("common.yes") : t("common.no")],
              [
                t("overview.externalProvider"),
                policy?.external_provider_allowed ? t("overview.allowed") : t("overview.notAllowed"),
              ],
              [t("overview.maxConcurrent"), formatNumber(policy?.max_concurrent_runs)],
              [
                t("overview.retention"),
                policy?.retention
                  ? t("overview.retentionValue", {
                      restricted: policy.retention.restricted_days ?? 7,
                      sanitized: policy.retention.sanitized_days ?? 30,
                      metadata: policy.retention.metadata_days ?? 90,
                    })
                  : "—",
              ],
            ]}
          />
        </Panel>
        <Panel headingLevel={3} title={t("overview.capabilities")}>
          <Capabilities />
        </Panel>
      </div>
    </div>
  );
}
