// SPDX-License-Identifier: Apache-2.0
import { render, type RenderOptions } from "@testing-library/react";
import { type ReactElement, type ReactNode } from "react";

import { Providers } from "@/components/providers";
import { SessionProvider } from "@/components/session";
import { ProjectFrame } from "@/features/projects/project-context";
import { type Locale } from "@/i18n/core";
import { type MeOut, type ProjectOut } from "@/lib/api/types";
import { api, http, HttpResponse, server } from "@/test/server";

export interface UiOptions extends RenderOptions {
  locale?: Locale;
  /** Signed-in principal served by a mocked GET /me inside a real SessionProvider. */
  me?: MeOut;
}

export function renderUi(ui: ReactElement, { locale = "en", me, ...options }: UiOptions = {}) {
  if (me) server.use(http.get(api("me"), () => HttpResponse.json(me)));
  const Wrapper = ({ children }: { children: ReactNode }) => (
    <Providers locale={locale} theme="system">
      {me ? <SessionProvider>{children}</SessionProvider> : children}
    </Providers>
  );
  return render(ui, { wrapper: Wrapper, ...options });
}

/** Renders a project sub-page inside the real ProjectFrame, backed by a mocked GET /projects/{id}. */
export function renderInProject(ui: ReactElement, project: ProjectOut, options: Omit<UiOptions, "wrapper"> = {}) {
  server.use(http.get(api(`projects/${project.id}`), () => HttpResponse.json(project)));
  return renderUi(<ProjectFrame projectId={project.id}>{ui}</ProjectFrame>, options);
}
