// SPDX-License-Identifier: Apache-2.0
import { act, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { describe, expect, expectTypeOf, it, vi } from "vitest";

import { CAMPAIGN_POLL_MS, CampaignDetail, FindingDetail, handoffOf } from "@/features/discovery/campaign-detail";
import { buildDiscoverySpec, DiscoveryView } from "@/features/discovery/discovery-view";
import { regionBox, VisualComparison } from "@/features/cases/visual-comparison";
import { type FindingHandoff } from "@/lib/api/endpoints";
import { type CampaignOut, type DiscoverySpec, type FindingOut } from "@/lib/api/types";
import { makeProject } from "@/test/fixtures";
import { renderInProject, renderUi } from "@/test/render";
import { api, envelope, http, HttpResponse, page, server } from "@/test/server";

const spec: DiscoverySpec = { project_id: "prj_demo", source_ref: "abc1234", strategies: ["model_based"] };

function campaign(overrides: Partial<CampaignOut> = {}): CampaignOut {
  return {
    id: "cmp_1",
    project_id: "prj_demo",
    created_at: "2026-12-01T10:00:00Z",
    created_by: "usr_owner",
    spec,
    spec_hash: "d".repeat(64),
    status: "EXPLORING",
    episodes_done: 3,
    actions_done: 120,
    findings_count: 1,
    verified_findings: 0,
    ...overrides,
  };
}

describe("discovery lab (§21, graceful degradation)", () => {
  it("[FR-40] shows a clear notice when the API has no discovery routes (404)", async () => {
    server.use(
      http.get(api("projects/prj_demo/discovery/campaigns"), () => envelope(404, "NOT_FOUND", "Not Found")),
      http.get(api("projects/prj_demo/invariants"), () => envelope(404, "NOT_FOUND", "Not Found")),
    );
    const user = userEvent.setup();
    renderInProject(<DiscoveryView />, makeProject());
    expect(await screen.findByText("Discovery API routes are not available on the connected server yet.")).toBeInTheDocument();
    expect(screen.getByText("This feature is not available on the connected API yet.")).toBeInTheDocument();
    await user.click(screen.getByRole("tab", { name: "Invariants" }));
    expect(await screen.findByText("Discovery API routes are not available on the connected server yet.")).toBeInTheDocument();
  });

  it("FR-40: builds a bounded discovery spec from the form", () => {
    expect(
      buildDiscoverySpec("prj_demo", {
        sourceRef: " src_1 ",
        profile: "",
        strategies: ["model_based"],
        capabilities: ["ui_actions"],
        invariants: "inv_1, inv_2",
        routes: "/orders\n/orders/{id}\n",
        operations: "",
        maxWall: 600,
        maxActions: 100,
        maxEpisodes: 5,
        seed: 7,
      }),
    ).toEqual({
      project_id: "prj_demo",
      mode: "autonomous_discovery",
      source_ref: "src_1",
      profile: "local_trusted",
      strategies: ["model_based"],
      allowed_capabilities: ["ui_actions"],
      invariants: ["inv_1", "inv_2"],
      allowed_routes: ["/orders", "/orders/{id}"],
      allowed_operations: [],
      budget: { max_wall_seconds: 600, max_actions: 100, max_episodes: 5 },
      seed: 7,
    });
  });

  it("FR-39: lists campaigns and pauses a running campaign", async () => {
    let current = campaign();
    server.use(
      http.get(api("projects/prj_demo/discovery/campaigns"), () => page([current])),
      http.get(api("discovery/campaigns/cmp_1"), () => HttpResponse.json(current)),
      http.get(api("projects/prj_demo"), () => HttpResponse.json(makeProject())),
      http.get(api("discovery/campaigns/cmp_1/coverage"), () => envelope(404, "NOT_FOUND", "none")),
      http.get(api("discovery/campaigns/cmp_1/findings"), () =>
        page([
          {
            id: "fnd_1",
            campaign_id: "cmp_1",
            status: "CANDIDATE",
            fingerprint: "fp1",
            expected: "stock >= 0",
            actual: "stock = -1",
            confidence: "LIKELY",
            occurrence_count: 2,
          },
        ]),
      ),
      http.post(api("discovery/campaigns/cmp_1/pause"), () => {
        current = campaign({ status: "PAUSED" });
        return HttpResponse.json(current);
      }),
    );
    const user = userEvent.setup();
    const view = renderInProject(<DiscoveryView />, makeProject());
    const table = await screen.findByRole("table", { name: "Campaigns" });
    expect(within(table).getByText("Exploring")).toBeInTheDocument();
    view.unmount();

    renderUi(<CampaignDetail campaignId="cmp_1" />);
    expect(await screen.findByText("stock = -1")).toBeInTheDocument();
    await user.click(screen.getByRole("button", { name: "Pause" }));
    await waitFor(() => expect(screen.getByRole("button", { name: "Resume" })).toBeInTheDocument());
  });
});

describe("visual comparison (FR-23 visual, TH-17)", () => {
  it("FR-08: normalizes changed regions from bbox or pixel rectangles", () => {
    const box = regionBox({ bbox: [0.1, 0.2, 0.5, 0.6] }, null);
    expect(box).not.toBeNull();
    for (const [key, value] of Object.entries({ x: 0.1, y: 0.2, w: 0.4, h: 0.4 })) {
      expect(box![key as keyof NonNullable<typeof box>]).toBeCloseTo(value);
    }
    expect(regionBox({ x: 100, y: 50, width: 200, height: 100 }, [1000, 500])).toEqual({ x: 0.1, y: 0.1, w: 0.2, h: 0.2 });
    expect(regionBox({ x: 1 }, [10, 10])).toBeNull();
    expect(regionBox({ bbox: [0, 0, 2, 2] }, null)).toBeNull();
  });

  it("TH-17: shows the comparison with a disclaimer and loads images through short-lived links", async () => {
    server.use(
      http.get(api("cases/case_1/visual-comparison"), () =>
        HttpResponse.json({
          case_id: "case_1",
          conclusion: "DIFFERENT",
          pixel_diff_ratio: 0.042,
          viewport: [1280, 720],
          expected_artifact_id: "art_e",
          actual_artifact_id: "art_a",
          regions: [{ bbox: [0.1, 0.1, 0.3, 0.2] }],
          dom_differences: ["button#pay hidden"],
        }),
      ),
      http.post(api("artifacts/:id/download-link"), ({ params }) =>
        HttpResponse.json({ url: `/api/v1/artifacts/${String(params.id)}/download?sig=s`, expires_at: "2026-12-01T10:05:00Z" }),
      ),
    );
    const user = userEvent.setup();
    renderUi(<VisualComparison caseId="case_1" />);
    expect(await screen.findByText("A visual difference alone does not establish a diagnosis.")).toBeInTheDocument();
    expect(await screen.findByText("Different")).toBeInTheDocument();
    expect(screen.getByText("button#pay hidden")).toBeInTheDocument();
    await user.click(screen.getByRole("button", { name: "Load images" }));
    expect(await screen.findByRole("img", { name: "Expected screenshot" })).toHaveAttribute("src", "/api/proxy/artifacts/art_e/download?sig=s");
    await user.click(screen.getByLabelText("Overlay"));
    expect(screen.getByLabelText("Actual image opacity")).toHaveAttribute("aria-valuetext", "50%");
  });

  it("FR-23: cases without a visual comparison show an empty state", async () => {
    server.use(http.get(api("cases/case_1/visual-comparison"), () => envelope(404, "NOT_FOUND", "none")));
    renderUi(<VisualComparison caseId="case_1" />);
    expect(await screen.findByText("No visual comparison for this case.")).toBeInTheDocument();
  });
});

function finding(overrides: Partial<FindingOut> = {}): FindingOut {
  return {
    id: "fnd_1",
    campaign_id: "cmp_1",
    status: "VERIFIED_DEFECT",
    fingerprint: "fp1",
    expected: "stock >= 0",
    actual: "stock = -1",
    confidence: "LIKELY",
    occurrence_count: 2,
    ...overrides,
  };
}

describe("discovery review and hand-off (FR-39, FR-44, FR-49)", () => {
  it("FR-49: invariants show their translated scope and review status", async () => {
    server.use(
      http.get(api("projects/prj_demo/discovery/campaigns"), () => page([])),
      http.get(api("projects/prj_demo/invariants"), () =>
        page([
          {
            id: "inv_row_1",
            project_id: "prj_demo",
            invariant_id: "stock_non_negative",
            version: 1,
            review_status: "APPROVED",
            created_by: "usr_owner",
            created_at: "2026-12-01T10:00:00Z",
            spec: { invariant_id: "stock_non_negative", scope: "store", description: "Stock never negative", provenance: { source: "user" } },
          },
          {
            id: "inv_row_2",
            project_id: "prj_demo",
            invariant_id: "total_matches",
            version: 2,
            review_status: "PROPOSED",
            created_by: "usr_owner",
            created_at: "2026-12-01T10:00:00Z",
            spec: { invariant_id: "total_matches", scope: "api", provenance: { source: "model" } },
          },
        ]),
      ),
    );
    const user = userEvent.setup();
    renderInProject(<DiscoveryView />, makeProject());
    await user.click(await screen.findByRole("tab", { name: "Invariants" }));
    const table = await screen.findByRole("table", { name: "Invariants" });
    const rows = within(table).getAllByRole("row").slice(1);
    expect(within(rows[0]!).getByText("Data store")).toBeInTheDocument();
    expect(within(rows[0]!).getByText("Approved")).toBeInTheDocument();
    expect(within(rows[1]!).getByText("Proposed (needs review)")).toBeInTheDocument();
  });

  it("FR-39: a running campaign is re-read, its status change is announced and coverage labels are translated", async () => {
    let current = campaign();
    let findingsCalls = 0;
    server.use(
      http.get(api("discovery/campaigns/cmp_1"), () => HttpResponse.json(current)),
      http.get(api("projects/prj_demo"), () => HttpResponse.json(makeProject())),
      http.get(api("discovery/campaigns/cmp_1/coverage"), () =>
        HttpResponse.json({ campaign_id: "cmp_1", metrics: [{ metric_kind: "routes", numerator: 3, denominator: 4, source: "openapi" }] }),
      ),
      http.get(api("discovery/campaigns/cmp_1/findings"), () => {
        findingsCalls += 1;
        return page(findingsCalls === 1 ? [finding()] : [finding(), finding({ id: "fnd_2", actual: "total = 0" })]);
      }),
    );
    const intervals: Array<{ fn: () => void; ms: number }> = [];
    const spy = vi.spyOn(window, "setInterval").mockImplementation(((fn: () => void, ms?: number) => {
      intervals.push({ fn, ms: ms ?? 0 });
      return intervals.length;
    }) as typeof window.setInterval);
    try {
      renderUi(<CampaignDetail campaignId="cmp_1" />);
      expect(await screen.findByText("stock = -1")).toBeInTheDocument();
      expect(await screen.findByText("Routes")).toBeInTheDocument();
      expect(screen.getByText("OpenAPI contract")).toBeInTheDocument();
      const poll = intervals.find((i) => i.ms === CAMPAIGN_POLL_MS);
      expect(poll).toBeDefined();
      current = campaign({ status: "COMPLETED", findings_count: 2 });
      await act(async () => {
        poll!.fn();
      });
      expect(await screen.findByText("Campaign status: Finished.")).toBeInTheDocument();
      expect(await screen.findByText("total = 0")).toBeInTheDocument();
    } finally {
      spy.mockRestore();
    }
  });

  it("[FR-44] [NFR-27] reproducing a finding links the plan approval, the plan and the case instead of navigating away", async () => {
    const handedOff = finding({ case_id: "case_9" });
    server.use(
      http.get(api("discovery/findings/fnd_1"), () => HttpResponse.json(finding())),
      http.get(api("discovery/campaigns/cmp_1"), () => HttpResponse.json(campaign())),
      http.get(api("projects/prj_demo"), () => HttpResponse.json(makeProject())),
      http.post(api("discovery/findings/fnd_1/reproduce"), () =>
        HttpResponse.json(
          {
            finding_id: "fnd_1",
            case_id: "case_9",
            run_id: null,
            plan_id: "plan_9",
            approval_id: "apr_9",
            status: "WAITING_APPROVAL",
            deduplicated: false,
            finding: handedOff,
          },
          { status: 202 },
        ),
      ),
    );
    const user = userEvent.setup();
    renderUi(<FindingDetail findingId="fnd_1" />);
    await user.click(await screen.findByRole("button", { name: "Reproduce as case" }));
    expect(await screen.findByText("A case and its test plan were created. Review and approve the plan to start reproduction.")).toBeInTheDocument();
    const approval = screen.getByRole("link", { name: "Review the plan approval" });
    expect(approval).toHaveAttribute("href", "/approvals/apr_9");
    expect(approval).toHaveFocus();
    expect(screen.getByRole("link", { name: "Review the test plan" })).toHaveAttribute("href", "/cases/case_9?tab=plan");
    expect(screen.getByRole("link", { name: "Open the case" })).toHaveAttribute("href", "/cases/case_9");
    expect(screen.getByText("Waiting for plan approval")).toBeInTheDocument();
    expect(screen.queryByRole("link", { name: "Open the reproduction run" })).not.toBeInTheDocument();
    expect(screen.queryByRole("button", { name: "Reproduce as case" })).not.toBeInTheDocument();
  });

  it("[FR-44] a queued hand-off links its reproduction run, and the finding shows it afterwards", async () => {
    server.use(
      http.get(api("discovery/findings/fnd_1"), () => HttpResponse.json(finding())),
      http.get(api("discovery/campaigns/cmp_1"), () => HttpResponse.json(campaign())),
      http.get(api("projects/prj_demo"), () => HttpResponse.json(makeProject())),
      http.post(api("discovery/findings/fnd_1/reproduce"), () =>
        HttpResponse.json(
          {
            finding_id: "fnd_1",
            case_id: "case_9",
            run_id: "run_9",
            plan_id: "plan_9",
            approval_id: null,
            status: "QUEUED",
            deduplicated: false,
            finding: finding({ case_id: "case_9", reproduction_run_id: "run_9" }),
          },
          { status: 202 },
        ),
      ),
    );
    const user = userEvent.setup();
    renderUi(<FindingDetail findingId="fnd_1" />);
    await user.click(await screen.findByRole("button", { name: "Reproduce as case" }));
    const run = await screen.findByRole("link", { name: "Open the reproduction run" });
    expect(run).toHaveAttribute("href", "/runs/run_9");
    expect(screen.getByRole("link", { name: "Review the test plan" })).toHaveFocus();
    expect(screen.getByText("A case was created and reproduction is queued.")).toBeInTheDocument();
    // the finding's own details now carry the reproduction run
    expect(screen.getAllByRole("link", { name: /run_9/ }).some((link) => link.getAttribute("href") === "/runs/run_9")).toBe(true);
  });

  it("[FR-44] decodes both hand-off shapes tolerantly", () => {
    expect(handoffOf({ ...finding({ case_id: "case_1", reproduction_run_id: "run_1" }) }, "fnd_1")).toMatchObject({
      caseId: "case_1",
      runId: "run_1",
      planId: null,
      approvalId: null,
      status: "QUEUED",
      deduplicated: false,
    });
    expect(handoffOf({ finding_id: "fnd_1", case_id: "case_2", status: "DEDUPLICATED", deduplicated: true }, "fnd_1")).toMatchObject({
      caseId: "case_2",
      runId: null,
      approvalId: null,
      status: "DEDUPLICATED",
      deduplicated: true,
      finding: null,
    });
    // an older API that answered with the case id only still yields a case link
    expect(handoffOf({ id: "case_3" }, "fnd_1")).toMatchObject({ caseId: "case_3", status: "QUEUED" });
  });

  it("[FR-44] a hand-off status is an open string, not the intersection of the finding and hand-off enums", () => {
    // Regression for 584e4d0: FindingHandoff intersected FindingOut["status"] with FindingReproduceOut["status"],
    // two disjoint unions, so no real hand-off reply (QUEUED, WAITING_APPROVAL, …) type-checked.
    expectTypeOf<FindingHandoff["status"]>().toEqualTypeOf<string | undefined>();
    const waiting: FindingHandoff = { finding_id: "fnd_1", case_id: "case_4", plan_id: "pln_4", approval_id: "apr_4", status: "WAITING_APPROVAL" };
    expect(handoffOf(waiting, "fnd_1")).toMatchObject({ caseId: "case_4", planId: "pln_4", approvalId: "apr_4", status: "WAITING_APPROVAL" });
    // a status added by a newer API is carried through, not rejected
    const future: FindingHandoff = { finding_id: "fnd_1", case_id: "case_5", status: "SCHEDULED" };
    expect(handoffOf(future, "fnd_1")).toMatchObject({ caseId: "case_5", status: "SCHEDULED", deduplicated: false });
  });

  it("[FR-44] [FR-39] a campaign waiting for approval names the approval type and counts its model calls", async () => {
    server.use(
      http.get(api("discovery/campaigns/cmp_1"), () =>
        HttpResponse.json(
          campaign({ status: "WAITING_APPROVAL", pending_approval_id: "apr_c", pending_approval_type: "ENABLE_DEPENDENCY_EGRESS", llm_calls: 3 }),
        ),
      ),
      http.get(api("projects/prj_demo"), () => HttpResponse.json(makeProject())),
      http.get(api("discovery/campaigns/cmp_1/coverage"), () => envelope(404, "NOT_FOUND", "no coverage")),
      http.get(api("discovery/campaigns/cmp_1/findings"), () => page([])),
    );
    renderUi(<CampaignDetail campaignId="cmp_1" />);
    expect(await screen.findByText("The campaign waits for: Enable dependency egress.")).toBeInTheDocument();
    expect(screen.getByRole("link", { name: "Review approval" })).toHaveAttribute("href", "/approvals/apr_c");
    expect(screen.getByText(/^3 of \d+$/)).toBeInTheDocument();
  });
});
