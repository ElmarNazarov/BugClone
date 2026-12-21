// SPDX-License-Identifier: Apache-2.0
import { describe, expect, test } from "vitest";

import { BrowserProfileSchema, SelectorSchema, UiActionSchema } from "../src/contract.js";
import { buildContextOptions, launchOptionsFor, sessionKey } from "../src/profile.js";
import { buildCandidates, describeSelector, resolveSelector } from "../src/selectors.js";
import { FakePage, asPage } from "./fakes.js";

function page(elements: FakePage["elements"]): FakePage {
  const p = new FakePage();
  p.elements = elements;
  return p;
}

const sel = (s: Record<string, unknown>) => SelectorSchema.parse(s);

describe("FR-23 selector strategy prefers role/testid", () => {
  test("candidate order is role, testid, text, css and css is forced to the css engine", () => {
    const p = page([]);
    const c = buildCandidates(asPage(p), sel({ css: "#x", text: "Ship", testid: "ship", role: "button", name: "Ship" }));
    expect(c.map((x) => x.strategy)).toEqual(["role", "testid", "text", "css"]);
  });

  test("first uniquely resolving strategy wins", async () => {
    const p = page([
      { role: "button", name: "Ship" },
      { role: "button", name: "Ship all" },
      { testid: "ship-btn", role: "button", name: "Ship" },
    ]);
    // role+name "Ship" is ambiguous (3 matches), testid is unique -> testid wins
    const r = await resolveSelector(asPage(p), sel({ role: "button", name: "Ship", testid: "ship-btn" }), {
      deadline: Date.now() + 1000,
    });
    expect(r.kind).toBe("found");
    if (r.kind === "found") expect(r.strategy).toBe("testid");
  });

  test("ambiguity is reported, not silently resolved to the first match", async () => {
    const p = page([{ text: "Delete" }, { text: "Delete" }]);
    const r = await resolveSelector(asPage(p), sel({ text: "Delete" }), { deadline: Date.now() + 1000 });
    expect(r).toMatchObject({ kind: "ambiguous", strategy: "text", count: 2 });
  });

  test("nth disambiguates", async () => {
    const p = page([{ text: "Delete" }, { text: "Delete" }]);
    const r = await resolveSelector(asPage(p), sel({ text: "Delete", nth: 1 }), { deadline: Date.now() + 1000 });
    expect(r).toMatchObject({ kind: "found", count: 2 });
  });

  test("polls until the element appears, then gives up at the deadline", async () => {
    const p = page([{ testid: "late", appearsAfterPolls: 3 }]);
    let t = 0;
    const r = await resolveSelector(asPage(p), sel({ testid: "late" }), {
      deadline: 10_000,
      now: () => t,
      sleep: async (ms) => {
        t += ms;
      },
    });
    expect(r.kind).toBe("found");
    const missing = await resolveSelector(asPage(page([])), sel({ testid: "nope" }), {
      deadline: 300,
      now: () => t,
      sleep: async (ms) => {
        t += ms;
      },
    });
    expect(missing).toEqual({ kind: "not_found", count: 0 });
  });

  test("describeSelector is bounded", () => {
    const d = describeSelector(sel({ text: "x".repeat(500), nth: 2 }));
    expect(d.length).toBeLessThan(80);
    expect(d).toContain("nth=2");
  });
});

describe("FP-07 deterministic browser profiles", () => {
  const profile = BrowserProfileSchema.parse({});

  test("deterministic defaults: UTC, en-US, light, reduced motion, service workers blocked", () => {
    const action = UiActionSchema.parse({ steps: [{ action: "goto", url: "/" }] });
    const { options, session } = buildContextOptions(action, profile, null, {}, "131.0");
    expect(options).toMatchObject({
      viewport: { width: 1280, height: 800 },
      deviceScaleFactor: 1,
      isMobile: false,
      hasTouch: false,
      locale: "en-US",
      timezoneId: "UTC",
      colorScheme: "light",
      reducedMotion: "reduce",
      forcedColors: "none",
      serviceWorkers: "block",
      acceptDownloads: false,
      ignoreHTTPSErrors: false,
      permissions: [],
    });
    expect(options.extraHTTPHeaders).toBeUndefined();
    expect(session).toMatchObject({ browser: "chromium", browser_version: "131.0", service_workers: "block" });
  });

  test("device descriptor supplies UA/scale/touch but the UiAction viewport wins", () => {
    const action = UiActionSchema.parse({ viewport: [390, 844], steps: [{ action: "goto", url: "/" }] });
    const p = BrowserProfileSchema.parse({ device: "Pixel 7" });
    const { options, session } = buildContextOptions(
      action,
      p,
      null,
      { "Pixel 7": { userAgent: "UA", deviceScaleFactor: 2.625, isMobile: true, hasTouch: true, viewport: { width: 1, height: 1 } } },
      null,
    );
    expect(options.viewport).toEqual({ width: 390, height: 844 });
    expect(options).toMatchObject({ userAgent: "UA", deviceScaleFactor: 2.625, isMobile: true, hasTouch: true });
    expect(session.device).toBe("Pixel 7");
  });

  test("firefox never claims mobile emulation", () => {
    const action = UiActionSchema.parse({ browser: "firefox", steps: [{ action: "goto", url: "/" }] });
    const p = BrowserProfileSchema.parse({ is_mobile: true });
    const { options, notes, session } = buildContextOptions(action, p, null, {}, null);
    expect(options.isMobile).toBe(false);
    expect(session.is_mobile).toBe(false);
    expect(notes.join(" ")).toContain("not supported by Firefox");
  });

  test("unknown device is reported, not guessed", () => {
    const action = UiActionSchema.parse({ steps: [{ action: "goto", url: "/" }] });
    const { notes, session } = buildContextOptions(action, BrowserProfileSchema.parse({ device: "Nokia 3310" }), null, {}, null);
    expect(notes[0]).toContain("unknown device");
    expect(session.device).toBeNull();
  });

  test("actor credentials become context headers/http credentials", () => {
    const action = UiActionSchema.parse({ actor: "buyer", steps: [{ action: "goto", url: "/" }] });
    const { options } = buildContextOptions(
      action,
      profile,
      { extra_http_headers: { "X-Test-Actor": "buyer" }, http_credentials: { username: "u", password: "p" } },
      {},
      null,
    );
    expect(options.extraHTTPHeaders).toEqual({ "X-Test-Actor": "buyer" });
    expect(options.httpCredentials).toEqual({ username: "u", password: "p" });
  });

  test("session key separates browser, viewport and actor", () => {
    const a = UiActionSchema.parse({ steps: [{ action: "goto", url: "/" }] });
    const b = UiActionSchema.parse({ browser: "webkit", steps: [{ action: "goto", url: "/" }] });
    const c = UiActionSchema.parse({ actor: "x", steps: [{ action: "goto", url: "/" }] });
    expect(new Set([sessionKey(a), sessionKey(b), sessionKey(c)]).size).toBe(3);
  });

  test("chromium launch flags avoid /dev/shm and always run headless", () => {
    expect(launchOptionsFor("chromium").args).toContain("--disable-dev-shm-usage");
    expect(launchOptionsFor("firefox").headless).toBe(true);
  });
});
