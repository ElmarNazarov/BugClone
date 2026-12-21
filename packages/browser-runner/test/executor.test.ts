// SPDX-License-Identifier: Apache-2.0
import { createHash } from "node:crypto";
import { mkdtempSync, readFileSync, rmSync } from "node:fs";
import os from "node:os";
import path from "node:path";

import { afterEach, beforeEach, describe, expect, test } from "vitest";

import { UI_OBSERVATION_KEYS, UiPlanSchema, type UiPlan } from "../src/contract.js";
import { allowedOrigins, classifyError, executePlan, isAllowedUrl, joinServiceUrl } from "../src/executor.js";
import { decodePng, encodePng, type RgbaImage } from "../src/png.js";
import { FakeContext, FakePage, TimeoutError, fakeLauncher, firstPage } from "./fakes.js";

let dir: string;

beforeEach(() => {
  dir = mkdtempSync(path.join(os.tmpdir(), "bctest-br-"));
});
afterEach(() => {
  rmSync(dir, { recursive: true, force: true });
});

function plan(items: unknown[], extra: Record<string, unknown> = {}): UiPlan {
  return UiPlanSchema.parse({ base_urls: { web: "http://web:3000" }, items, artifacts_dir: dir, ...extra });
}

function item(steps: unknown[], action: Record<string, unknown> = {}, phase = "actions", index = 0): unknown {
  return { phase, action_index: index, action: { kind: "ui", steps, ...action } };
}

const orderPage = (p: FakePage): void => {
  p.elements = [
    { testid: "qty", tag: "input", value: "" },
    { testid: "secret", tag: "input", type: "password", value: "" },
    { role: "button", name: "Ship", testid: "ship" },
    { testid: "summary", text: "Shipped  18 /\n Ordered 15" },
    { testid: "status", tag: "select", options: ["open", "closed"], value: "open" },
    { testid: "agree", tag: "input", type: "checkbox", checked: false },
    { testid: "hidden", visible: false, text: "hidden" },
  ];
};

describe("FR-23 UiAction execution", () => {
  test("executes steps and emits one strict UiObservation per step", async () => {
    const launcher = fakeLauncher({ setup: orderPage });
    const result = await executePlan(
      plan([
        item([
          { action: "goto", url: "/ui/orders/1" },
          { action: "fill", target: { testid: "qty" }, value: "5" },
          { action: "fill", target: { testid: "secret" }, value: "synthetic-pass" },
          { action: "select", target: { testid: "status" }, value: "closed" },
          { action: "check", target: { testid: "agree" } },
          { action: "click", target: { role: "button", name: "Ship" } },
          { action: "press", value: "Enter" },
          { action: "expect_text", target: { testid: "summary" }, value: "Shipped 18" },
          { action: "expect_visible", target: { testid: "ship" } },
          { action: "screenshot" },
          { action: "wait_for", url: "/ui/orders/1" },
          { action: "wait_for", value: "networkidle" },
        ]),
      ]),
      { launcher },
    );
    expect(result.infra.errors).toEqual([]);
    expect(result.infra.browser_available).toBe(true);
    expect(result.observations).toHaveLength(12);
    for (const obs of result.observations) {
      expect(Object.keys(obs).sort()).toEqual([...UI_OBSERVATION_KEYS].sort());
      expect(obs.ok).toBe(true);
      expect(obs.browser).toBe("chromium");
      expect(obs.url).toBe("http://web:3000/ui/orders/1");
    }
    const text = result.observations[7]!;
    expect(text.text).toBe("Shipped 18 / Ordered 15");
    expect(text.visible).toBe(true);
    expect(result.observations[8]).toMatchObject({ action: "expect_visible", visible: true, text: "" });
    expect(result.details[1]).toMatchObject({ value: "5", count: 1, selector_strategy: "testid" });
    expect(result.details[2]!.value).toBe("[masked]");
    expect(result.details[3]!.value).toBe("closed");
    expect(result.details[4]!.value).toBe("true");
    expect(result.details[5]!.selector_strategy).toBe("role");
    expect(result.details[0]!.http_status).toBe(200);
    expect(result.browsers).toEqual({ chromium: "chromium-fake-1.0" });
    expect(result.sessions).toHaveLength(1);
    expect(firstPage(launcher).calls).toContain("goto:http://web:3000/ui/orders/1");
    expect(firstPage(launcher).calls).toContain("keyboard:Enter");
  });

  test("screenshots are written with sha256 and referenced from the observation", async () => {
    const launcher = fakeLauncher({ setup: orderPage });
    const result = await executePlan(
      plan([item([{ action: "goto", url: "/x" }, { action: "screenshot" }, { action: "screenshot", target: { testid: "summary" } }])]),
      { launcher },
    );
    expect(result.screenshots).toHaveLength(2);
    const shot = result.screenshots[0]!;
    expect(shot.name).toBe("ui-actions-a0-s1-chromium.png");
    const bytes = readFileSync(shot.path);
    expect(shot.sha256).toBe(createHash("sha256").update(bytes).digest("hex"));
    expect(result.observations[1]!.screenshot_ref).toBe(shot.name);
    expect(result.observations[2]!.screenshot_ref).toBe("ui-actions-a0-s2-chromium.png");
  });

  test("expect_visible also reports the element text for ui_text checks on the same selector", async () => {
    const launcher = fakeLauncher({ setup: orderPage });
    const result = await executePlan(
      plan([item([{ action: "goto", url: "/x" }, { action: "expect_visible", target: { testid: "summary" } }], {}, "observe")]),
      { launcher },
    );
    expect(result.observations[1]).toMatchObject({
      phase: "observe",
      action_index: 0,
      step_index: 1,
      ok: true,
      visible: true,
      text: "Shipped 18 / Ordered 15",
    });
    expect(result.details[1]).toMatchObject({ text_truncated: false, selector_strategy: "testid" });
  });

  test("expectation mismatch is evidence: ok=false but the action continues", async () => {
    const launcher = fakeLauncher({ setup: orderPage });
    const result = await executePlan(
      plan([
        item([
          { action: "goto", url: "/x" },
          { action: "expect_text", target: { testid: "summary" }, value: "Shipped 15", timeout_ms: 300 },
          { action: "expect_visible", target: { testid: "hidden" }, timeout_ms: 200 },
          { action: "expect_visible", target: { testid: "missing" }, timeout_ms: 200 },
          { action: "click", target: { testid: "ship" } },
        ]),
      ]),
      { launcher },
    );
    const [, text, hidden, missing, click] = result.observations;
    expect(text).toMatchObject({ ok: false, text: "Shipped 18 / Ordered 15" });
    expect(text!.error).toMatch(/^expectation_failed:/);
    expect(hidden).toMatchObject({ ok: false, visible: false, text: null });
    expect(missing).toMatchObject({ ok: false, visible: false, text: null });
    expect(result.details[3]!.count).toBe(0);
    expect(click).toMatchObject({ ok: true });
    expect(result.infra.errors).toEqual([]);
    // failure evidence screenshots for the failed expectations
    expect(text!.screenshot_ref).toBe("ui-actions-a0-s1-chromium-failure.png");
  });

  test("expect_text waits for the text to change within the step timeout", async () => {
    const launcher = fakeLauncher({
      setup: (p) => {
        p.elements = [{ testid: "s", text: "Loading", textAfterReads: { reads: 2, text: "Done" } }];
      },
    });
    const result = await executePlan(plan([item([{ action: "expect_text", target: { testid: "s" }, value: "Done", timeout_ms: 2000 }])]), {
      launcher,
    });
    expect(result.observations[0]).toMatchObject({ ok: true, text: "Done" });
  });

  test("hard step failure skips the rest of the action but not later actions", async () => {
    const launcher = fakeLauncher({ setup: orderPage });
    const result = await executePlan(
      plan([
        item([
          { action: "goto", url: "/x" },
          { action: "click", target: { testid: "nope" }, timeout_ms: 200 },
          { action: "click", target: { testid: "ship" } },
        ]),
        item([{ action: "click", target: { testid: "ship" } }], {}, "observe", 1),
      ]),
      { launcher },
    );
    expect(result.observations.map((o) => o.ok)).toEqual([true, false, false, true]);
    expect(result.observations[1]!.error).toMatch(/^selector_not_found:/);
    expect(result.observations[2]!.error).toBe("skipped: previous step failed");
    expect(result.observations[3]!.phase).toBe("observe");
    expect(result.infra.errors).toEqual([]);
    expect(result.details[1]!.failure_screenshot).toBe("ui-actions-a0-s1-chromium-failure.png");
  });

  test("ambiguous selectors fail instead of acting on an arbitrary element", async () => {
    const launcher = fakeLauncher({
      setup: (p) => {
        p.elements = [{ text: "Delete" }, { text: "Delete" }];
      },
    });
    const result = await executePlan(plan([item([{ action: "click", target: { text: "Delete" } }])]), { launcher });
    expect(result.observations[0]!.error).toMatch(/^selector_ambiguous: 2 elements match text/);
    expect(result.details[0]!.count).toBe(2);
  });

  test("invalid step parameters are reported per step", async () => {
    const launcher = fakeLauncher({ setup: orderPage });
    const result = await executePlan(
      plan([
        item([{ action: "fill", target: { testid: "qty" } }]),
        item([{ action: "goto" }], {}, "actions", 1),
        item([{ action: "check", target: { testid: "agree" }, value: "maybe" }], {}, "actions", 2),
        item([{ action: "wait_for" }], {}, "actions", 3),
        item([{ action: "click", target: { testid: "ship" }, value: "triple" }], {}, "actions", 4),
      ]),
      { launcher },
    );
    for (const obs of result.observations) {
      expect(obs.ok).toBe(false);
      expect(obs.error).toMatch(/^invalid_step:/);
    }
  });

  test("timeouts are classified as timeout, never as a page symptom", async () => {
    const launcher = fakeLauncher({
      setup: (p) => {
        p.elements = [{ testid: "b", clickThrows: new TimeoutError("locator.click: Timeout 200ms exceeded.") }];
      },
    });
    const result = await executePlan(plan([item([{ action: "click", target: { testid: "b" } }])]), { launcher });
    expect(result.observations[0]!.error).toMatch(/^timeout:/);
  });

  test("navigation errors are classified", async () => {
    const launcher = fakeLauncher({
      setup: (p) => {
        p.gotoThrows = new Error("page.goto: net::ERR_CONNECTION_REFUSED at http://web:3000/x");
      },
    });
    const result = await executePlan(plan([item([{ action: "goto", url: "/x" }, { action: "screenshot" }])]), { launcher });
    expect(result.observations[0]!.error).toMatch(/^navigation_failed:/);
    expect(result.observations[1]!.error).toBe("skipped: previous step failed");
  });

  test("HTTP error pages are recorded with their status (the UI symptom is evidence)", async () => {
    const launcher = fakeLauncher({
      setup: (p) => {
        p.gotoStatus = 500;
      },
    });
    const result = await executePlan(plan([item([{ action: "goto", url: "/x" }])]), { launcher });
    expect(result.observations[0]!.ok).toBe(true);
    expect(result.details[0]!.http_status).toBe(500);
  });
});

describe("FT-05 / FP-07 browser selection and availability", () => {
  test("missing browser: result still written, every step recorded, browser_available=false with remediation", async () => {
    const launcher = fakeLauncher({ setup: orderPage, unavailable: ["webkit"] });
    const result = await executePlan(
      plan([
        item([{ action: "goto", url: "/x" }, { action: "screenshot" }], { browser: "webkit" }),
        item([{ action: "goto", url: "/x" }], { browser: "chromium" }, "actions", 1),
      ]),
      { launcher },
    );
    expect(result.infra.browser_available).toBe(false);
    expect(result.infra.runner_ok).toBe(false);
    expect(result.infra.errors).toHaveLength(1);
    expect(result.infra.errors[0]).toMatch(/^browser_unavailable: webkit: .*remediation: run the plan inside the bugclone\/browser-runner image/);
    expect(result.infra.errors[0]).not.toContain("Looks like Playwright");
    expect(result.observations.map((o) => [o.browser, o.ok])).toEqual([
      ["webkit", false],
      ["webkit", false],
      ["chromium", true],
    ]);
    expect(result.browsers).toEqual({ chromium: "chromium-fake-1.0" });
  });

  test("each engine gets its own browser and context; same session key reuses the page", async () => {
    const launcher = fakeLauncher({ setup: orderPage });
    await executePlan(
      plan([
        item([{ action: "goto", url: "/a" }], { browser: "firefox" }),
        item([{ action: "goto", url: "/b" }], { browser: "webkit" }, "actions", 1),
        item([{ action: "expect_visible", target: { testid: "ship" } }], { browser: "firefox" }, "observe", 2),
      ]),
      { launcher },
    );
    expect([...launcher.browsers.keys()].sort()).toEqual(["firefox", "webkit"]);
    expect(launcher.browsers.get("firefox")!.contexts).toHaveLength(1);
    expect(launcher.browsers.get("firefox")!.closed).toBe(true);
    expect(launcher.browsers.get("firefox")!.contexts[0]!.closed).toBe(true);
  });

  test("context creation failure is an infrastructure error", async () => {
    const launcher = fakeLauncher({ contextThrows: new Error("browser.newContext: Invalid timezone ID: Mars/Base") });
    const result = await executePlan(plan([item([{ action: "goto", url: "/x" }])]), { launcher });
    expect(result.observations[0]!.error).toMatch(/^context_failed:/);
    expect(result.infra.errors[0]).toMatch(/^context_failed: chromium: browser.newContext: Invalid timezone ID/);
  });

  test("fixed clock and device profile are applied to the context", async () => {
    const launcher = fakeLauncher({ setup: orderPage });
    const result = await executePlan(
      plan([item([{ action: "goto", url: "/x" }], { viewport: [390, 844] })], {
        profile: { fixed_time: "2026-01-02T03:04:05Z", device: "Pixel 7", timezone_id: "Europe/Berlin" },
      }),
      { launcher },
    );
    const ctx = launcher.browsers.get("chromium")!.contexts[0] as FakeContext;
    expect(ctx.fixedTime?.toISOString()).toBe("2026-01-02T03:04:05.000Z");
    expect(ctx.options).toMatchObject({ isMobile: true, userAgent: "UA-Pixel", timezoneId: "Europe/Berlin" });
    expect(result.sessions[0]).toMatchObject({ device: "Pixel 7", timezone_id: "Europe/Berlin", viewport: [390, 844] });
  });
});

describe("TH-04 default-deny egress and infra errors", () => {
  test("allowed origins come from base_urls and allow_origins only", () => {
    const p = plan([], { allow_origins: ["http://cdn:8080"] });
    const origins = allowedOrigins(p);
    expect(isAllowedUrl("http://web:3000/x", origins)).toBe(true);
    expect(isAllowedUrl("ws://web:3000/socket", origins)).toBe(true);
    expect(isAllowedUrl("http://cdn:8080/a.js", origins)).toBe(true);
    expect(isAllowedUrl("https://web:3000/x", origins)).toBe(false);
    expect(isAllowedUrl("http://169.254.169.254/latest/meta-data", origins)).toBe(false);
    expect(isAllowedUrl("file:///etc/passwd", origins)).toBe(false);
    expect(isAllowedUrl("data:image/png;base64,AAAA", origins)).toBe(true);
  });

  test("requests to other origins are aborted, counted and reported with redacted URLs", async () => {
    const launcher = fakeLauncher({
      setup: (p) => {
        orderPage(p);
        // the page calls out to an external tracker when the button is clicked
        p.elements[2]!.onClick = () => {
          void p.context.routeRequest("https://tracker.example/collect?token=abc&u=1");
          void p.context.routeRequest("http://web:3000/api/ok");
        };
      },
    });
    const result = await executePlan(
      plan([item([{ action: "goto", url: "/x" }, { action: "click", target: { testid: "ship" } }])]),
      { launcher },
    );
    expect(result.infra.blocked_egress_attempts).toBe(1);
    const blocked = result.failed_requests.filter((r) => r.blocked);
    expect(blocked).toHaveLength(1);
    expect(blocked[0]!.url).toBe("https://tracker.example/collect?token=REDACTED&u=1");
    // a blocked sub-request is evidence, not an infrastructure failure of the runner
    expect(result.infra.errors).toEqual([]);
  });

  test("navigation that leaves the sandbox origins is reported as egress_blocked", async () => {
    const launcher = fakeLauncher({
      setup: (p) => {
        orderPage(p);
        const goto = p.goto.bind(p);
        p.goto = async () => goto("https://login.example/sso");
      },
    });
    const result = await executePlan(plan([item([{ action: "goto", url: "/x" }])]), { launcher });
    expect(result.observations[0]!.error).toMatch(/^egress_blocked:/);
  });

  test("unknown service is a plan/infra error", async () => {
    const launcher = fakeLauncher({ setup: orderPage });
    const result = await executePlan(plan([item([{ action: "goto", url: "/x" }], { service: "admin" })]), { launcher });
    expect(result.observations[0]!.error).toMatch(/^unknown_service:/);
    expect(result.infra.errors[0]).toMatch(/^unknown_service:/);
  });

  test("run deadline: remaining steps are recorded and timed_out is set", async () => {
    const launcher = fakeLauncher({ setup: orderPage });
    let t = 0;
    const result = await executePlan(
      plan([item([{ action: "goto", url: "/x" }]), item([{ action: "goto", url: "/y" }], {}, "observe", 1)]),
      {
        launcher,
        deadlineMs: 1000,
        now: () => {
          t += 400;
          return t;
        },
      },
    );
    expect(result.infra.timed_out).toBe(true);
    expect(result.infra.errors).toContain("timeout: run deadline exceeded before all steps executed");
    const last = result.observations[result.observations.length - 1]!;
    expect(last.error).toMatch(/^deadline_exceeded:/);
  });

  test("cancellation records cancelled steps and an infra error", async () => {
    const launcher = fakeLauncher({ setup: orderPage });
    const controller = new AbortController();
    controller.abort();
    const result = await executePlan(plan([item([{ action: "goto", url: "/x" }])]), { launcher, signal: controller.signal });
    expect(result.observations[0]!.error).toMatch(/^cancelled:/);
    expect(result.infra.errors[0]).toMatch(/^cancelled:/);
  });

  test("console errors and failed responses are captured, redacted and attributed to the step", async () => {
    const launcher = fakeLauncher({
      setup: (p) => {
        orderPage(p);
        p.elements[2]!.onClick = () => {
          const ctx = p.context;
          ctx.emit("console", {
            type: () => "error",
            text: () => "TOTAL_OVERFLOW for buyer@example.com token=abcdef",
            location: () => ({ url: "http://web:3000/app.js?sig=123" }),
          });
          ctx.emit("console", { type: () => "log", text: () => "noise", location: () => null });
          ctx.emit("weberror", { error: () => new TypeError("x is undefined") });
          ctx.emit("response", {
            status: () => 500,
            url: () => "http://web:3000/api/orders/1/ship?access_token=zzz",
            request: () => ({ method: () => "POST", resourceType: () => "fetch" }),
          });
          ctx.emit("dialog", { type: () => "confirm", message: () => "Delete order for a@b.co?", accept: async () => undefined, dismiss: async () => undefined });
        };
      },
    });
    const result = await executePlan(plan([item([{ action: "goto", url: "/x" }, { action: "click", target: { testid: "ship" } }])]), {
      launcher,
    });
    expect(result.console_errors).toHaveLength(2);
    expect(result.console_errors[0]).toMatchObject({
      kind: "console",
      message: "TOTAL_OVERFLOW for [email] token=REDACTED",
      location: "http://web:3000/app.js?sig=REDACTED",
      phase: "actions",
      action_index: 0,
      step_index: 1,
      browser: "chromium",
    });
    expect(result.console_errors[1]).toMatchObject({ kind: "pageerror", message: "TypeError: x is undefined" });
    expect(result.failed_requests[0]).toMatchObject({
      method: "POST",
      status: 500,
      url: "http://web:3000/api/orders/1/ship?access_token=REDACTED",
      blocked: false,
    });
    expect(result.dialogs[0]).toMatchObject({ type: "confirm", message: "Delete order for [email]?", handled: "accepted" });
  });

  test("actors without injected credentials are reported in notes, never silently assumed", async () => {
    const launcher = fakeLauncher({ setup: orderPage });
    const result = await executePlan(plan([item([{ action: "goto", url: "/x" }], { actor: "buyer" })]), { launcher });
    expect(result.notes.join(" ")).toContain('actor "buyer" has no injected credentials');
  });

  test("helpers: service URL join keeps prefixes and refuses origin escapes; error classification", () => {
    expect(joinServiceUrl("http://web:3000/app/", "/orders/1?x=1")).toBe("http://web:3000/app/orders/1?x=1");
    expect(joinServiceUrl("http://web:3000", "/a")).toBe("http://web:3000/a");
    expect(() => joinServiceUrl("http://web:3000", "/@evil.example/")).not.toThrow();
    expect(classifyError(new TimeoutError("Timeout 5ms exceeded")).code).toBe("timeout");
    expect(classifyError(new Error("Target page, context or browser has been closed")).code).toBe("target_closed");
    expect(classifyError(new Error("net::ERR_NAME_NOT_RESOLVED")).code).toBe("navigation_failed");
    expect(classifyError(new Error("weird")).code).toBe("action_failed");
  });
});

describe("FP-07 cross-browser screenshot diffs", () => {
  const white = (): RgbaImage => {
    const data = new Uint8Array(8 * 8 * 4).fill(255);
    return { width: 8, height: 8, data };
  };

  test("[FP-07] the same step in several engines is diffed against the first engine with a mask artifact", async () => {
    const shifted = white();
    for (let x = 0; x < 8; x++) shifted.data.set([0, 0, 0, 255], (3 * 8 + x) * 4);
    const launcher = fakeLauncher({
      setup: orderPage,
      screenshots: {
        chromium: Buffer.from(encodePng(white())),
        firefox: Buffer.from(encodePng(white())),
        webkit: Buffer.from(encodePng(shifted)),
      },
    });
    const steps = [{ action: "goto", url: "/ui/orders/1" }, { action: "screenshot" }];
    const result = await executePlan(
      plan([
        item(steps, { browser: "webkit" }, "observe", 0),
        item(steps, { browser: "chromium" }, "observe", 1),
        item(steps, { browser: "firefox" }, "observe", 2),
        item([{ action: "screenshot" }], { browser: "chromium" }, "observe", 3),
      ]),
      { launcher },
    );
    expect(result.infra.errors).toEqual([]);
    expect(result.screenshot_diffs).toHaveLength(2);
    const [firefox, webkit] = [...result.screenshot_diffs].sort((a, b) => a.candidate.browser.localeCompare(b.candidate.browser));
    expect(firefox).toMatchObject({
      phase: "observe",
      step_index: 1,
      baseline: { browser: "chromium", action_index: 1, name: "ui-observe-a1-s1-chromium.png" },
      candidate: { browser: "firefox", action_index: 2 },
      comparable: true,
      differing_pixels: 0,
      mask: null,
      threshold: 16,
    });
    expect(webkit).toMatchObject({ comparable: true, differing_pixels: 8, ratio: 0.125, bbox: [0, 3, 8, 1] });
    expect(webkit!.mask).toBe("ui-diff-observe-s1-a1-chromium-vs-a0-webkit.png");
    const mask = result.screenshots.find((s) => s.name === webkit!.mask)!;
    expect(decodePng(readFileSync(mask.path)).height).toBe(8);
    expect(mask.sha256).toBe(createHash("sha256").update(readFileSync(mask.path)).digest("hex"));
  });

  test("[FP-07] single-engine plans keep no diffs and undecodable shots are reported as not comparable", async () => {
    const single = await executePlan(plan([item([{ action: "goto", url: "/x" }, { action: "screenshot" }])]), {
      launcher: fakeLauncher({ setup: orderPage }),
    });
    expect(single.screenshot_diffs).toEqual([]);
    const steps = [{ action: "goto", url: "/x" }, { action: "screenshot" }];
    const fakeBytes = await executePlan(
      plan([item(steps, { browser: "chromium" }, "actions", 0), item(steps, { browser: "firefox" }, "actions", 1)]),
      { launcher: fakeLauncher({ setup: orderPage }) },
    );
    expect(fakeBytes.screenshot_diffs).toHaveLength(1);
    expect(fakeBytes.screenshot_diffs[0]).toMatchObject({ comparable: false, mask: null });
    expect(fakeBytes.screenshot_diffs[0]!.reason).toMatch(/^undecodable screenshot/);
  });

  test("[FP-07] a launched engine that differs from its pin is recorded as a note", async () => {
    const launcher = fakeLauncher({ setup: orderPage, versions: { chromium: "161.0.8219.4", firefox: "150.0" } });
    const steps = [{ action: "goto", url: "/x" }];
    const result = await executePlan(
      plan([item(steps, { browser: "chromium" }, "actions", 0), item(steps, { browser: "firefox" }, "actions", 1)]),
      { launcher },
    );
    expect(result.browsers).toEqual({ chromium: "161.0.8219.4", firefox: "150.0" });
    expect(result.notes.filter((n) => n.includes("differs from the pin"))).toEqual([
      expect.stringContaining("firefox 150.0 differs from the pin 162.0.1"),
    ]);
  });
});
