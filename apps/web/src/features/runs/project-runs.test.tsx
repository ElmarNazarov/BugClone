// SPDX-License-Identifier: Apache-2.0
import { screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { describe, expect, it } from "vitest";

import { ProjectRuns } from "@/features/runs/project-runs";
import { runFiltersFrom } from "@/lib/list-filters";
import { makeProject, makeRun } from "@/test/fixtures";
import { navigation } from "@/test/navigation";
import { renderInProject } from "@/test/render";
import { api, http, page, server } from "@/test/server";

describe("project runs list (FR-40)", () => {
  it("FR-40: reads only known enum values from the URL", () => {
    expect(runFiltersFrom({ status: "FAILED", kind: "replay" })).toEqual({ status: "FAILED", kind: "replay" });
    expect(runFiltersFrom({ status: "DROP TABLE", kind: ["experiment", "x"] })).toEqual({ status: "", kind: "experiment" });
  });

  it("FR-40: lists project runs with server-side status/kind filters and links to run and case", async () => {
    const seen: string[] = [];
    server.use(
      http.get(api("projects/prj_demo/runs"), ({ request }) => {
        const url = new URL(request.url);
        seen.push(url.search);
        const status = url.searchParams.get("status");
        return page(
          status === "FAILED"
            ? [makeRun({ id: "run_f", status: "FAILED", verdict: null })]
            : [makeRun({ id: "run_a", status: "COMPLETED", verdict: "VERIFIED_REPRODUCTION" }), makeRun({ id: "run_f", status: "FAILED" })],
        );
      }),
    );
    const user = userEvent.setup();
    renderInProject(<ProjectRuns initialFilters={{ status: "", kind: "replay" }} />, makeProject());
    const table = await screen.findByRole("table", { name: "Project runs" });
    expect(within(table).getByRole("link", { name: "Open run run_a" })).toHaveAttribute("href", "/runs/run_a");
    expect(within(table).getAllByRole("link", { name: "Open case case_1" })[0]).toHaveAttribute("href", "/cases/case_1");
    expect(seen[0]).toContain("kind=replay");
    expect(screen.getByText("2 run(s) shown.")).toBeInTheDocument();

    await user.selectOptions(screen.getByRole("combobox", { name: "Filter by status" }), "FAILED");
    await waitFor(() => expect(screen.getByText("1 run(s) shown.")).toBeInTheDocument());
    expect(seen.at(-1)).toContain("status=FAILED");
    expect(navigation.router.replace).toHaveBeenLastCalledWith("/projects/prj_demo/runs?status=FAILED&kind=replay", { scroll: false });
  });

  it("FR-40: shows a filtered empty state", async () => {
    server.use(http.get(api("projects/prj_demo/runs"), () => page([])));
    renderInProject(<ProjectRuns />, makeProject());
    expect(await screen.findByText("No runs match these filters.")).toBeInTheDocument();
  });
});
