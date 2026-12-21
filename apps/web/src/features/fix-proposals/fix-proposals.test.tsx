// SPDX-License-Identifier: Apache-2.0
import { screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { describe, expect, it } from "vitest";

import {
  CaseFixProposals,
  FixProposalDetail,
  classifyDiffLine,
  validatePullRequest,
} from "@/features/fix-proposals/fix-proposals";
import { translate } from "@/i18n/core";
import { type FixProposalOut } from "@/lib/api/types";
import { makeApproval, makeCase, makeProject, makeRun } from "@/test/fixtures";
import { navigation } from "@/test/navigation";
import { renderUi } from "@/test/render";
import { api, envelope, http, HttpResponse, page, server } from "@/test/server";

const t = (key: Parameters<typeof translate>[1], params?: Record<string, string | number>) => translate("en", key, params);

function makeProposal(overrides: Partial<FixProposalOut> = {}): FixProposalOut {
  return {
    id: "fix_1",
    case_id: "case_1",
    run_id: "run_1",
    status: "PROPOSED",
    diff_artifact_id: "art_diff",
    files_artifact_id: "art_files",
    rationale: "The discount is applied twice when the coupon is re-entered.",
    evidence_refs: ["oracle:o1", "art_shot_1"],
    requires_approval_for_pr: true,
    max_context_files: 5,
    created_at: "2026-12-01T10:00:00Z",
    finished_at: "2026-12-01T10:02:00Z",
    ...overrides,
  };
}

function detailHandlers(proposal: () => FixProposalOut) {
  return [
    http.get(api("fix-proposals/fix_1"), () => HttpResponse.json(proposal())),
    http.get(api("cases/case_1"), () => HttpResponse.json(makeCase())),
    http.get(api("projects/prj_demo"), () => HttpResponse.json(makeProject())),
  ];
}

const DIFF = ["--- a/src/cart.ts", "+++ b/src/cart.ts", "@@ -1,3 +1,3 @@", " const total = sum(items);", "-applyDiscount(total);", "+applyDiscountOnce(total);", ""].join("\n");

describe("fix proposals (FP-17, FT-12)", () => {
  it("FP-17: classifies unified diff lines and validates pull request targets", () => {
    expect(DIFF.split("\n").slice(0, 6).map(classifyDiffLine)).toEqual(["file", "file", "hunk", "context", "del", "add"]);
    expect(validatePullRequest({ repo: "acme/shop", base: "main", headBranch: "bugclone/fix-1", title: "" }, t)).toEqual({});
    expect(validatePullRequest({ repo: "acme", base: "main", headBranch: "main", title: "" }, t)).toEqual({
      repo: t("fix.err.repo"),
      headBranch: t("fix.err.sameBranch"),
    });
    expect(validatePullRequest({ repo: "a/b", base: "-x", headBranch: "a..b", title: "x".repeat(251) }, t)).toEqual({
      base: t("fix.err.branch"),
      headBranch: t("fix.err.branch"),
      title: t("fix.err.title"),
    });
  });

  it("FP-17: requests a proposal from a completed run only and lists PENDING/FAILED states", async () => {
    let body: Record<string, unknown> | null = null;
    server.use(
      http.get(api("cases/case_1/runs"), () => page([makeRun({ id: "run_q", status: "QUEUED" }), makeRun({ id: "run_done", status: "COMPLETED", verdict: "VERIFIED_REPRODUCTION" })])),
      http.get(api("cases/case_1/fix-proposals"), () =>
        page([makeProposal({ id: "fix_p", status: "PENDING", finished_at: null, rationale: "" }), makeProposal({ id: "fix_f", status: "FAILED" })]),
      ),
      http.post(api("cases/case_1/fix-proposals"), async ({ request }) => {
        body = (await request.json()) as Record<string, unknown>;
        return HttpResponse.json(makeProposal({ id: "fix_new", status: "PENDING" }), { status: 202 });
      }),
    );
    const user = userEvent.setup();
    renderUi(<CaseFixProposals caseId="case_1" canRequest />);
    const table = await screen.findByRole("table", { name: t("fix.title") });
    expect(within(table).getByText("Generating")).toBeInTheDocument();
    expect(within(table).getByText("Failed")).toBeInTheDocument();
    const runSelect = await screen.findByRole("combobox", { name: t("fix.run") });
    expect(within(runSelect).getAllByRole("option")).toHaveLength(1);
    await user.click(screen.getByRole("button", { name: t("fix.request") }));
    await waitFor(() => expect(navigation.router.push).toHaveBeenCalledWith("/fix-proposals/fix_new"));
    expect(body).toMatchObject({ run_id: "run_done", max_context_files: 5 });
  });

  it("FP-17: explains that a completed run is needed first", async () => {
    server.use(
      http.get(api("cases/case_1/runs"), () => page([makeRun({ status: "FAILED" })])),
      http.get(api("cases/case_1/fix-proposals"), () => page([])),
    );
    renderUi(<CaseFixProposals caseId="case_1" canRequest />);
    expect(await screen.findByText(t("fix.needsCompletedRun"))).toBeInTheDocument();
  });

  it("FP-17: shows the diff through a short-lived link without claiming the fix is verified", async () => {
    server.use(
      ...detailHandlers(() => makeProposal()),
      http.post(api("artifacts/art_diff/download-link"), () =>
        HttpResponse.json({ url: "/api/v1/artifacts/art_diff/download?token=t1", expires_at: "2099-01-01T00:00:00Z" }),
      ),
      http.get(api("artifacts/art_diff/download"), () => new HttpResponse(DIFF, { headers: { "content-type": "text/x-diff" } })),
    );
    const user = userEvent.setup();
    renderUi(<FixProposalDetail proposalId="fix_1" />);
    expect(await screen.findByText("The discount is applied twice when the coupon is re-entered.")).toBeInTheDocument();
    expect(screen.getAllByText(t("fix.notVerifiedNote")).length).toBeGreaterThan(0);
    await user.click(screen.getByRole("button", { name: t("fix.showDiff") }));
    const diff = await screen.findByLabelText(t("fix.diff"), { selector: "pre" });
    expect(within(diff).getByText("+applyDiscountOnce(total);")).toBeInTheDocument();
    expect(screen.getByText("1 line(s) added, 1 removed.")).toBeInTheDocument();
  });

  it("FP-17: a pull request needs an explicit human approval of the exact scope", async () => {
    let prBody: Record<string, unknown> | null = null;
    const approval = makeApproval({
      id: "apr_pr",
      approval_type: "CREATE_PULL_REQUEST",
      scope: {
        approval_type: "CREATE_PULL_REQUEST",
        project_id: "prj_demo",
        case_id: "case_1",
        action: "create_pull_request",
        spec_hash: "d".repeat(64),
        materials: ["art_files"],
        destinations: ["github:acme/shop"],
        expected_effect: "Open a draft pull request",
      },
    });
    server.use(
      ...detailHandlers(() => makeProposal()),
      http.post(api("fix-proposals/fix_1/pull-request"), async ({ request }) => {
        prBody = (await request.json()) as Record<string, unknown>;
        return HttpResponse.json(approval, { status: 202 });
      }),
      http.get(api("approvals/apr_pr"), () => HttpResponse.json(approval)),
    );
    const user = userEvent.setup();
    renderUi(<FixProposalDetail proposalId="fix_1" />, { me: { id: "usr_owner", kind: "user", display_name: "Owner" } as never });
    await user.type(await screen.findByLabelText(/Repository/), "acme/shop");
    await user.click(screen.getByRole("button", { name: t("fix.requestPr") }));
    expect(await screen.findByText(t("fix.prApprovalRequested"))).toBeInTheDocument();
    expect(prBody).toMatchObject({ repo: "acme/shop", base: "main", head_branch: "bugclone/fix-fix_1" });
    expect(await screen.findByText("create_pull_request")).toBeInTheDocument();
    expect(screen.getByText("github:acme/shop")).toBeInTheDocument();
    expect(screen.getByRole("button", { name: t("approval.approve") })).toBeDisabled();
  });

  it("FP-17: rejects a proposal after confirmation and reports FAILED proposals plainly", async () => {
    let status: FixProposalOut["status"] = "NEEDS_INPUT";
    server.use(
      ...detailHandlers(() => makeProposal({ status })),
      http.post(api("fix-proposals/fix_1/reject"), () => {
        status = "REJECTED";
        return HttpResponse.json(makeProposal({ status: "REJECTED" }));
      }),
    );
    const user = userEvent.setup();
    renderUi(<FixProposalDetail proposalId="fix_1" />);
    expect(await screen.findByText(t("fix.needsInputNote"))).toBeInTheDocument();
    await user.click(screen.getByRole("button", { name: t("fix.reject") }));
    await user.click(screen.getByRole("button", { name: t("fix.rejectConfirmButton") }));
    expect(await screen.findByText(t("fix.rejected"))).toBeInTheDocument();
    expect(screen.queryByRole("button", { name: t("fix.reject") })).toBeNull();
  });

  it("FP-17: a FAILED proposal shows its reason and no pull request form", async () => {
    server.use(...detailHandlers(() => makeProposal({ status: "FAILED", rationale: "model provider unavailable", diff_artifact_id: null })));
    renderUi(<FixProposalDetail proposalId="fix_1" />);
    expect(await screen.findByText(t("fix.failedTitle"))).toBeInTheDocument();
    expect(screen.getByText("model provider unavailable")).toBeInTheDocument();
    expect(screen.queryByRole("button", { name: t("fix.requestPr") })).toBeNull();
    expect(screen.getByText(t("fix.noDiff"))).toBeInTheDocument();
  });

  it("FP-17: shows a 403 for missing restricted-read scope when loading the diff", async () => {
    server.use(
      ...detailHandlers(() => makeProposal()),
      http.post(api("artifacts/art_diff/download-link"), () =>
        envelope(403, "FORBIDDEN", "restricted artifacts need the artifact:read_restricted scope", { remediation: "ask a project owner for the scope" }),
      ),
    );
    const user = userEvent.setup();
    renderUi(<FixProposalDetail proposalId="fix_1" />);
    await user.click(await screen.findByRole("button", { name: t("fix.showDiff") }));
    expect(await screen.findByText("restricted artifacts need the artifact:read_restricted scope")).toBeInTheDocument();
    expect(screen.getByText("ask a project owner for the scope")).toBeInTheDocument();
  });
});
