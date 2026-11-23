import { screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { describe, expect, it } from "vitest";

import { CaseExperiments, ExperimentDetail, validateExperimentDraft } from "@/features/experiments/experiments";
import { translate } from "@/i18n/core";
import { type ExperimentOut } from "@/lib/api/types";
import { makeCase, makeProject } from "@/test/fixtures";
import { navigation } from "@/test/navigation";
import { renderUi } from "@/test/render";
import { api, envelope, http, HttpResponse, page, server } from "@/test/server";

const t = (key: Parameters<typeof translate>[1], params?: Record<string, string | number>) => translate("en", key, params);

function makeExperiment(overrides: Partial<ExperimentOut> = {}): ExperimentOut {
  return {
    id: "exp_1",
    case_id: "case_1",
    created_at: "2026-12-01T10:00:00Z",
    status: "COMPLETED",
    result: {
      experiment_id: "exp_1",
      case_id: "case_1",
      kind: "flaky_repeat",
      strict_verdict: "FLAKY",
      match_count: 3,
      sample_count: 5,
      confidence_interval: [0.2307, 0.8824],
      profile_fingerprint: "sha256:" + "a".repeat(64),
      parameters: { confidence_level: 0.95, interval_method: "wilson", outcome_counts: { MATCHED_FAILURE: 3, PASS: 2, INFRA_ERROR: 1 } },
      blocked_reasons: ["1 attempt(s) ended with infrastructure errors and were excluded from samples"],
      attempts: [
        { attempt: 2, outcome: "PASS", duration_ms: 1200, seed: 7 },
        { attempt: 1, outcome: "MATCHED_FAILURE", duration_ms: 950, seed: 3, evidence_refs: ["art_shot_1"] },
      ],
      run_ids: ["run_9"],
    },
    ...overrides,
  };
}

describe("experiments (FP-15, FT-11)", () => {
  it("FP-15: validates drafts with the API rules before sending", () => {
    const base = { kind: "flaky_repeat" as const, attempts: "5", seeds: "", browsers: [], faultProfile: "" };
    expect(validateExperimentDraft(base, t).body).toEqual({ kind: "flaky_repeat", attempts: 5 });
    expect(validateExperimentDraft({ ...base, attempts: "0" }, t).errors.attempts).toBe(t("experiments.err.attempts", { max: 100 }));
    expect(validateExperimentDraft({ ...base, attempts: "101" }, t).errors.attempts).toBeDefined();
    expect(validateExperimentDraft({ ...base, seeds: "1, 1" }, t).errors.seeds).toBe(t("experiments.err.seedsUnique"));
    expect(validateExperimentDraft({ ...base, seeds: "-1" }, t).errors.seeds).toBe(t("experiments.err.seedsInvalid"));
    expect(validateExperimentDraft({ ...base, attempts: "2", seeds: "1 2 3" }, t).errors.seeds).toBe(t("experiments.err.seedsTooMany"));
    expect(validateExperimentDraft({ ...base, kind: "cross_browser", browsers: ["chromium"] }, t).errors.browsers).toBe(
      t("experiments.err.browsersCross"),
    );
    expect(validateExperimentDraft({ ...base, browsers: ["chromium", "webkit"] }, t).errors.browsers).toBe(t("experiments.err.browsersSingle"));
    expect(validateExperimentDraft({ ...base, kind: "fault_injection", faultProfile: "{" }, t).errors.faultProfile).toBe(t("experiments.err.faultJson"));
    expect(validateExperimentDraft({ ...base, kind: "fault_injection", faultProfile: "{}" }, t).errors.faultProfile).toBe(
      t("experiments.err.faultRequired"),
    );
    const big = JSON.stringify({ blob: "x".repeat(17 * 1024) });
    expect(validateExperimentDraft({ ...base, kind: "fault_injection", faultProfile: big }, t).errors.faultProfile).toBe(
      t("experiments.err.faultTooLarge", { max: 16 }),
    );
    expect(
      validateExperimentDraft({ ...base, kind: "fault_injection", seeds: "4,9", faultProfile: '{"faults":[{"kind":"latency"}]}' }, t).body,
    ).toEqual({ kind: "fault_injection", attempts: 5, seeds: [4, 9], fault_profile: { faults: [{ kind: "latency" }] } });
  });

  it("FP-15: starts a cross-browser experiment with an idempotency key and opens it", async () => {
    let body: Record<string, unknown> | null = null;
    let key: string | null = null;
    server.use(
      http.get(api("cases/case_1/experiments"), () => page([])),
      http.post(api("cases/case_1/experiments"), async ({ request }) => {
        key = request.headers.get("idempotency-key");
        body = (await request.json()) as Record<string, unknown>;
        return HttpResponse.json(makeExperiment({ id: "exp_new", status: "QUEUED", result: null }), { status: 202 });
      }),
    );
    const user = userEvent.setup();
    renderUi(<CaseExperiments caseId="case_1" canRun />);
    expect(await screen.findByText(t("experiments.empty"))).toBeInTheDocument();
    await user.selectOptions(screen.getByRole("combobox", { name: t("experiments.kind") }), "cross_browser");
    expect(screen.getByRole("checkbox", { name: "Chromium" })).toBeChecked();
    expect(screen.getByRole("checkbox", { name: "Firefox" })).toBeChecked();
    await user.click(screen.getByRole("checkbox", { name: "WebKit" }));
    await user.clear(screen.getByLabelText(/Attempts/));
    await user.type(screen.getByLabelText(/Attempts/), "6");
    await user.click(screen.getByRole("button", { name: t("experiments.start") }));
    await waitFor(() => expect(navigation.router.push).toHaveBeenCalledWith("/experiments/exp_new"));
    expect(body).toMatchObject({ kind: "cross_browser", attempts: 6, browsers: ["chromium", "firefox", "webkit"] });
    expect(body!.idempotency_key).toBe(key);
  });

  it("FP-15: shows API rejections such as the active-experiment limit", async () => {
    server.use(
      http.get(api("cases/case_1/experiments"), () => page([])),
      http.post(api("cases/case_1/experiments"), () => envelope(409, "CONFLICT", "at most 5 active experiments per case")),
    );
    const user = userEvent.setup();
    renderUi(<CaseExperiments caseId="case_1" canRun />);
    await user.click(await screen.findByRole("button", { name: t("experiments.start") }));
    expect(await screen.findByText("at most 5 active experiments per case")).toBeInTheDocument();
  });

  it("FT-11: lists experiments with counts and uncertainty instead of a strict success", async () => {
    server.use(http.get(api("cases/case_1/experiments"), () => page([makeExperiment()])));
    renderUi(<CaseExperiments caseId="case_1" canRun={false} />);
    const table = await screen.findByRole("table", { name: t("experiments.title") });
    expect(within(table).getByText("Flaky")).toBeInTheDocument();
    expect(within(table).getByText("3 of 5 valid samples")).toBeInTheDocument();
    expect(within(table).getByText("23.1% – 88.2% (95%)")).toBeInTheDocument();
    expect(within(table).getByRole("link", { name: "Open experiment exp_1" })).toHaveAttribute("href", "/experiments/exp_1");
    expect(screen.queryByRole("button", { name: t("experiments.start") })).toBeNull();
  });

  it("FT-11: the detail page shows per-attempt outcomes, excluded samples and a statistical (not strict) verdict", async () => {
    server.use(
      http.get(api("experiments/exp_1"), () => HttpResponse.json(makeExperiment())),
      http.get(api("cases/case_1"), () => HttpResponse.json(makeCase())),
      http.get(api("projects/prj_demo"), () => HttpResponse.json(makeProject())),
    );
    renderUi(<ExperimentDetail experimentId="exp_1" />);
    const attempts = await screen.findByRole("table", { name: t("experiments.attemptsTitle") });
    const rows = within(attempts).getAllByRole("row");
    expect(within(rows[1]!).getByText("Matched failure")).toBeInTheDocument();
    expect(within(rows[2]!).getByText("Pass")).toBeInTheDocument();
    expect(within(attempts).getByText("art_shot_1")).toBeInTheDocument();
    expect(screen.getByText(t("experiments.flakyNote"))).toBeInTheDocument();
    expect(screen.getByText("1 attempt(s) ended with infrastructure errors and were excluded from samples")).toBeInTheDocument();
    expect(screen.getByText("Infrastructure error: 1")).toBeInTheDocument();
    expect(screen.getByRole("link", { name: "run_9" })).toHaveAttribute("href", "/runs/run_9");
    expect(screen.queryByRole("button", { name: t("experiments.cancel") })).toBeNull();
  });

  it("FP-15: cancels a running experiment after a keyboard confirmation and announces the new status", async () => {
    let status: ExperimentOut["status"] = "EXECUTING";
    server.use(
      http.get(api("experiments/exp_1"), () =>
        HttpResponse.json(makeExperiment({ status, result: { ...makeExperiment().result!, strict_verdict: "PENDING", attempts: [] } })),
      ),
      http.get(api("cases/case_1"), () => HttpResponse.json(makeCase())),
      http.get(api("projects/prj_demo"), () => HttpResponse.json(makeProject())),
      http.post(api("experiments/exp_1/cancel"), () => {
        status = "CANCELLING";
        return HttpResponse.json(makeExperiment({ status: "CANCELLING", result: null }));
      }),
    );
    const user = userEvent.setup();
    renderUi(<ExperimentDetail experimentId="exp_1" />);
    expect(await screen.findByText(t("experiments.pending"))).toBeInTheDocument();
    screen.getByRole("button", { name: t("experiments.cancel") }).focus();
    await user.keyboard("{Enter}");
    const dialog = screen.getByRole("alertdialog");
    expect(within(dialog).getByRole("button", { name: t("common.back") })).toHaveFocus();
    await user.keyboard("{Escape}");
    expect(screen.queryByRole("alertdialog")).toBeNull();
    expect(screen.getByRole("button", { name: t("experiments.cancel") })).toHaveFocus();
    await user.keyboard("{Enter}");
    await user.click(screen.getByRole("button", { name: t("experiments.cancelConfirmButton") }));
    expect(await screen.findByText(t("experiments.cancelRequested"))).toBeInTheDocument();
    await waitFor(() => expect(screen.getByText("Experiment status: Cancelling.")).toBeInTheDocument());
  });
});
