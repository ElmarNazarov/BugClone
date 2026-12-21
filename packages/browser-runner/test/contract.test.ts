// SPDX-License-Identifier: Apache-2.0
import { describe, expect, test } from "vitest";

import { UiPlanSchema, UiStepSchema, describeIssues } from "../src/contract.js";

const minimalItem = {
  phase: "actions",
  action_index: 0,
  action: { kind: "ui", steps: [{ action: "goto", url: "/ui/orders/1" }] },
};

describe("FR-19 ui-plan validation", () => {
  test("applies domain defaults and runner profile defaults", () => {
    const plan = UiPlanSchema.parse({ base_urls: { web: "http://web:3000" }, items: [minimalItem] });
    const action = plan.items[0]!.action;
    expect(action.browser).toBe("chromium");
    expect(action.viewport).toEqual([1280, 800]);
    expect(action.service).toBe("web");
    expect(action.steps[0]!.timeout_ms).toBe(10_000);
    expect(plan.artifacts_dir).toBe("/out/artifacts");
    expect(plan.profile).toMatchObject({
      locale: "en-US",
      timezone_id: "UTC",
      color_scheme: "light",
      reduced_motion: "reduce",
      dialog_policy: "accept",
    });
    expect(plan.screenshot_on_failure).toBe(true);
  });

  test("rejects absolute and protocol-relative UI urls (no external navigation)", () => {
    for (const url of ["http://evil.example/x", "//evil.example/x", "ui/orders"]) {
      expect(UiStepSchema.safeParse({ action: "goto", url }).success).toBe(false);
    }
    expect(UiStepSchema.safeParse({ action: "goto", url: "/ok?x=1" }).success).toBe(true);
  });

  test("rejects unknown fields in executable step/selector/action like the strict domain models", () => {
    expect(UiStepSchema.safeParse({ action: "click", target: { testid: "a" }, script: "x" }).success).toBe(false);
    expect(UiStepSchema.safeParse({ action: "click", target: { testid: "a", xpath: "//a" } }).success).toBe(false);
    const plan = { base_urls: { web: "http://web:3000" }, items: [{ ...minimalItem, action: { ...minimalItem.action, extra: 1 } }] };
    expect(UiPlanSchema.safeParse(plan).success).toBe(false);
  });

  test("selector needs role, testid, text or css; css is bounded", () => {
    expect(UiStepSchema.safeParse({ action: "click", target: { name: "Ship" } }).success).toBe(false);
    expect(UiStepSchema.safeParse({ action: "click", target: { css: "a".repeat(201) } }).success).toBe(false);
    expect(UiStepSchema.safeParse({ action: "click", target: { role: "button", name: "Ship" } }).success).toBe(true);
  });

  test("timeouts are bounded to the domain range", () => {
    expect(UiStepSchema.safeParse({ action: "click", target: { testid: "a" }, timeout_ms: 50 }).success).toBe(false);
    expect(UiStepSchema.safeParse({ action: "click", target: { testid: "a" }, timeout_ms: 120_001 }).success).toBe(false);
  });

  test("base urls must be http(s) without embedded credentials", () => {
    for (const base of ["file:///etc/passwd", "http://user:pw@web:3000", "not a url"]) {
      const r = UiPlanSchema.safeParse({ base_urls: { web: base }, items: [] });
      expect(r.success).toBe(false);
    }
  });

  test("artifacts_dir may not traverse upwards", () => {
    const r = UiPlanSchema.safeParse({ base_urls: {}, items: [], artifacts_dir: "/out/../etc" });
    expect(r.success).toBe(false);
  });

  test("unknown top-level keys are tolerated for forward compatibility", () => {
    const r = UiPlanSchema.safeParse({ base_urls: {}, items: [], run_id: "r1" });
    expect(r.success).toBe(true);
  });

  test("issue descriptions never echo input values", () => {
    const r = UiPlanSchema.safeParse({
      base_urls: { web: "http://web:3000" },
      items: [],
      actors: { buyer: { extra_http_headers: { "x-token": 42 } } },
    });
    expect(r.success).toBe(false);
    if (!r.success) {
      const text = describeIssues(r.error);
      expect(text).toContain("actors.buyer.extra_http_headers.x-token");
      expect(text).not.toContain("42");
    }
  });
});
