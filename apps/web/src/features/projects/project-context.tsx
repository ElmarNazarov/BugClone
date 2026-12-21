// SPDX-License-Identifier: Apache-2.0
"use client";

import { usePathname } from "next/navigation";
import { createContext, useContext, type ReactNode } from "react";

import { ErrorView } from "@/components/error-view";
import { AppLink } from "@/components/link";
import { EnumBadge, Loading, cx } from "@/components/ui";
import { useI18n } from "@/i18n/provider";
import { api } from "@/lib/api/endpoints";
import { type ProjectOut } from "@/lib/api/types";
import { useResource } from "@/lib/hooks/use-resource";

interface ProjectContextValue {
  project: ProjectOut;
  reload: () => void;
  setProject: (project: ProjectOut) => void;
}

const ProjectContext = createContext<ProjectContextValue | null>(null);

export function useProject(): ProjectContextValue {
  const ctx = useContext(ProjectContext);
  if (!ctx) throw new Error("useProject must be used inside <ProjectFrame>");
  return ctx;
}

const SECTIONS = [
  { path: "", key: "projectNav.overview" },
  { path: "/cases", key: "projectNav.cases" },
  { path: "/runs", key: "projectNav.runs" },
  { path: "/sources", key: "projectNav.sources" },
  { path: "/artifacts", key: "projectNav.artifacts" },
  { path: "/approvals", key: "projectNav.approvals" },
  { path: "/discovery", key: "projectNav.discovery" },
  { path: "/integrations", key: "projectNav.integrations" },
  { path: "/audit", key: "projectNav.audit" },
  { path: "/settings", key: "projectNav.settings" },
] as const;

export function projectHref(projectId: string, path = ""): string {
  return `/projects/${encodeURIComponent(projectId)}${path}`;
}

function ProjectNav({ projectId }: { projectId: string }) {
  const { t } = useI18n();
  const pathname = usePathname() ?? "";
  const base = projectHref(projectId);
  return (
    <nav aria-label={t("projectNav.label")} className="mb-5 overflow-x-auto border-b border-line">
      <ul className="flex gap-1">
        {SECTIONS.map((section) => {
          const href = `${base}${section.path}`;
          const active =
            section.path === ""
              ? pathname === base
              : pathname === href || (pathname.startsWith(`${href}/`) && !(section.path === "/cases" && pathname.endsWith("/new")));
          return (
            <li key={section.path}>
              <AppLink
                href={href}
                aria-current={active ? "page" : undefined}
                className={cx(
                  "-mb-px block whitespace-nowrap border-b-2 px-3 py-2 text-sm no-underline",
                  active ? "border-accent font-medium text-fg" : "border-transparent text-muted hover:text-fg",
                )}
              >
                {t(section.key)}
              </AppLink>
            </li>
          );
        })}
      </ul>
    </nav>
  );
}

export function ProjectFrame({ projectId, children }: { projectId: string; children: ReactNode }) {
  const { t, tEnum } = useI18n();
  const { data, error, loading, reload, setData } = useResource(`project:${projectId}`, (signal) =>
    api.getProject(projectId, { signal }),
  );
  if (loading && !data) return <Loading />;
  if (error || !data) return <ErrorView error={error} onRetry={reload} />;
  return (
    <ProjectContext.Provider value={{ project: data, reload, setProject: (p) => setData(p) }}>
      <div className="mb-3">
        <p className="text-xs text-muted">
          <AppLink href="/projects">{t("nav.projects")}</AppLink>
        </p>
        <div className="mt-1 flex flex-wrap items-center gap-2">
          <h1 className="text-xl font-semibold tracking-tight">{data.name}</h1>
          <code className="text-xs text-muted">{data.slug}</code>
          <EnumBadge kind="projectStatus" value={data.status} />
          {data.my_role ? (
            <span className="text-xs text-muted">
              {t("projects.myRole")}: {tEnum("role", data.my_role)}
            </span>
          ) : null}
        </div>
      </div>
      <ProjectNav projectId={projectId} />
      {children}
    </ProjectContext.Provider>
  );
}
