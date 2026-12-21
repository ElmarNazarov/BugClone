// SPDX-License-Identifier: Apache-2.0
import { screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { describe, expect, it } from "vitest";

import { describeLocator } from "@/features/cases/case-analysis";
import { CaseDetail } from "@/features/cases/case-detail";
import { buildCaseCreate, CaseWizard } from "@/features/cases/case-wizard";
import { translate } from "@/i18n/core";
import { type AnalysisOut, type ApprovalDecision, type CaseCreate } from "@/lib/api/types";
import { makeApproval, makeArtifact, makeCase, makePlan, makeProject } from "@/test/fixtures";
import { navigation } from "@/test/navigation";
import { renderInProject, renderUi } from "@/test/render";
import { api, envelope, http, HttpResponse, page, server } from "@/test/server";

const t = (key: Parameters<typeof translate>[1], params?: Record<string, string | number>) => translate("en", key, params);

const analysis: AnalysisOut = {
  case_id: "case_1",
  verdict_hint: "NEEDS_INPUT",
  observations: [
    {
      id: "obs_1",
      case_id: "case_1",
      fact_kind: "OBSERVED",
      confidence_class: "CONFIRMED",
      text_sanitized: "Order shows shipped 18 of 15",
      extractor: "ocr",
      locator: { artifact_id: "art_1", page: 2, bbox: [10, 20, 30, 40] },
    },
    { id: "obs_2", case_id: "case_1", fact_kind: "INFERRED", text_sanitized: "Probably a double submit", locator: null },
  ],
  hypotheses: [{ id: "hyp_1", case_id: "case_1", statement: "Retry duplicates shipment rows", state: "HYPOTHESIS", predicted_signal: "2 shipment rows" }],
  missing_inputs: [{ field: "order_id", question: "Which order id reproduces it?", blocking: true }],
  code_refs: [{ path: "app/shipments.py", line: 42, commit: "abc1234", symbol: "ship", verified: true }],
  plan: makePlan(),
  plan_approval_id: "apr_1",
};

function mockCase(overrides: { analysis?: AnalysisOut | null } = {}) {
  server.use(
    http.get(api("cases/case_1"), () => HttpResponse.json(makeCase())),
    http.get(api("projects/prj_demo"), () => HttpResponse.json(makeProject())),
    http.get(api("cases/case_1/analysis"), () =>
      overrides.analysis === null ? envelope(404, "NOT_FOUND", "No analysis") : HttpResponse.json(overrides.analysis ?? analysis),
    ),
    http.get(api("cases/case_1/artifacts"), () => page([])),
  );
}

describe("case intake wizard (FR-02, FR-03, NFR-27)", () => {
  it("FR-02: builds the CaseCreate body with expected/actual predicates and an idempotency key", () => {
    const body: CaseCreate = buildCaseCreate(
      {
        title: "  Overshipping ",
        description: "",
        category: "api",
        expectedKind: "predicate",
        expected: "shipped <= ordered",
        observedKind: "text",
        observed: " ",
        sourceId: "",
        profile: "hardened",
        dataMode: "synthetic_only",
        budgets: { wall_seconds: 60, max_candidates: 5, max_llm_calls: 0, max_tokens: 0 },
        external: false,
      },
      "key-1",
    );
    expect(body).toMatchObject({
      title: "Overshipping",
      description: null,
      expected: { kind: "predicate", text: "shipped <= ordered" },
      observed: null,
      source_id: null,
      run_profile: "hardened",
      idempotency_key: "key-1",
    });
  });

  it("[G-06] [T-26] walks the wizard by keyboard, uploads evidence and attaches it to the new case (FR-02, FR-03)", async () => {
    let created: CaseCreate | null = null;
    const attached: unknown[] = [];
    server.use(
      http.get(api("projects/prj_demo/sources"), () => page([])),
      http.post(api("projects/prj_demo/artifacts"), () =>
        HttpResponse.json(makeArtifact({ id: "art_9", original_name: "order.png", status: "VALIDATED" }), { status: 201 }),
      ),
      http.post(api("projects/prj_demo/cases"), async ({ request }) => {
        created = (await request.json()) as CaseCreate;
        return HttpResponse.json(makeCase({ id: "case_new", state: "DRAFT" }), { status: 201 });
      }),
      http.post(api("cases/case_new/artifacts"), async ({ request }) => {
        attached.push(await request.json());
        return HttpResponse.json({ case_id: "case_new", artifact_id: "art_9", role: "screenshot" }, { status: 201 });
      }),
    );
    const user = userEvent.setup();
    renderInProject(<CaseWizard />, makeProject());

    await user.click(await screen.findByRole("button", { name: t("common.next") }));
    expect(screen.getByText(t("wizard.titleRequired"))).toBeInTheDocument();
    await user.type(screen.getByLabelText(new RegExp(t("wizard.caseTitle"))), "Overshipping");
    await user.keyboard("{Tab}");
    await user.click(screen.getByRole("button", { name: t("common.next") }));

    const heading = await screen.findByRole("heading", { name: new RegExp(t("wizard.step.expectation")) });
    await waitFor(() => expect(heading).toHaveFocus());
    expect(screen.getByText(t("wizard.noExpectedWarning"))).toBeInTheDocument();
    await user.type(screen.getByLabelText(t("wizard.expected"), { exact: false }), "shipped <= ordered");
    await user.type(screen.getByLabelText(t("wizard.observed"), { exact: false }), "shipped 18 > ordered 15");
    expect(screen.queryByText(t("wizard.noExpectedWarning"))).not.toBeInTheDocument();
    await user.click(screen.getByRole("button", { name: t("common.next") }));

    expect(await screen.findByText(t("wizard.noSources"))).toBeInTheDocument();
    await user.click(screen.getByRole("button", { name: t("common.next") }));

    await user.upload(await screen.findByLabelText(t("artifacts.files")), new File(["png"], "order.png", { type: "image/png" }));
    await user.click(screen.getByRole("button", { name: t("artifacts.uploadButton") }));
    expect(await screen.findByText("order.png")).toBeInTheDocument();
    await user.click(screen.getByRole("button", { name: t("common.next") }));

    expect(await screen.findByRole("heading", { name: new RegExp(t("wizard.step.review")) })).toBeInTheDocument();
    expect(screen.getByText("Predicate: shipped <= ordered")).toBeInTheDocument();
    await user.click(screen.getByRole("button", { name: t("wizard.submit") }));

    await waitFor(() => expect(navigation.router.push).toHaveBeenCalledWith("/cases/case_new"));
    expect(created).toMatchObject({
      title: "Overshipping",
      expected: { kind: "predicate", text: "shipped <= ordered" },
      observed: { kind: "text", text: "shipped 18 > ordered 15" },
      data_mode: "synthetic_only",
      external_provider_allowed: false,
    });
    expect(created!.idempotency_key).toBeTruthy();
    expect(attached).toEqual([{ artifact_id: "art_9", role: "screenshot" }]);
  });
});

describe("case detail (FR-08, FR-09, FR-12, TH-11, TH-17)", () => {
  it("FR-08: every observation shows its evidence locator, or is flagged as unconfirmable", async () => {
    mockCase();
    const user = userEvent.setup();
    renderUi(<CaseDetail caseId="case_1" />);
    expect(await screen.findByRole("heading", { level: 1, name: "Shipped quantity exceeds ordered" })).toBeInTheDocument();
    await user.click(screen.getByRole("tab", { name: t("case.tab.analysis") }));
    const observations = await screen.findByRole("table", { name: t("analysis.observations") });
    const rows = within(observations).getAllByRole("row");
    expect(rows[1]).toHaveTextContent("page 2 · region 10, 20, 30, 40");
    expect(rows[2]).toHaveTextContent(t("analysis.unconfirmedNoLocator"));
    expect(screen.getByText(t("analysis.hypothesesNote"))).toBeInTheDocument();
    expect(screen.getByText("Retry duplicates shipment rows")).toBeInTheDocument();
  });

  it("FR-09: missing inputs are listed as questions instead of invented values", async () => {
    mockCase();
    const user = userEvent.setup();
    renderUi(<CaseDetail caseId="case_1" />);
    await user.click(await screen.findByRole("tab", { name: t("case.tab.analysis") }));
    const missing = await screen.findByRole("table", { name: t("analysis.missing") });
    expect(within(missing).getByText("Which order id reproduces it?")).toBeInTheDocument();
    expect(within(missing).getByText("order_id")).toBeInTheDocument();
  });

  it("FR-08: describes all locator kinds", () => {
    expect(describeLocator({ artifact_id: "a", start_ms: 100, end_ms: 250 }, t)).toBe("100–250 ms");
    expect(describeLocator({ artifact_id: "a", frame_index: 7, event_id: "e1" }, t)).toBe("frame 7 · event e1");
    expect(describeLocator({ artifact_id: "a", line: 12, jsonpath: "$.items[0]" }, t)).toBe("line 12 · path $.items[0]");
    expect(describeLocator({ artifact_id: "a" }, t)).toBe("whole file");
  });

  it("FR-09: a case without analysis offers to run the analyzer", async () => {
    let analyzeKey: string | null = null;
    mockCase({ analysis: null });
    server.use(
      http.post(api("cases/case_1/analyze"), ({ request }) => {
        analyzeKey = request.headers.get("idempotency-key");
        return HttpResponse.json({ ...analysis, plan: null, plan_approval_id: null });
      }),
    );
    const user = userEvent.setup();
    renderUi(<CaseDetail caseId="case_1" />);
    await user.click(await screen.findByRole("tab", { name: t("case.tab.analysis") }));
    expect(await screen.findByText(t("analysis.empty"))).toBeInTheDocument();
    await user.click(screen.getByRole("button", { name: t("analysis.run") }));
    expect(await screen.findByText("Order shows shipped 18 of 15")).toBeInTheDocument();
    expect(analyzeKey).toBeTruthy();
  });

  it("TH-11/FR-12: plan review shows the OracleSpec and approves the exact scope hash", async () => {
    mockCase();
    let decision: ApprovalDecision | null = null;
    server.use(
      http.get(api("approvals/apr_1"), () => HttpResponse.json(makeApproval())),
      http.post(api("approvals/apr_1/decide"), async ({ request }) => {
        decision = (await request.json()) as ApprovalDecision;
        return HttpResponse.json(makeApproval({ status: "APPROVED", approved_by: "usr_owner" }));
      }),
    );
    const user = userEvent.setup();
    renderUi(<CaseDetail caseId="case_1" />, { me: { id: "usr_owner", kind: "user", display_name: "Owner", subject: "owner" } });
    await user.click(await screen.findByRole("tab", { name: t("case.tab.plan") }));
    expect(await screen.findByText("oracle_shipments")).toBeInTheDocument();
    expect(screen.getByRole("heading", { level: 2, name: t("plan.approval") })).toBeInTheDocument();
    expect(await screen.findByText("f".repeat(64))).toBeInTheDocument();

    const approve = screen.getByRole("button", { name: t("approval.approve") });
    expect(approve).toBeDisabled();
    await user.click(screen.getByLabelText(t("approval.confirm", { hash: "f".repeat(16) })));
    await user.type(screen.getByLabelText(t("approval.comment")), "Looks scoped");
    await user.click(approve);
    expect(await screen.findByText(t("approval.decided", { status: "Approved" }))).toBeInTheDocument();
    expect(decision).toEqual({ decision: "approve", reviewed_scope_hash: "f".repeat(64), comment: "Looks scoped" });
  });

  it("T-21: an expired approval cannot be decided", async () => {
    mockCase();
    server.use(http.get(api("approvals/apr_1"), () => HttpResponse.json(makeApproval({ expires_at: "2020-01-01T00:00:00Z" }))));
    const user = userEvent.setup();
    renderUi(<CaseDetail caseId="case_1" />);
    await user.click(await screen.findByRole("tab", { name: t("case.tab.plan") }));
    expect(await screen.findByText(t("approval.expiredNow"))).toBeInTheDocument();
    expect(screen.queryByRole("button", { name: t("approval.approve") })).not.toBeInTheDocument();
  });

  it("TH-17: service principals (agents) can never decide approvals", async () => {
    mockCase();
    server.use(http.get(api("approvals/apr_1"), () => HttpResponse.json(makeApproval())));
    const user = userEvent.setup();
    renderUi(<CaseDetail caseId="case_1" />, { me: { id: "svc_agent", kind: "service", display_name: "Agent", subject: "agent" } });
    await user.click(await screen.findByRole("tab", { name: t("case.tab.plan") }));
    expect(await screen.findByText(t("approval.serviceCannotDecide"))).toBeInTheDocument();
    expect(screen.queryByRole("button", { name: t("approval.approve") })).not.toBeInTheDocument();
  });

  it("NFR-27/T-26: case tabs follow the WAI-ARIA keyboard pattern", async () => {
    mockCase();
    const user = userEvent.setup();
    renderUi(<CaseDetail caseId="case_1" />);
    const overview = await screen.findByRole("tab", { name: t("case.tab.overview") });
    expect(overview).toHaveAttribute("aria-selected", "true");
    overview.focus();
    await user.keyboard("{ArrowRight}");
    const evidence = screen.getByRole("tab", { name: t("case.tab.evidence") });
    expect(evidence).toHaveFocus();
    expect(evidence).toHaveAttribute("aria-selected", "true");
    await user.keyboard("{End}");
    expect(screen.getByRole("tab", { name: t("case.tab.visual") })).toHaveFocus();
    await user.keyboard("{Home}");
    expect(overview).toHaveFocus();
    expect(screen.getByRole("tabpanel")).toHaveAccessibleName(t("case.tab.overview"));
  });
});
