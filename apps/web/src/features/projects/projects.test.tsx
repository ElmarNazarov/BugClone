// SPDX-License-Identifier: Apache-2.0
import { screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { describe, expect, it } from "vitest";

import { ProjectFrame } from "@/features/projects/project-context";
import { ProjectOverview } from "@/features/projects/project-overview";
import { ProjectsList } from "@/features/projects/projects-list";
import { makeCase, makeProject, makeRun } from "@/test/fixtures";
import { renderInProject, renderUi } from "@/test/render";
import { api, envelope, http, HttpResponse, page, server } from "@/test/server";

describe("projects screens (FR-01, FR-40)", () => {
  it("FR-01: lists projects with role and status and creates a project with an idempotency key", async () => {
    let created: { body: unknown; key: string | null } | null = null;
    server.use(
      http.get(api("projects"), () => page([makeProject()], "next-1")),
      http.post(api("projects"), async ({ request }) => {
        created = { body: await request.json(), key: request.headers.get("idempotency-key") };
        return HttpResponse.json(makeProject({ id: "prj_new", name: "Billing", slug: "billing" }), { status: 201 });
      }),
    );
    const user = userEvent.setup();
    renderUi(<ProjectsList />);
    const table = await screen.findByRole("table", { name: "Projects" });
    expect(within(table).getByRole("link", { name: "Demo Shop" })).toHaveAttribute("href", "/projects/prj_demo");
    expect(within(table).getByText("Owner")).toBeInTheDocument();
    expect(screen.getByRole("button", { name: "Load more" })).toBeInTheDocument();

    await user.type(screen.getByLabelText(/Project name/), "Billing");
    await user.type(screen.getByLabelText("Slug"), "billing");
    await user.click(screen.getByRole("button", { name: "Create" }));
    expect(await screen.findByText("Project “Billing” created.")).toBeInTheDocument();
    expect(created).toMatchObject({ body: { name: "Billing", slug: "billing", profile: "local_trusted" } });
    expect(created!.key).toMatch(/[0-9a-f-]{20,}/);
    expect(within(table).getByRole("link", { name: "Billing" })).toBeInTheDocument();
  });

  it("NFR-27: invalid slugs are reported inline and block submission", async () => {
    server.use(
      http.get(api("projects"), () => page([])),
      http.get(api("capabilities"), () => HttpResponse.json({ tool_version: "0.9.0", components: [] })),
    );
    const user = userEvent.setup();
    renderUi(<ProjectsList />);
    expect(await screen.findByText("No projects yet. Create the first one.")).toBeInTheDocument();
    await user.type(screen.getByLabelText(/Project name/), "X");
    await user.type(screen.getByLabelText("Slug"), "-bad");
    const slug = screen.getByLabelText("Slug");
    expect(slug).toHaveAttribute("aria-invalid", "true");
    expect(slug).toHaveAccessibleDescription(/Lowercase letters/);
    expect(screen.getByRole("button", { name: "Create" })).toBeDisabled();
  });

  it("NFR-28: renders the projects page in Russian", async () => {
    server.use(http.get(api("projects"), () => page([makeProject()])));
    renderUi(<ProjectsList />, { locale: "ru" });
    expect(await screen.findByRole("heading", { level: 1, name: "Проекты" })).toBeInTheDocument();
    expect(await screen.findByText("Владелец")).toBeInTheDocument();
  });

  it("FR-39: overview shows active cases, failed runs, budget and policy", async () => {
    const project = makeProject();
    server.use(
      http.get(api("projects/prj_demo/cases"), () =>
        page([
          makeCase({ id: "c1", title: "Overshipping", state: "IN_PROGRESS", latest_run_id: "r1" }),
          makeCase({ id: "c2", title: "Old one", state: "CLOSED", latest_run_id: "r2" }),
        ]),
      ),
      http.get(api("runs/r1"), () => HttpResponse.json(makeRun({ id: "r1", case_id: "c1", status: "SEARCHING" }))),
      http.get(api("runs/r2"), () => HttpResponse.json(makeRun({ id: "r2", case_id: "c2", status: "FAILED", waiting_reason: null }))),
      http.get(api("capabilities"), () =>
        HttpResponse.json({ tool_version: "0.9.0", components: [{ component: "docker", level: "supported" }, { component: "gvisor", level: "unsupported", remediation: "Install runsc" }] }),
      ),
    );
    renderInProject(<ProjectOverview />, project);
    expect(await screen.findByRole("heading", { level: 1, name: "Demo Shop" })).toBeInTheDocument();
    expect(await screen.findByRole("link", { name: "Overshipping" })).toHaveAttribute("href", "/cases/c1");
    expect(screen.queryByRole("link", { name: "Old one" })).not.toBeInTheDocument();
    const failed = screen.getByRole("region", { name: "Failed runs" });
    await waitFor(() => expect(within(failed).getByText("Failed")).toBeInTheDocument());
    expect(within(failed).getByText("Old one")).toBeInTheDocument();
    expect(await screen.findByText("Install runsc")).toBeInTheDocument();
    expect(screen.getByText("1,800 s")).toBeInTheDocument();
    expect(screen.getByRole("navigation", { name: "Project sections" })).toBeInTheDocument();
  });

  it("[T-01] a project the user cannot see shows a not-found message (FR-01)", async () => {
    server.use(http.get(api("projects/prj_x"), () => envelope(404, "NOT_FOUND", "Project not found")));
    renderUi(<ProjectFrame projectId="prj_x">child</ProjectFrame>);
    expect(await screen.findByText("Not found, or you do not have access to it.")).toBeInTheDocument();
    expect(screen.queryByText("child")).not.toBeInTheDocument();
  });

  it("FP-31: an empty install shows a first-run guide with an honest environment check", async () => {
    server.use(
      http.get(api("projects"), () => page([])),
      http.get(api("capabilities"), () =>
        HttpResponse.json({
          tool_version: "0.9.0",
          components: [
            { component: "docker", level: "supported" },
            { component: "media-tools:tesseract", level: "blocked", detail: "tesseract not found in the media image", remediation: "rebuild the media image with tesseract-ocr" },
          ],
        }),
      ),
    );
    renderUi(<ProjectsList />);
    expect(await screen.findByRole("heading", { name: "Welcome to BugClone" })).toBeInTheDocument();
    const steps = screen.getByRole("list", { name: "Steps to the first reproduction" });
    expect(within(steps).getAllByRole("listitem")).toHaveLength(4);
    expect(within(steps).getByRole("link", { name: "Go to the form" })).toHaveAttribute("href", "#create-project");
    expect(await screen.findByText("1 component(s) are not available. Features that need them report BLOCKED with the reason below.")).toBeInTheDocument();
    expect(screen.getByText("tesseract not found in the media image")).toBeInTheDocument();
    expect(screen.getByText("rebuild the media image with tesseract-ocr")).toBeInTheDocument();
    expect(document.getElementById("create-project")).toContainElement(screen.getByLabelText(/Project name/));
  });

  it("FP-31: a project without cases shows a getting-started checklist linking each step", async () => {
    server.use(
      http.get(api("projects/prj_demo/cases"), () => page([])),
      http.get(api("capabilities"), () => HttpResponse.json({ tool_version: "0.9.0", components: [] })),
    );
    renderInProject(<ProjectOverview />, makeProject());
    const panel = await screen.findByRole("region", { name: "Getting started" });
    expect(within(panel).getByRole("link", { name: "Sources" })).toHaveAttribute("href", "/projects/prj_demo/sources");
    expect(within(panel).getByRole("link", { name: "New case" })).toHaveAttribute("href", "/projects/prj_demo/cases/new");
    expect(within(panel).getByRole("link", { name: "Discovery" })).toHaveAttribute("href", "/projects/prj_demo/discovery");
  });
});
