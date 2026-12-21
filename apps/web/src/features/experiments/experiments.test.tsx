// SPDX-License-Identifier: Apache-2.0
import { screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { describe, expect, it } from "vitest";

import { CaseExperiments, ExperimentDetail, newExperimentDraft, validateExperimentDraft, type ExperimentDraft } from "@/features/experiments/experiments";
import { newFaultDraft, newScenario, validateFaultDraft, variantProblem, type FaultDraft, type ScenarioDraft } from "@/features/experiments/fault-profile";
import { translate } from "@/i18n/core";
import { type ExperimentCreate, type ExperimentOut } from "@/lib/api/types";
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
  it("[FP-15] validates drafts with the API rules before sending", () => {
    const base: ExperimentDraft = { ...newExperimentDraft(), kind: "flaky_repeat", attempts: "5" };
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
    // fields of other kinds are never sent
    expect(validateExperimentDraft({ ...base, baselineRef: "commit:abc1234", variants: "api=shop/api:1.2" }, t).body).toEqual({ kind: "flaky_repeat", attempts: 5 });
  });

  it("[FP-07] [FP-15] differential and version-variant experiments need pinned revisions and images", () => {
    const base: ExperimentDraft = { ...newExperimentDraft(), attempts: "3" };
    const differential = { ...base, kind: "differential" as const };
    expect(validateExperimentDraft(differential, t).errors.variantRef).toBe(t("experiments.err.variantRefRequired"));
    expect(validateExperimentDraft({ ...differential, variantRef: "main" }, t).errors.variantRef).toBe(t("experiments.err.ref"));
    expect(validateExperimentDraft({ ...differential, variantRef: "commit:abc1234", baselineRef: "commit:abc1234" }, t).errors.variantRef).toBe(
      t("experiments.err.refsEqual"),
    );
    expect(validateExperimentDraft({ ...differential, baselineRef: "snapshot:sha256:abc", variantRef: "commit:abc1234" }, t).errors.baselineRef).toBe(
      t("experiments.err.ref"),
    );
    expect(validateExperimentDraft({ ...differential, baselineRef: "source:src_1", variantRef: " commit:abc1234 " }, t).body).toEqual({
      kind: "differential",
      attempts: 3,
      baseline_ref: "source:src_1",
      variant_ref: "commit:abc1234",
    });

    const variant = { ...base, kind: "version_variant" as const };
    expect(validateExperimentDraft(variant, t).errors.variants).toBe(t("experiments.err.variantsRequired"));
    const err = (variants: string) => validateExperimentDraft({ ...variant, variants }, t).errors.variants;
    expect(err("shop/api:1.2")).toBe(t("experiments.err.variant.format", { value: "shop/api:1.2" }));
    expect(err("Api=shop/api:1.2")).toBe(t("experiments.err.variant.format", { value: "Api=shop/api:1.2" }));
    expect(err("api=-shop")).toBe(t("experiments.err.variant.image", { value: "api=-shop" }));
    expect(err("api=registry.example.test:5000/shop/api")).toBe(t("experiments.err.variant.unpinned", { value: "api=registry.example.test:5000/shop/api" }));
    expect(err("api=shop/api:latest")).toBe(t("experiments.err.variant.latest", { value: "api=shop/api:latest" }));
    expect(err("api=shop/api@sha256:abc")).toBe(t("experiments.err.variant.digest", { value: "api=shop/api@sha256:abc" }));
    expect(err("api=shop/api:1.2\napi=shop/api:1.2")).toBe(t("experiments.err.variantsUnique"));
    expect(err(Array.from({ length: 9 }, (_, i) => `api=shop/api:1.${i}`).join("\n"))).toBe(t("experiments.err.variantsTooMany", { max: 8 }));
    const digest = `api=shop/api@sha256:${"a".repeat(64)}`;
    expect(validateExperimentDraft({ ...variant, variants: `api=shop/api:1.3\n\n${digest}\n`, baselineRef: "commit:abc1234" }, t).body).toEqual({
      kind: "version_variant",
      attempts: 3,
      baseline_ref: "commit:abc1234",
      variants: ["api=shop/api:1.3", digest],
    });
  });

  it("[FP-14] [BD-12] fault profiles are validated against the scenario bounds and protocol semantics", () => {
    const tr = (m: { key: string } & Record<string, unknown>) => {
      const { key, ...params } = m;
      return t(key as Parameters<typeof t>[0], params as Record<string, number>);
    };
    const scenario = (kind: Parameters<typeof newScenario>[0], patch: Partial<ScenarioDraft> = {}): ScenarioDraft => ({ ...newScenario(kind), ...patch });
    const draft: FaultDraft = { ...newFaultDraft(), targetService: "payments-api", scenarios: [scenario("delay")] };
    expect(validateFaultDraft(draft, tr).profile).toEqual({
      target_service: "payments-api",
      protocol: "http",
      direction: "outbound",
      seed: 0,
      max_events: 1000,
      scenarios: [{ kind: "delay", delay_ms: 800, jitter_ms: 0 }],
    });
    const errorsOf = (next: Partial<FaultDraft>) => validateFaultDraft({ ...draft, ...next }, tr).errors;
    expect(errorsOf({ targetService: "Payments" }).profile.targetService).toBe(t("fault.err.service"));
    expect(errorsOf({ port: "70000" }).profile.port).toBe(t("fault.err.port"));
    expect(errorsOf({ seed: "-1" }).profile.seed).toBeDefined();
    expect(errorsOf({ maxEvents: "0" }).profile.maxEvents).toBe(t("fault.err.maxEvents", { max: 100000 }));
    expect(errorsOf({ scenarios: [] }).profile.scenarios).toBe(t("fault.err.scenarioCount", { max: 16 }));
    expect(errorsOf({ scenarios: Array.from({ length: 17 }, () => scenario("delay")) }).profile.scenarios).toBeDefined();

    const one = (s: ScenarioDraft, protocol: FaultDraft["protocol"] = "http") => errorsOf({ protocol, scenarios: [s] }).scenarios[s.uid] ?? {};
    expect(one(scenario("delay", { delayMs: "0" })).delayMs).toBe(t("fault.err.integer", { min: 1, max: 60000 }));
    expect(one(scenario("delay", { jitterMs: "60001" })).jitterMs).toBeDefined();
    expect(one(scenario("failure", { rate: "1.5" })).rate).toBe(t("fault.err.rate"));
    expect(one(scenario("failure", { rate: "abc" })).rate).toBe(t("fault.err.rate"));
    expect(one(scenario("retry", { failFirstN: "11" })).failFirstN).toBe(t("fault.err.integer", { min: 1, max: 10 }));
    expect(one(scenario("reorder", { window: "1" })).window).toBe(t("fault.err.integer", { min: 2, max: 16 }));
    expect(one(scenario("reorder", { holdMs: "10001" })).holdMs).toBeDefined();
    expect(one(scenario("duplicate", { methods: [] })).methods).toBe(t("fault.err.methodsRequired"));
    expect(one(scenario("delay", { pathPrefix: "orders" })).pathPrefix).toBe(t("fault.err.path"));
    expect(one(scenario("delay", { pathPrefix: "/api?x=1" })).pathPrefix).toBe(t("fault.err.path"));
    expect(one(scenario("delay", { pathPrefix: "/api/../admin" })).pathPrefix).toBe(t("fault.err.pathTraversal"));
    // TCP: only delay and failure (reset/timeout), no method or path filters
    expect(one(scenario("retry"), "tcp").kind).toBe(t("fault.err.tcpKind"));
    expect(one(scenario("duplicate"), "tcp").kind).toBe(t("fault.err.tcpKind"));
    expect(one(scenario("failure", { mode: "http_503" }), "tcp").mode).toBe(t("fault.err.tcpMode"));
    expect(one(scenario("delay", { methods: ["GET"] }), "tcp").methods).toBe(t("fault.err.tcpFilters"));
    expect(one(scenario("delay", { pathPrefix: "/api" }), "tcp").methods).toBe(t("fault.err.tcpFilters"));

    const full = validateFaultDraft(
      {
        targetService: "orders",
        port: "8080",
        protocol: "http",
        direction: "inbound",
        seed: "42",
        maxEvents: "500",
        scenarios: [
          scenario("failure", { mode: "timeout", rate: "0.25", methods: ["POST"], pathPrefix: "/api/orders" }),
          scenario("retry", { failFirstN: "3" }),
          scenario("duplicate", { rate: "1", methods: ["GET", "POST"] }),
          scenario("reorder", { window: "3", holdMs: "100", methods: ["PUT"] }),
        ],
      },
      tr,
    );
    expect(full.profile).toEqual({
      target_service: "orders",
      port: 8080,
      protocol: "http",
      direction: "inbound",
      seed: 42,
      max_events: 500,
      scenarios: [
        { kind: "failure", mode: "timeout", rate: 0.25, methods: ["POST"], path_prefix: "/api/orders" },
        { kind: "retry", fail_first_n: 3, mode: "http_503" },
        { kind: "duplicate", rate: 1, only_methods: ["GET", "POST"] },
        { kind: "reorder", window: 3, hold_ms: 100, methods: ["PUT"] },
      ],
    });
    expect(variantProblem("api=shop/api:1.2")).toBeNull();
  });

  it("[FP-14] [NFR-27] starts a fault-injection experiment from the structured editor with the keyboard", async () => {
    let body: ExperimentCreate | null = null;
    server.use(
      http.get(api("cases/case_1/experiments"), () => page([])),
      http.post(api("cases/case_1/experiments"), async ({ request }) => {
        body = (await request.json()) as ExperimentCreate;
        return HttpResponse.json(makeExperiment({ id: "exp_fault", status: "WAITING_APPROVAL", result: null }), { status: 202 });
      }),
    );
    const user = userEvent.setup();
    renderUi(<CaseExperiments caseId="case_1" canRun />);
    await user.selectOptions(await screen.findByRole("combobox", { name: t("experiments.kind") }), "fault_injection");
    const editor = screen.getByRole("group", { name: t("fault.title") });
    // an empty target service is caught before anything is sent
    await user.click(screen.getByRole("button", { name: t("experiments.start") }));
    expect(within(editor).getByLabelText(new RegExp(`^${t("fault.targetService")}`))).toHaveAccessibleDescription(new RegExp(t("fault.err.service").slice(0, 20)));
    expect(body).toBeNull();
    await user.type(within(editor).getByLabelText(new RegExp(`^${t("fault.targetService")}`)), "payments-api");

    // add a scenario with the keyboard: focus moves to its kind
    within(editor).getByRole("button", { name: t("fault.add") }).focus();
    await user.keyboard("{Enter}");
    const second = within(editor).getByRole("group", { name: t("fault.scenarioLegend", { index: 2, kind: t("faultScenario.delay") }) });
    const kind = within(second).getByRole("combobox", { name: t("fault.kind") });
    expect(kind).toHaveFocus();
    await user.selectOptions(kind, "duplicate");
    const duplicate = within(editor).getByRole("group", { name: t("fault.scenarioLegend", { index: 2, kind: t("faultScenario.duplicate") }) });
    expect(within(duplicate).getByRole("checkbox", { name: "GET" })).toBeChecked();
    await user.click(within(duplicate).getByRole("checkbox", { name: "POST" }));
    expect(screen.getByText(t("fault.redeliveryTitle"))).toBeInTheDocument();
    await user.clear(within(duplicate).getByLabelText(new RegExp(`^${t("fault.rate")}`)));
    await user.type(within(duplicate).getByLabelText(new RegExp(`^${t("fault.rate")}`)), "0.2");

    // remove the first scenario: focus returns to "Add scenario"
    const first = within(editor).getByRole("group", { name: t("fault.scenarioLegend", { index: 1, kind: t("faultScenario.delay") }) });
    await user.click(within(first).getByRole("button", { name: t("fault.removeNamed", { name: t("fault.scenarioLegend", { index: 1, kind: t("faultScenario.delay") }) }) }));
    expect(within(editor).getByRole("button", { name: t("fault.add") })).toHaveFocus();

    await user.click(screen.getByRole("button", { name: t("experiments.start") }));
    await waitFor(() => expect(navigation.router.push).toHaveBeenCalledWith("/experiments/exp_fault"));
    expect(body).toMatchObject({
      kind: "fault_injection",
      attempts: 5,
      fault: {
        target_service: "payments-api",
        protocol: "http",
        direction: "outbound",
        seed: 0,
        max_events: 1000,
        scenarios: [{ kind: "duplicate", rate: 0.2, only_methods: ["GET", "PUT", "DELETE", "POST"] }],
      },
    });
    expect(body).not.toHaveProperty("fault_profile");
  });

  it("[FP-14] switching a profile to TCP flags scenarios that need HTTP instead of dropping them", async () => {
    server.use(http.get(api("cases/case_1/experiments"), () => page([])));
    const user = userEvent.setup();
    renderUi(<CaseExperiments caseId="case_1" canRun />);
    await user.selectOptions(await screen.findByRole("combobox", { name: t("experiments.kind") }), "fault_injection");
    const editor = screen.getByRole("group", { name: t("fault.title") });
    await user.type(within(editor).getByLabelText(new RegExp(`^${t("fault.targetService")}`)), "orders");
    await user.selectOptions(within(editor).getByRole("combobox", { name: t("fault.kind") }), "reorder");
    await user.selectOptions(within(editor).getByRole("combobox", { name: t("fault.protocol") }), "tcp");
    expect(within(editor).getByText(t("fault.tcpNote"))).toBeInTheDocument();
    await user.click(screen.getByRole("button", { name: t("experiments.start") }));
    expect(await within(editor).findByText(t("fault.err.tcpKind"))).toBeInTheDocument();
    expect(screen.getByText(t("experiments.invalid"))).toBeInTheDocument();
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
    let status: ExperimentOut["status"] = "SEARCHING";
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

  it("[FP-07] [BD-13] [FT-11] comparative results show each arm with its own verdict, negative control and runs", async () => {
    const base = makeExperiment().result!;
    server.use(
      http.get(api("experiments/exp_1"), () =>
        HttpResponse.json(
          makeExperiment({
            result: {
              ...base,
              kind: "cross_browser",
              strict_verdict: "NOT_EVALUATED",
              blocked_reasons: [],
              fault_events_artifact_id: "art_faults",
              variants: [
                { name: "chromium", kind: "browser", strict_verdict: "VERIFIED_REPRODUCTION", match_count: 3, sample_count: 3, negative_control: "PASS", run_ids: ["run_c1"], confidence_interval: [0.4385, 1] },
                {
                  name: "webkit",
                  kind: "browser",
                  strict_verdict: "NOT_EVALUATED",
                  match_count: 0,
                  sample_count: 0,
                  negative_control: "NOT_RUN",
                  blocked_reasons: ["webkit is not installed in the runner image"],
                },
              ],
            },
          }),
        ),
      ),
      http.get(api("cases/case_1"), () => HttpResponse.json(makeCase())),
      http.get(api("projects/prj_demo"), () => HttpResponse.json(makeProject())),
    );
    renderUi(<ExperimentDetail experimentId="exp_1" />);
    const arms = await screen.findByRole("table", { name: t("experiments.armsTitle") });
    const rows = within(arms).getAllByRole("row");
    expect(rows).toHaveLength(3);
    expect(within(rows[1]!).getByText("Chromium")).toBeInTheDocument();
    expect(within(rows[1]!).getByText("Verified reproduction")).toBeInTheDocument();
    expect(within(rows[1]!).getByText("3 of 3 valid samples")).toBeInTheDocument();
    expect(within(rows[1]!).getByText(t("negativeControl.PASS"))).toBeInTheDocument();
    expect(within(rows[1]!).getByRole("link", { name: "run_c1" })).toHaveAttribute("href", "/runs/run_c1");
    expect(within(rows[2]!).getByText("WebKit")).toBeInTheDocument();
    expect(within(rows[2]!).getByText("webkit is not installed in the runner image")).toBeInTheDocument();
    expect(within(rows[2]!).getByText(t("negativeControl.NOT_RUN"))).toBeInTheDocument();
    expect(screen.getByText(t("experiments.armsNote"))).toBeInTheDocument();
    expect(screen.getByRole("button", { name: t("experiments.faultEventsDownload") })).toBeInTheDocument();
  });
});
