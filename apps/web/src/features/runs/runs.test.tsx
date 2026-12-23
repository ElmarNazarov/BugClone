// SPDX-License-Identifier: Apache-2.0
import { act, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, describe, expect, it, vi } from "vitest";

import { extractRelations, extractRowDiff, minimalCandidate } from "@/features/runs/run-dataset";
import { RunDetail } from "@/features/runs/run-detail";
import { translate } from "@/i18n/core";
import { type DatasetOut, type RunOut } from "@/lib/api/types";
import { FakeEventSource, fakeEventSourceFactory } from "@/test/fake-event-source";
import { makeEvent, makeProject, makeCase, makeReport, makeRun } from "@/test/fixtures";
import { renderUi } from "@/test/render";
import { api, envelope, http, HttpResponse, page, server } from "@/test/server";

const t = (key: Parameters<typeof translate>[1], params?: Record<string, string | number>) => translate("en", key, params);

afterEach(() => FakeEventSource.reset());

function mockRun(run: () => RunOut, extra: { report?: unknown; reportStatus?: number } = {}) {
  server.use(
    http.get(api("runs/run_1"), () => HttpResponse.json(run())),
    http.get(api("cases/case_1"), () => HttpResponse.json(makeCase())),
    http.get(api("projects/prj_demo"), () => HttpResponse.json(makeProject())),
    http.get(api("runs/run_1/report"), () =>
      extra.reportStatus === 404 ? envelope(404, "NOT_FOUND", "no report") : HttpResponse.json(extra.report ?? makeReport()),
    ),
  );
}

/** The run page's dedicated polite live region (other status regions, e.g. spinners, may coexist). */
function announcer(): HTMLElement {
  const region = screen.getAllByRole("status").find((el) => el.textContent?.startsWith("Run status:"));
  if (!region) throw new Error("run status live region not found");
  return region;
}

function renderRun() {
  return renderUi(<RunDetail runId="run_1" eventSourceFactory={fakeEventSourceFactory} />);
}

describe("run timeline (FR-39, T-22, NFR-27)", () => {
  it("FR-39: streams live events, shows stage progress and announces status changes", async () => {
    let current = makeRun();
    mockRun(() => current);
    renderRun();
    expect(await screen.findByRole("heading", { level: 1, name: /Run/ })).toBeInTheDocument();
    expect(announcer()).toHaveTextContent("Run status: Searching");
    expect(screen.getByRole("progressbar", { name: /4 of 10/ })).toHaveAttribute("aria-valuenow", "4");

    const source = await waitFor(() => FakeEventSource.latest());
    expect(new URL(source.url).pathname).toBe("/api/proxy/runs/run_1/events");
    act(() => source.open());
    expect(await screen.findByText(t("run.stream.live"))).toBeInTheDocument();
    act(() => source.emit(makeEvent(1, { payload: { message: "candidate 4 accepted" } }), "stage_progress"));
    expect(await screen.findByText("candidate 4 accepted")).toBeInTheDocument();

    current = makeRun({ status: "VERIFYING", version: 2, progress: { stage: "verify", done: 1, total: 3 } });
    act(() => source.emit(makeEvent(2, { event_type: "status_changed", state: "VERIFYING", stage: "verify", payload: {} }), "status_changed"));
    await waitFor(() => expect(announcer()).toHaveTextContent("Run status: Verifying"));
    const events = screen.getByRole("list", { name: t("run.events") });
    expect(within(events).getAllByRole("listitem")).toHaveLength(2);
  });

  it("T-22: cancelling needs an explicit confirmation and sends an idempotent request", async () => {
    let cancelKey: string | null = null;
    let current = makeRun();
    mockRun(() => current);
    server.use(
      http.post(api("runs/run_1/cancel"), ({ request }) => {
        cancelKey = request.headers.get("idempotency-key");
        current = makeRun({ status: "CANCELLING", version: 2 });
        return HttpResponse.json(current, { status: 202 });
      }),
    );
    const user = userEvent.setup();
    renderRun();
    await user.click(await screen.findByRole("button", { name: t("run.cancel") }));
    const dialog = screen.getByRole("alertdialog", { name: t("run.cancelConfirm") });
    expect(within(dialog).getByRole("button", { name: t("common.back") })).toHaveFocus();
    await user.keyboard("{Enter}");
    expect(screen.queryByRole("alertdialog")).not.toBeInTheDocument();
    expect(screen.getByRole("button", { name: t("run.cancel") })).toHaveFocus();
    expect(cancelKey).toBeNull();

    await user.click(screen.getByRole("button", { name: t("run.cancel") }));
    await user.click(screen.getByRole("button", { name: t("run.cancelConfirmButton") }));
    expect(await screen.findByText(t("run.cancelRequested"))).toBeInTheDocument();
    expect(cancelKey).toBeTruthy();
    await waitFor(() => expect(announcer()).toHaveTextContent("Run status: Cancelling"));
  });

  it("[FR-39] [NFR-27] the cancel confirmation takes focus on its safe choice and returns it to the trigger", async () => {
    // Regression for d21cef546990: opening the confirmation left focus on the removed trigger
    // (document body) and closing it did not return focus to the "Cancel run" button.
    mockRun(() => makeRun());
    const user = userEvent.setup();
    renderRun();
    const trigger = await screen.findByRole("button", { name: t("run.cancel") });
    trigger.focus();
    await user.keyboard("{Enter}");
    const dialog = screen.getByRole("alertdialog", { name: t("run.cancelConfirm") });
    await waitFor(() => expect(within(dialog).getByRole("button", { name: t("common.back") })).toHaveFocus());
    expect(document.body).not.toHaveFocus();
    await user.keyboard("{Enter}");
    expect(screen.queryByRole("alertdialog")).not.toBeInTheDocument();
    await waitFor(() => expect(screen.getByRole("button", { name: t("run.cancel") })).toHaveFocus());
  });

  it("FR-39: failed runs can be retried with a reason", async () => {
    let retryBody: unknown = null;
    mockRun(() => makeRun({ status: "FAILED", finished_at: "2026-12-01T10:05:00Z" }), { reportStatus: 404 });
    server.use(
      http.post(api("runs/run_1/retry"), async ({ request }) => {
        retryBody = await request.json();
        return HttpResponse.json(makeRun({ id: "run_2", attempt_no: 2 }), { status: 201 });
      }),
    );
    const user = userEvent.setup();
    renderRun();
    const retry = await screen.findByRole("button", { name: t("run.retry") });
    expect(retry).toBeDisabled();
    await user.type(screen.getByLabelText(new RegExp(t("run.retryReason"))), "flaky network");
    await user.click(retry);
    expect(await screen.findByText(t("run.retryRequested"))).toBeInTheDocument();
    expect(screen.getByRole("link", { name: t("common.open") })).toHaveAttribute("href", "/runs/run_2");
    expect(retryBody).toMatchObject({ reason: "flaky network" });
  });

  it("[FR-39] [NFR-27] a run waiting for input is resumed with an audited reason", async () => {
    let current = makeRun({ status: "WAITING_INPUT", waiting_reason: "expected value missing" });
    const bodies: unknown[] = [];
    mockRun(() => current);
    server.use(
      http.post(api("runs/run_1/resume"), async ({ request }) => {
        bodies.push(await request.json());
        current = makeRun({ status: "WAITING_INPUT", version: 2, waiting_reason: "expected value missing" });
        return HttpResponse.json(current, { status: 202 });
      }),
    );
    const user = userEvent.setup();
    renderRun();
    expect(await screen.findByText("Waiting: expected value missing")).toBeInTheDocument();
    const field = screen.getByLabelText(new RegExp(t("run.resumeReason")));
    await user.type(field, "x".repeat(501));
    expect(screen.getByText(t("run.resumeReasonTooLong", { max: 500 }))).toBeInTheDocument();
    expect(screen.getByRole("button", { name: t("run.resume") })).toBeDisabled();
    await user.clear(field);
    await user.type(field, "attached the order export");
    // keyboard only: Enter in the single-line flow is not used (multiline), the button is reached by Tab
    await user.tab();
    expect(screen.getByRole("button", { name: t("run.resume") })).toHaveFocus();
    await user.keyboard("{Enter}");
    expect(await screen.findByText(t("run.resumeRequested"))).toBeInTheDocument();
    expect(bodies).toEqual([{ reason: "attached the order export" }]);
  });

  it("[FR-39] the resume confirmation stays when the API already reports the run back at work", async () => {
    let current = makeRun({ status: "WAITING_INPUT", waiting_reason: "expected value missing" });
    mockRun(() => current);
    server.use(
      http.post(api("runs/run_1/resume"), () => {
        current = makeRun({ status: "SEARCHING", version: 2 });
        return HttpResponse.json(current, { status: 202 });
      }),
    );
    const user = userEvent.setup();
    renderRun();
    await user.click(await screen.findByRole("button", { name: t("run.resume") }));
    expect(await screen.findByText(t("run.resumeRequested"))).toBeInTheDocument();
    expect(screen.queryByRole("button", { name: t("run.resume") })).toBeNull();
  });

  it("[FR-39] the resume action is offered only for WAITING_INPUT runs and surfaces a 409", async () => {
    mockRun(() => makeRun({ status: "WAITING_INPUT" }));
    server.use(http.post(api("runs/run_1/resume"), () => envelope(409, "CONFLICT", "only runs waiting for input can be resumed (status QUEUED)")));
    const user = userEvent.setup();
    renderRun();
    await user.click(await screen.findByRole("button", { name: t("run.resume") }));
    expect(await screen.findByText("only runs waiting for input can be resumed (status QUEUED)")).toBeInTheDocument();
    expect(screen.queryByText(t("run.resumeRequested"))).not.toBeInTheDocument();
  });

  it("[FR-39] a searching run has no resume action", async () => {
    mockRun(() => makeRun({ status: "SEARCHING" }));
    renderRun();
    expect(await screen.findByRole("button", { name: t("run.cancel") })).toBeInTheDocument();
    expect(screen.queryByRole("button", { name: t("run.resume") })).not.toBeInTheDocument();
  });
});

describe("verification gate (T-13, T-14, TH-17)", () => {
  it("T-13: VERIFIED only with 3/3 matched fresh runs and a passing negative control", async () => {
    mockRun(() => makeRun({ status: "COMPLETED", verdict: "VERIFIED_REPRODUCTION" }));
    const user = userEvent.setup();
    renderRun();
    await user.click(await screen.findByRole("tab", { name: t("run.tab.verification") }));
    expect(await screen.findByText("3/3 independent fresh runs matched")).toBeInTheDocument();
    expect(screen.getByText(/Negative control: passed/)).toBeInTheDocument();
    const badges = screen.getAllByText("Verified reproduction");
    expect(badges.some((badge) => badge.className.includes("bg-ok-bg"))).toBe(true);
  });

  it("T-14: a flaky or finished-but-unverified run is never shown as a success", async () => {
    const report = makeReport({
      verdict: "FLAKY",
      export_gate: "BLOCKED",
      verification: {
        verdict: "FLAKY",
        matched_replays: 2,
        total_replays: 3,
        negative_control: "PASS",
        match_rate: 0.67,
        outcomes: ["MATCHED_FAILURE", "PASS", "MATCHED_FAILURE"],
        reasons: ["1 of 3 replays did not reproduce the signature"],
      },
    });
    mockRun(() => makeRun({ status: "COMPLETED", verdict: "FLAKY" }), { report });
    const user = userEvent.setup();
    renderRun();
    expect(await screen.findByText(t("run.notVerified"))).toBeInTheDocument();
    for (const badge of screen.getAllByText("Finished")) expect(badge.className).not.toContain("bg-ok-bg");
    await user.click(screen.getByRole("tab", { name: t("run.tab.verification") }));
    expect(await screen.findByText("2/3 independent fresh runs matched")).toBeInTheDocument();
    expect(screen.getByText("1 of 3 replays did not reproduce the signature")).toBeInTheDocument();
    for (const badge of screen.getAllByText("Flaky")) expect(badge.className).not.toContain("bg-ok-bg");
  });
});

describe("fix verification run (FR-26, T-18, FT-12)", () => {
  const fixReport = (fix: "VERIFIED_ON_PATCH" | "REGRESSION_FOUND") =>
    makeReport({
      kind: "verify_fix",
      verdict: "NOT_EVALUATED",
      fix_verdict: fix,
      export_gate: "NOT_RUN",
      summary: `Fix verdict ${fix}: synthetic reason`,
      verification: {
        verdict: "NOT_EVALUATED",
        matched_replays: fix === "VERIFIED_ON_PATCH" ? 0 : 3,
        total_replays: 3,
        negative_control: "PASS",
        match_rate: null,
        outcomes: fix === "VERIFIED_ON_PATCH" ? ["PASS", "PASS", "PASS"] : ["MATCHED_FAILURE", "MATCHED_FAILURE", "MATCHED_FAILURE"],
        reasons: ["synthetic reason"],
      },
    });

  it("[FR-26] [T-18] a fix run shows the fix verdict as its outcome, never 'not verified' or 'not evaluated'", async () => {
    mockRun(() => makeRun({ kind: "verify_fix", status: "COMPLETED", verdict: "NOT_EVALUATED", fix_verdict: "VERIFIED_ON_PATCH" }), {
      report: fixReport("VERIFIED_ON_PATCH"),
    });
    const user = userEvent.setup();
    renderRun();
    const header = await screen.findByRole("group", { name: t("run.outcome") });
    expect(within(header).getByText(t("run.fixVerdict") + ":")).toBeInTheDocument();
    expect(within(header).getByText("Verified on patch").className).toContain("bg-ok-bg");
    expect(within(header).queryByText("Not evaluated")).not.toBeInTheDocument();
    expect(screen.queryByText(t("run.notVerified"))).not.toBeInTheDocument();
    expect(screen.getByText(t("fixExplain.VERIFIED_ON_PATCH"))).toBeInTheDocument();

    await user.click(screen.getByRole("tab", { name: t("run.tab.verification") }));
    expect(await screen.findByText(t("verify.fixReplays", { matched: 0, total: 3 }))).toBeInTheDocument();
    expect(screen.queryByText(t("verify.required"))).not.toBeInTheDocument();
    expect(screen.queryByText(t("verdictExplain.NOT_EVALUATED"))).not.toBeInTheDocument();

    await user.click(screen.getByRole("tab", { name: t("run.tab.report") }));
    const summary = await screen.findByRole("region", { name: t("report.summary") });
    expect(within(summary).queryByText("Not evaluated")).not.toBeInTheDocument();
    expect(within(summary).getByText("Verified on patch")).toBeInTheDocument();
  });

  it("[FR-26] [FT-12] a regression on the patch is a danger outcome, not a success", async () => {
    mockRun(() => makeRun({ kind: "verify_fix", status: "COMPLETED", verdict: "NOT_EVALUATED", fix_verdict: "REGRESSION_FOUND" }), {
      report: fixReport("REGRESSION_FOUND"),
    });
    renderRun();
    const header = await screen.findByRole("group", { name: t("run.outcome") });
    expect(within(header).getByText("Regression found").className).toContain("bg-danger-bg");
    expect(screen.getByText(t("fixExplain.REGRESSION_FOUND"))).toBeInTheDocument();
  });

  it("[FR-26] a running fix run says the fix verdict is pending", async () => {
    mockRun(() => makeRun({ kind: "verify_fix", status: "SEARCHING", verdict: null, fix_verdict: "NOT_TESTED" }));
    renderRun();
    const header = await screen.findByRole("group", { name: t("run.outcome") });
    expect(within(header).getByText(t("run.fixVerdictPending"))).toBeInTheDocument();
  });
});

describe("dataset report (FR-34, FR-35)", () => {
  const dataset: DatasetOut = {
    run_id: "run_1",
    graph: {
      tables: [
        { name: "orders", rows_before: 1200, rows_after: 1 },
        { name: "shipments", rows_before: 5000, rows_after: 2 },
      ],
      relations: [{ from: "shipments", to: "orders" }],
    },
    report: {
      status: "best_found",
      baseline_rows: 6200,
      final_rows: 3,
      baseline_bytes: 900000,
      final_bytes: 512,
      reduction_ratio: 0.9995,
      iterations: 41,
      cache_hits: 7,
      coverage: { tested_removals: 3, total_removals: 5, one_minimal: false },
      data_mode: "synthetic_only",
      synthetic: true,
      seed: 1234,
      unsupported_constraints: ["CHECK (qty > 0) on shipments"],
      limitations: ["Trigger t_audit not modelled"],
    },
    candidates: [
      { id: "c1", candidate_hash: "h1", accepted: true, row_count: 5, bytes: 900, origin: "reduction", constraint_state: "ok" },
      { id: "c2", candidate_hash: "h2", accepted: true, row_count: 3, bytes: 512, origin: "reduction", constraint_state: "ok" },
      { id: "c3", candidate_hash: "h3", accepted: false, row_count: 1, bytes: 100, origin: "reduction", constraint_state: "violations" },
    ],
  };

  it("FR-35: extracts per-table row diffs, relations and the minimal accepted candidate", () => {
    expect(extractRowDiff(dataset.graph)).toEqual([
      { table: "orders", before: 1200, after: 1 },
      { table: "shipments", before: 5000, after: 2 },
    ]);
    expect(extractRowDiff({ tables: { orders: { baseline_rows: 3, final_rows: 1 }, users: 2 } })).toEqual([
      { table: "orders", before: 3, after: 1 },
      { table: "users", before: null, after: 2 },
    ]);
    expect(extractRelations(dataset.graph)).toEqual(["shipments → orders"]);
    expect(minimalCandidate(dataset.candidates ?? [])?.id).toBe("c2");
  });

  it("FR-35: shows the reduction honestly (best found, unsupported constraints) without raw values", async () => {
    mockRun(() => makeRun({ status: "COMPLETED", verdict: "CANDIDATE" }));
    server.use(http.get(api("runs/run_1/datasets"), () => HttpResponse.json(dataset)));
    const user = userEvent.setup();
    renderRun();
    await user.click(await screen.findByRole("tab", { name: t("run.tab.dataset") }));
    expect(await screen.findByText(t("dataset.rawHidden"))).toBeInTheDocument();
    expect(screen.getByText(t("dataset.status.best_found"))).toBeInTheDocument();
    expect(screen.getByText("3 of 5 single removals tested")).toBeInTheDocument();
    expect(screen.getByText(/CHECK \(qty > 0\) on shipments/)).toBeInTheDocument();
    const diff = screen.getByRole("table", { name: t("dataset.rowDiff") });
    expect(within(diff).getByText("shipments")).toBeInTheDocument();
    expect(within(diff).getByText("5,000")).toBeInTheDocument();
  });
});

describe("capsule export and download (FR-36, NFR-25, T-25)", () => {
  it("FR-36: an export that needs approval links straight to the approval review", async () => {
    mockRun(() => makeRun({ status: "COMPLETED", verdict: "VERIFIED_REPRODUCTION" }));
    server.use(
      http.post(api("runs/run_1/capsules"), () =>
        envelope(403, "APPROVAL_REQUIRED", "Export needs approval", { approval_id: "apr_export" }),
      ),
    );
    const user = userEvent.setup();
    renderRun();
    await user.click(await screen.findByRole("tab", { name: t("run.tab.capsule") }));
    await user.selectOptions(screen.getByLabelText(t("capsule.variant")), "SOURCE_INCLUDED");
    await user.click(screen.getByLabelText(t("capsule.includeSource")));
    await user.click(screen.getByRole("button", { name: t("capsule.export") }));
    expect(await screen.findByText(t("error.approvalRequired"))).toBeInTheDocument();
    expect(screen.getByRole("link", { name: t("error.reviewApproval") })).toHaveAttribute("href", "/approvals/apr_export");
  });

  it("NFR-25: downloads go through a short-lived link rewritten to the same-origin proxy", async () => {
    mockRun(() => makeRun({ status: "COMPLETED", verdict: "VERIFIED_REPRODUCTION", capsule_id: "cap_1" }));
    server.use(
      http.get(api("capsules/cap_1"), () =>
        HttpResponse.json({
          id: "cap_1",
          run_id: "run_1",
          case_id: "case_1",
          created_at: "2026-12-01T10:00:00Z",
          export_gate: "PASSED",
          variant: "SOURCE_REFERENCE",
          verification_state: "VERIFIED",
          artifact_id: "art_cap",
        }),
      ),
      http.post(api("artifacts/art_cap/download-link"), () =>
        HttpResponse.json({ url: "http://127.0.0.1:7460/api/v1/artifacts/art_cap/download?sig=abc&exp=1", expires_at: "2026-12-01T10:05:00Z" }),
      ),
    );
    const clicks: string[] = [];
    vi.spyOn(HTMLAnchorElement.prototype, "click").mockImplementation(function (this: HTMLAnchorElement) {
      clicks.push(`${this.getAttribute("href")}|${this.download}`);
    });
    const user = userEvent.setup();
    renderRun();
    await user.click(await screen.findByRole("tab", { name: t("run.tab.capsule") }));
    await user.click(await screen.findByRole("button", { name: t("capsule.download") }));
    expect(await screen.findByText(/Download started/)).toBeInTheDocument();
    expect(clicks).toEqual(["/api/proxy/artifacts/art_cap/download?sig=abc&exp=1|bugclone-cap_1.bcz"]);
  });

  it("T-25: revoked capsules and foreign download links are refused", async () => {
    mockRun(() => makeRun({ status: "COMPLETED", verdict: "VERIFIED_REPRODUCTION", capsule_id: "cap_1" }));
    const capsule = {
      id: "cap_1",
      run_id: "run_1",
      case_id: "case_1",
      created_at: "2026-12-01T10:00:00Z",
      export_gate: "PASSED",
      variant: "SOURCE_REFERENCE",
      verification_state: "VERIFIED",
      artifact_id: "art_cap",
    };
    let revoked = false;
    server.use(
      http.get(api("capsules/cap_1"), () => HttpResponse.json({ ...capsule, revoked })),
      http.post(api("artifacts/art_cap/download-link"), () =>
        HttpResponse.json({ url: "https://evil.example/steal", expires_at: "2026-12-01T10:05:00Z" }),
      ),
    );
    const click = vi.spyOn(HTMLAnchorElement.prototype, "click").mockImplementation(() => undefined);
    const user = userEvent.setup();
    const view = renderRun();
    await user.click(await screen.findByRole("tab", { name: t("run.tab.capsule") }));
    await user.click(await screen.findByRole("button", { name: t("capsule.download") }));
    expect(await screen.findByText(t("capsule.badLink"))).toBeInTheDocument();
    expect(click).not.toHaveBeenCalled();

    view.unmount();
    revoked = true;
    renderRun();
    await user.click(await screen.findByRole("tab", { name: t("run.tab.capsule") }));
    expect(await screen.findByText(t("capsule.revoked"))).toBeInTheDocument();
    expect(screen.queryByRole("button", { name: t("capsule.download") })).not.toBeInTheDocument();
  });
});

describe("run events polling fallback (FR-39)", () => {
  it("[FR-40] run events JSON fallback is paged", async () => {
    server.use(http.get(api("runs/run_1/events"), () => page([makeEvent(1)])));
    const { api: client } = await import("@/lib/api/endpoints");
    const events = await client.listRunEvents("run_1", 0);
    expect(events.items.map((e) => e.seq)).toEqual([1]);
  });
});
