"use client";

import { ErrorView } from "@/components/error-view";
import { Breadcrumbs } from "@/components/breadcrumbs";
import { EmptyState, EnumBadge, Loading, Notice, Tabs } from "@/components/ui";
import { ApprovalsTable } from "@/features/approvals/approvals-inbox";
import { CaseAnalysis } from "@/features/cases/case-analysis";
import { CaseEvidence } from "@/features/cases/case-evidence";
import { CaseOverview } from "@/features/cases/case-overview";
import { CasePlan } from "@/features/cases/case-plan";
import { CaseRuns } from "@/features/cases/case-runs";
import { VisualLab } from "@/features/cases/visual-lab";
import { CaseExperiments } from "@/features/experiments/experiments";
import { CaseFixProposals } from "@/features/fix-proposals/fix-proposals";
import { projectHref } from "@/features/projects/project-context";
import { useI18n } from "@/i18n/provider";
import { api } from "@/lib/api/endpoints";
import { usePaged, useResource } from "@/lib/hooks/use-resource";
import { type CaseTab } from "@/lib/list-filters";
import { can } from "@/lib/permissions";

function CaseApprovals({ caseId }: { caseId: string }) {
  const { t } = useI18n();
  const approvals = usePaged(`case-approvals:${caseId}`, (cursor, signal) => api.listCaseApprovals(caseId, { cursor, signal }));
  if (approvals.loading && approvals.items.length === 0) return <Loading />;
  if (approvals.error) return <ErrorView error={approvals.error} onRetry={approvals.reload} />;
  if (approvals.items.length === 0) return <EmptyState>{t("approvals.empty")}</EmptyState>;
  return <ApprovalsTable approvals={approvals.items} caption={t("case.tab.approvals")} />;
}

export function CaseDetail({ caseId, initialTab }: { caseId: string; initialTab?: CaseTab }) {
  const { t, tEnum } = useI18n();
  const caseRes = useResource(`case:${caseId}`, (signal) => api.getCase(caseId, { signal }));
  const projectId = caseRes.data?.project_id ?? null;
  const projectRes = useResource(projectId ? `project:${projectId}` : null, (signal) => api.getProject(projectId as string, { signal }));
  const analysis = useResource(`analysis:${caseId}`, (signal) => api.getAnalysis(caseId, { signal }));

  if (caseRes.loading && !caseRes.data) return <Loading />;
  if (caseRes.error || !caseRes.data) return <ErrorView error={caseRes.error} onRetry={caseRes.reload} />;
  const value = caseRes.data;
  const project = projectRes.data;
  const role = project?.my_role ?? null;
  const canWrite = can(role, "case:write");

  return (
    <div className="space-y-4">
      <Breadcrumbs
        project={project}
        items={[{ href: project ? projectHref(project.id, "/cases") : undefined, label: t("cases.title") }, { label: value.title }]}
      />
      <header className="flex flex-wrap items-start justify-between gap-3">
        <div className="min-w-0">
          <h1 className="text-xl font-semibold tracking-tight">{value.title}</h1>
          <div className="mt-2 flex flex-wrap items-center gap-2 text-sm">
            <EnumBadge kind="caseState" value={value.state} />
            <EnumBadge kind="verdict" value={value.latest_verdict ?? null} />
            <span className="text-muted">{tEnum("category", value.category)}</span>
            <span className="text-muted">
              {t("common.version")} {value.version ?? 1}
            </span>
          </div>
        </div>
      </header>
      {value.state === "DRAFT" && !value.expected ? <Notice tone="warn">{t("case.draftNotice")}</Notice> : null}
      <Tabs
        label={t("case.tabs")}
        initial={initialTab}
        items={[
          {
            id: "overview",
            label: t("case.tab.overview"),
            content: <CaseOverview value={value} canWrite={canWrite} onChange={(next) => caseRes.setData(next)} />,
          },
          { id: "evidence", label: t("case.tab.evidence"), content: <CaseEvidence value={value} canWrite={can(role, "artifact:write")} /> },
          { id: "analysis", label: t("case.tab.analysis"), content: <CaseAnalysis caseId={caseId} analysis={analysis} canWrite={canWrite} /> },
          { id: "plan", label: t("case.tab.plan"), content: <CasePlan caseId={caseId} analysis={analysis} canWrite={canWrite} /> },
          {
            id: "runs",
            label: t("case.tab.runs"),
            content: <CaseRuns value={value} planId={analysis.data?.plan?.plan_id ?? null} canRun={can(role, "run:write")} />,
          },
          { id: "experiments", label: t("case.tab.experiments"), content: <CaseExperiments caseId={caseId} canRun={can(role, "run:write")} /> },
          { id: "fixes", label: t("case.tab.fixes"), content: <CaseFixProposals caseId={caseId} canRequest={can(role, "run:write")} /> },
          { id: "approvals", label: t("case.tab.approvals"), content: <CaseApprovals caseId={caseId} /> },
          { id: "visual", label: t("case.tab.visual"), content: <VisualLab caseId={caseId} analysis={analysis.data} /> },
        ]}
      />
    </div>
  );
}
