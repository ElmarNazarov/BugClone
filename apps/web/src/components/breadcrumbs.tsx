// SPDX-License-Identifier: Apache-2.0
"use client";

import { AppLink } from "@/components/link";
import { useI18n } from "@/i18n/provider";
import { type ProjectOut } from "@/lib/api/types";

/** Links are at least 24×24 px (WCAG 2.2 2.5.8 target size), also when wrapped on a phone. */
const CRUMB = "inline-flex min-h-6 items-center";

export function Breadcrumbs({ project, items }: { project: ProjectOut | undefined; items: Array<{ href?: string; label: string }> }) {
  const { t } = useI18n();
  return (
    <nav aria-label={t("nav.breadcrumbs")} className="text-xs text-muted">
      <ol className="flex flex-wrap items-center gap-x-1.5 gap-y-1">
        <li>
          <AppLink href="/projects" className={CRUMB}>
            {t("nav.projects")}
          </AppLink>
        </li>
        {project ? (
          <li className="before:mr-1 before:content-['/']">
            <AppLink href={`/projects/${encodeURIComponent(project.id)}`} className={CRUMB}>
              {project.name}
            </AppLink>
          </li>
        ) : null}
        {items.map((item, i) => (
          <li key={i} className="before:mr-1 before:content-['/']">
            {item.href ? (
              <AppLink href={item.href} className={CRUMB}>
                {item.label}
              </AppLink>
            ) : (
              <span aria-current="page">{item.label}</span>
            )}
          </li>
        ))}
      </ol>
    </nav>
  );
}
