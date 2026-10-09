"use client";

import { AppLink } from "@/components/link";
import { useI18n } from "@/i18n/provider";
import { type ProjectOut } from "@/lib/api/types";

export function Breadcrumbs({ project, items }: { project: ProjectOut | undefined; items: Array<{ href?: string; label: string }> }) {
  const { t } = useI18n();
  return (
    <nav aria-label={t("nav.breadcrumbs")} className="text-xs text-muted">
      <ol className="flex flex-wrap items-center gap-1">
        <li>
          <AppLink href="/projects">{t("nav.projects")}</AppLink>
        </li>
        {project ? (
          <li className="before:mr-1 before:content-['/']">
            <AppLink href={`/projects/${encodeURIComponent(project.id)}`}>{project.name}</AppLink>
          </li>
        ) : null}
        {items.map((item, i) => (
          <li key={i} className="before:mr-1 before:content-['/']">
            {item.href ? <AppLink href={item.href}>{item.label}</AppLink> : <span aria-current="page">{item.label}</span>}
          </li>
        ))}
      </ol>
    </nav>
  );
}
