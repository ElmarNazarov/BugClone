// SPDX-License-Identifier: Apache-2.0
"use client";

import { type ReactNode } from "react";

import { BlockedNotice, ErrorView } from "@/components/error-view";
import { AppLink } from "@/components/link";
import { Loading, Notice, Panel } from "@/components/ui";
import { projectHref } from "@/features/projects/project-context";
import { useI18n } from "@/i18n/provider";
import { api } from "@/lib/api/endpoints";
import { type CapabilityReport, type ProjectOut } from "@/lib/api/types";
import { useResource } from "@/lib/hooks/use-resource";
import { can } from "@/lib/permissions";

/** Components that do not work on this host and what to do about them; supported ones are not listed. */
export function hostProblems(components: readonly CapabilityReport[]): CapabilityReport[] {
  return components.filter((c) => c.level === "blocked" || c.level === "unsupported");
}

/** Environment check for a fresh install: lists each unavailable host tool with its exact remediation. */
export function EnvironmentCheck() {
  const { t, tEnum } = useI18n();
  const caps = useResource("capabilities", (signal) => api.capabilities({ signal }));
  if (caps.loading && !caps.data) return <Loading />;
  if (caps.error) return <ErrorView error={caps.error} onRetry={caps.reload} />;
  const problems = hostProblems(caps.data?.components ?? []);
  if (problems.length === 0) {
    return <Notice tone="ok">{t("onboarding.environmentReady", { count: (caps.data?.components ?? []).length })}</Notice>;
  }
  return (
    <div className="space-y-2">
      <p className="text-sm">{t("onboarding.environmentProblems", { count: problems.length })}</p>
      {problems.map((c) => (
        <BlockedNotice
          key={c.component}
          title={`${c.component}: ${tEnum("level", c.level)}`}
          reason={c.detail || t("onboarding.noDetail")}
          remediation={c.remediation}
          tone={c.level === "unsupported" ? "neutral" : "warn"}
        />
      ))}
    </div>
  );
}

function Step({ index, title, children }: { index: number; title: string; children: ReactNode }) {
  return (
    <li className="flex gap-3">
      <span aria-hidden="true" className="flex size-7 shrink-0 items-center justify-center rounded-full bg-accent-bg text-sm font-semibold text-accent-text">
        {index}
      </span>
      <div className="space-y-0.5">
        <h3 className="text-sm font-semibold">{title}</h3>
        <div className="text-sm text-muted">{children}</div>
      </div>
    </li>
  );
}

/** First-run guide shown while the install has no project the user can see (FP-31). */
export function WelcomePanel({ createFormId }: { createFormId: string }) {
  const { t } = useI18n();
  return (
    <Panel title={t("onboarding.welcomeTitle")}>
      <div className="space-y-4">
        <p className="text-sm">{t("onboarding.welcomeIntro")}</p>
        <ol className="space-y-3" aria-label={t("onboarding.stepsLabel")}>
          <Step index={1} title={t("onboarding.step.project")}>
            {t("onboarding.step.projectHelp")} <a href={`#${createFormId}`}>{t("onboarding.goToForm")}</a>
          </Step>
          <Step index={2} title={t("onboarding.step.case")}>
            {t("onboarding.step.caseHelp")}
          </Step>
          <Step index={3} title={t("onboarding.step.plan")}>
            {t("onboarding.step.planHelp")}
          </Step>
          <Step index={4} title={t("onboarding.step.run")}>
            {t("onboarding.step.runHelp")}
          </Step>
        </ol>
        <section className="space-y-2" aria-labelledby="onboarding-env">
          <h3 id="onboarding-env" className="text-sm font-semibold">
            {t("onboarding.environment")}
          </h3>
          <EnvironmentCheck />
        </section>
        <p className="text-xs text-muted">{t("onboarding.syntheticNote")}</p>
      </div>
    </Panel>
  );
}

/** Getting-started checklist of a project without cases: each step links to where it is done. */
export function GettingStarted({ project }: { project: ProjectOut }) {
  const { t } = useI18n();
  const canWrite = can(project.my_role, "case:write");
  return (
    <Panel headingLevel={3} title={t("onboarding.projectTitle")}>
      <ol className="space-y-3">
        <Step index={1} title={t("onboarding.step.source")}>
          {t("onboarding.step.sourceHelp")} <AppLink href={projectHref(project.id, "/sources")}>{t("projectNav.sources")}</AppLink>
        </Step>
        <Step index={2} title={t("onboarding.step.case")}>
          {t("onboarding.step.caseHelp")}{" "}
          {canWrite ? <AppLink href={projectHref(project.id, "/cases/new")}>{t("cases.new")}</AppLink> : <span>{t("onboarding.needsWrite")}</span>}
        </Step>
        <Step index={3} title={t("onboarding.step.plan")}>
          {t("onboarding.step.planHelp")} <AppLink href={projectHref(project.id, "/approvals")}>{t("projectNav.approvals")}</AppLink>
        </Step>
        <Step index={4} title={t("onboarding.step.discovery")}>
          {t("onboarding.step.discoveryHelp")} <AppLink href={projectHref(project.id, "/discovery")}>{t("projectNav.discovery")}</AppLink>
        </Step>
      </ol>
    </Panel>
  );
}
