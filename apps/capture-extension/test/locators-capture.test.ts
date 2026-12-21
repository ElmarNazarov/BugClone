// SPDX-License-Identifier: Apache-2.0
import { describe, expect, it } from "vitest";
import { navigationDraft, processHookPayload, sanitizeShape, userStep, type ProcessContext } from "../src/shared/capture.js";
import { accessibleName, cssPath, implicitRole, interactiveTarget, locatorCandidates } from "../src/shared/locators.js";

const ORIGIN = "https://app.example.test";

function doc(html: string): Document {
  return new DOMParser().parseFromString(`<!DOCTYPE html><html><body>${html}</body></html>`, "text/html");
}

function ctx(now = 10_500): ProcessContext & { counts: Record<string, number> } {
  const counts: Record<string, number> = {};
  return {
    counts,
    allowlist: [ORIGIN],
    startedEpochMs: 10_000,
    count: (k, n = 1) => {
      counts[k] = (counts[k] ?? 0) + n;
    },
    now: () => now,
  };
}

describe("FR-23 §12.2 locator candidates (role/testid first, no values)", () => {
  it("prefers testid, then role with accessible name, then text and css", () => {
    const d = doc(`<main><button data-testid="save-btn" id="save">Save draft</button></main>`);
    const el = d.querySelector("button")!;
    expect(locatorCandidates(el)).toEqual([
      "testid=save-btn",
      'role=button[name="Save draft"]',
      'text="Save draft"',
      "css=#save",
    ]);
  });

  it("names inputs from their label, never from their value", () => {
    const d = doc(`<label for="email">Work email</label><input id="email" type="email" value="alice@example.com">`);
    const input = d.querySelector("input")!;
    (input as HTMLInputElement).value = "typed@example.com";
    const c = locatorCandidates(input);
    expect(c[0]).toBe('role=textbox[name="Work email"]');
    expect(c.join(" ")).not.toContain("alice");
    expect(c.join(" ")).not.toContain("typed");
  });

  it("masks PII in accessible names and bounds their length", () => {
    const d = doc(`<a href="/u">Profile of bob@example.com ${"x".repeat(300)}</a>`);
    const c = locatorCandidates(d.querySelector("a")!);
    expect(c[0]).toMatch(/^role=link\[name="Profile of \[email\]/);
    for (const l of c) expect(l.length).toBeLessThanOrEqual(160);
  });

  it("ignores generated ids and builds a short nth-of-type css path", () => {
    const d = doc(`<ul id="react-select-123"><li>a</li><li><span>b</span></li></ul>`);
    const span = d.querySelectorAll("span")[0]!;
    expect(cssPath(span)).toBe("body > ul > li:nth-of-type(2) > span");
    expect(locatorCandidates(span).some((c) => c.includes("react-select"))).toBe(false);
  });

  it("derives implicit roles and attributes clicks to the interactive ancestor", () => {
    const d = doc(`<button><span id="icon">*</span> Delete</button><input type="checkbox"><a>plain</a>`);
    expect(implicitRole(d.querySelector("input")!)).toBe("checkbox");
    expect(implicitRole(d.querySelector("a")!)).toBeNull();
    expect(interactiveTarget(d.getElementById("icon"))!.tagName).toBe("BUTTON");
    expect(accessibleName(d.querySelector("button")!)).toBe("* Delete");
  });

  it("does not name containers by their content (forms, lists, regions)", () => {
    const d = doc(`<form id="f"><label for="n">Name</label><input id="n"><button>Save</button></form>
      <form aria-label="Checkout"></form><ul><li>one</li></ul>`);
    expect(locatorCandidates(d.getElementById("f")!)).toEqual(["role=form", "css=#f"]);
    expect(locatorCandidates(d.querySelectorAll("form")[1]!)[0]).toBe('role=form[name="Checkout"]');
    expect(accessibleName(d.querySelector("ul")!)).toBe("");
    expect(accessibleName(d.querySelector("li")!)).toBe("one");
  });
});

describe("FT-07 TH-05 hook payload processing", () => {
  it("[FT-07] redacts network summaries before they leave the page", () => {
    const c = ctx();
    const item = processHookPayload(
      {
        type: "network",
        data: {
          kind: "fetch",
          method: "post",
          url: `${ORIGIN}/api/orders/77?access_token=abc&page=1`,
          status: 500,
          start_epoch_ms: 10_200,
          duration_ms: 31.6,
          error: null,
          initiator: "fetch",
          response_shape: { id: 5, email: "x@y.zz" },
        },
      },
      c,
    );
    expect(item?.kind).toBe("network");
    if (item?.kind !== "network") throw new Error("unexpected");
    expect(item.event).toMatchObject({ type: "network", method: "POST", status: 500, relative_ms: 200, url_pattern: `${ORIGIN}/api/orders/:id` });
    expect(item.record.url).toBe(`${ORIGIN}/api/orders/77?page=1`);
    expect(item.record.duration_ms).toBe(32);
    expect(item.record.response_shape).toEqual({ id: "number", email: "string" });
    expect(c.counts["query_param:access_token"]).toBe(1);
  });

  it("[FT-07] reduces third-party requests to their origin and drops their shape", () => {
    const item = processHookPayload(
      { type: "network", data: { kind: "xhr", method: "GET", url: "https://ads.other.test/t?id=1", status: 204, start_epoch_ms: 10_000, response_shape: { a: 1 } } },
      ctx(),
    );
    if (item?.kind !== "network") throw new Error("unexpected");
    expect(item.record.url).toBe("https://ads.other.test");
    expect(item.record.cross_origin).toBe(true);
    expect(item.record.response_shape).toBeNull();
  });

  it("masks console messages and validates error classes", () => {
    const c = ctx();
    const item = processHookPayload(
      {
        type: "console",
        data: { kind: "error", message: "Failed for alice@example.com token=abc123", error_class: "TypeError", source: `${ORIGIN}/app.js?v=1&sig=zz`, epoch_ms: 10_900 },
      },
      c,
    );
    if (item?.kind !== "console") throw new Error("unexpected");
    expect(item.event).toMatchObject({ type: "error", error_class: "TypeError", relative_ms: 900 });
    expect(item.record.message).toBe("Failed for [email] token=[secret]");
    expect(item.record.source).toBe(`${ORIGIN}/app.js?v=1`);
    const bad = processHookPayload({ type: "console", data: { kind: "console", message: "m", error_class: "<img onerror=x>" } }, c);
    if (bad?.kind !== "console") throw new Error("unexpected");
    expect(bad.record.error_class).toBe("ConsoleError");
  });

  it("rejects malformed payloads", () => {
    const c = ctx();
    expect(processHookPayload(null, c)).toBeNull();
    expect(processHookPayload({ type: "network", data: { kind: "beacon", url: ORIGIN } }, c)).toBeNull();
    expect(processHookPayload({ type: "network", data: { kind: "fetch" } }, c)).toBeNull();
    expect(processHookPayload({ type: "other", data: {} }, c)).toBeNull();
  });

  it("keeps only keys and closed-set type names in JSON shapes", () => {
    const shape = sanitizeShape({ user: { email: "alice@example.com", list: ["secret-value"] }, "alice@example.com": "number" }, 0, () => undefined);
    expect(shape).toEqual({ user: { email: "string", list: ["string"] }, "[email]": "number" });
  });
});

describe("§12.2 user steps never carry input values", () => {
  it("records clicks with locators and the page URL pattern", () => {
    const d = doc(`<button data-testid="pay">Pay</button>`);
    const item = userStep("click", d.querySelector("button")!, `${ORIGIN}/checkout/42?coupon=X`, ctx());
    expect(item?.event).toMatchObject({ type: "click", url_pattern: `${ORIGIN}/checkout/:id`, relative_ms: 500 });
    expect(item?.event.locator_candidates[0]).toBe("testid=pay");
  });

  it("[FT-07] does not record inputs into password, OTP or payment fields at all", () => {
    const d = doc(`<input type="password" id="pw"><input autocomplete="cc-number" id="cc"><input name="title" id="t">`);
    const c = ctx();
    expect(userStep("input", d.getElementById("pw")!, ORIGIN, c)).toBeNull();
    expect(userStep("input", d.getElementById("cc")!, ORIGIN, c)).toBeNull();
    expect(c.counts.sensitive_field_input).toBe(2);
    const ok = userStep("input", d.getElementById("t")!, ORIGIN, c);
    expect(ok?.event.type).toBe("input");
    expect(JSON.stringify(ok)).not.toMatch(/"value"/);
  });

  it("marks navigations outside the allowlist without their URL", () => {
    expect(navigationDraft("https://bank.other.test/account/1", ctx()).url_pattern).toBe("[outside origin allowlist]");
    expect(navigationDraft(`${ORIGIN}/a/1`, ctx()).url_pattern).toBe(`${ORIGIN}/a/:id`);
  });
});
