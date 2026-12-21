// SPDX-License-Identifier: Apache-2.0
import { screen, within } from "@testing-library/react";
import { describe, expect, it } from "vitest";

import { Breadcrumbs } from "@/components/breadcrumbs";
import { ApprovalsTable } from "@/features/approvals/approvals-inbox";
import { RunsTable } from "@/features/cases/case-runs";
import { makeApproval, makeProject, makeRun } from "@/test/fixtures";
import { renderUi } from "@/test/render";

/** WCAG 2.5.3: the accessible name of a control contains (here: starts with) its visible text. */
function expectLabelInName(link: HTMLElement) {
  const visible = (link.textContent ?? "").replace(/\s+/g, " ").trim();
  const name = (link.getAttribute("aria-label") ?? visible).replace(/\s+/g, " ").trim();
  expect(visible, link.outerHTML).not.toBe("");
  expect(name.startsWith(visible), `"${name}" does not start with "${visible}"`).toBe(true);
}

// Regression for 2d6767e: the axe gate found breadcrumb links below the 24×24 px target size and
// table links whose aria-label did not contain their visible text (label in name).
describe("axe gate findings stay fixed (WCAG 2.2 target size, label in name)", () => {
  it("[NFR-27] [T-26] every breadcrumb link is an inline-flex target at least 24 px high", () => {
    renderUi(<Breadcrumbs project={makeProject()} items={[{ href: "/projects/prj_demo/runs", label: "Runs" }, { label: "Run" }]} />);
    const nav = screen.getByRole("navigation", { name: "Breadcrumbs" });
    const links = within(nav).getAllByRole("link");
    expect(links).toHaveLength(3);
    for (const link of links) {
      expect(link).toHaveClass("inline-flex", "min-h-6");
    }
    expect(within(nav).getByText("Run")).toHaveAttribute("aria-current", "page");
  });

  it("[NFR-27] [T-26] approval table links are named starting with their visible action", () => {
    renderUi(
      <ApprovalsTable
        caption="Approvals"
        approvals={[makeApproval({ id: "apr_pending" }), makeApproval({ id: "apr_done", status: "APPROVED" })]}
      />,
    );
    const links = screen.getAllByRole("link").filter((link) => link.getAttribute("href")?.includes("apr_"));
    expect(links).toHaveLength(2);
    links.forEach(expectLabelInName);
    expect(links[0]).toHaveAccessibleName(/^Review and decide: .*apr_pending$/);
  });

  it("[NFR-27] [T-26] run table links carry their visible id in the accessible name", () => {
    renderUi(<RunsTable caption="Runs" runs={[makeRun({ id: "run_axe_1", case_id: "case_axe_1" })]} showCase />);
    const runLink = screen.getAllByRole("link").find((link) => link.getAttribute("href") === "/runs/run_axe_1")!;
    const caseLink = screen.getAllByRole("link").find((link) => link.getAttribute("href") === "/cases/case_axe_1")!;
    for (const link of [runLink, caseLink]) {
      expect(link).not.toHaveAttribute("aria-label");
      expectLabelInName(link);
    }
    expect(runLink).toHaveAccessibleName(/^Open run /);
    expect(caseLink).toHaveAccessibleName(/^Open case /);
  });
});
