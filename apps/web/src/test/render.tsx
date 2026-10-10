import { render, type RenderOptions } from "@testing-library/react";
import { type ReactElement, type ReactNode } from "react";

import { Providers } from "@/components/providers";
import { ProjectFrame } from "@/features/projects/project-context";
import { type Locale } from "@/i18n/core";
import { type ProjectOut } from "@/lib/api/types";
import { api, http, HttpResponse, server } from "@/test/server";

export function renderUi(ui: ReactElement, { locale = "en", ...options }: { locale?: Locale } & RenderOptions = {}) {
  const Wrapper = ({ children }: { children: ReactNode }) => (
    <Providers locale={locale} theme="system">
      {children}
    </Providers>
  );
  return render(ui, { wrapper: Wrapper, ...options });
}

/** Renders a project sub-page inside the real ProjectFrame, backed by a mocked GET /projects/{id}. */
export function renderInProject(ui: ReactElement, project: ProjectOut, options: { locale?: Locale } = {}) {
  server.use(http.get(api(`projects/${project.id}`), () => HttpResponse.json(project)));
  return renderUi(<ProjectFrame projectId={project.id}>{ui}</ProjectFrame>, options);
}
