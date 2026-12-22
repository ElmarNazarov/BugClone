// SPDX-License-Identifier: Apache-2.0
import { afterEach, beforeAll, beforeEach, describe, expect, it, vi } from "vitest";
import { pageHook } from "../src/content/page-hook.js";

interface Posted {
  source: string;
  nonce: string;
  payload: { type: string; data: Record<string, unknown> };
}

const APP = "http://app.test";
let posted: Posted[] = [];
const consoleSeen: unknown[][] = [];
const fetchCalls: string[] = [];

type HookState = { nonce: string; enabled: boolean; shape: boolean };
const hookState = (): HookState => (window as unknown as Record<string, HookState>).__bugcloneCaptureHookState!;

beforeAll(() => {
  // page-owned functions the hook wraps (no real network access in tests)
  console.error = (...args: unknown[]) => {
    consoleSeen.push(args);
  };
  window.fetch = (async (input: RequestInfo | URL) => {
    const url = String(input);
    fetchCalls.push(url);
    if (url.includes("/fail")) throw new TypeError("Failed to fetch");
    return new Response(JSON.stringify({ id: 7, email: "alice@example.com", tags: ["vip"] }), {
      status: 404,
      headers: { "content-type": "application/json" },
    });
  }) as typeof fetch;
  pageHook("nonce-1", [APP], true, true);
});

beforeEach(() => {
  posted = [];
  vi.spyOn(window, "postMessage").mockImplementation((msg: unknown) => {
    const m = msg as Posted;
    if (m?.source === "bugclone-capture-hook") posted.push(m);
  });
});

afterEach(() => {
  vi.restoreAllMocks();
});

const settle = () => new Promise((r) => setTimeout(r, 20));

describe("FR-06 FT-07 main-world page hook", () => {
  it("reports console errors with the session nonce and keeps console.error working", () => {
    console.error(new TypeError("boom"), "for", { id: 1 });
    expect(consoleSeen).toHaveLength(1);
    const msg = posted.find((p) => p.payload.type === "console")!;
    expect(msg.nonce).toBe("nonce-1");
    expect(msg.payload.data).toMatchObject({ kind: "console", error_class: "TypeError" });
    expect(String(msg.payload.data.message)).toContain("TypeError: boom");
  });

  it("[FR-06] summarizes fetch calls (method, URL, status, timing) without headers or bodies", async () => {
    const res = await window.fetch(`${APP}/api/items?token=s3cr3t`, { method: "post", body: "secret-body", headers: { Authorization: "Bearer x" } });
    expect(res.status).toBe(404); // the page still gets its response
    await settle();
    const net = posted.filter((p) => p.payload.type === "network").at(-1)!;
    expect(net.payload.data).toMatchObject({ kind: "fetch", method: "POST", url: `${APP}/api/items?token=s3cr3t`, status: 404, initiator: "fetch" });
    expect(typeof net.payload.data.duration_ms).toBe("number");
    // opt-in JSON shape: keys and types only
    expect(net.payload.data.response_shape).toEqual({ id: "number", email: "string", tags: ["string"] });
    const serialized = JSON.stringify(net);
    expect(serialized).not.toContain("secret-body");
    expect(serialized).not.toContain("Bearer");
    expect(serialized).not.toContain("alice@example.com");
  });

  it("[FT-07] never computes shapes for other origins and reports failed requests", async () => {
    await window.fetch("http://other.test/api/x");
    await window.fetch(`${APP}/fail`).catch(() => undefined);
    await settle();
    const nets = posted.filter((p) => p.payload.type === "network");
    expect(nets[0]!.payload.data.response_shape).toBeNull();
    expect(nets[1]!.payload.data).toMatchObject({ status: null, error: "TypeError" });
  });

  it("updates nonce and state on re-injection instead of wrapping twice", () => {
    pageHook("nonce-2", [APP], false, true);
    console.error("again");
    expect(consoleSeen).toHaveLength(2); // one call per console.error, not two
    expect(posted.filter((p) => p.payload.type === "console").map((p) => p.nonce)).toEqual(["nonce-2"]);
    pageHook("nonce-2", [APP], false, false);
    posted = [];
    console.error("while paused");
    expect(posted).toEqual([]);
    expect(hookState().enabled).toBe(false);
  });

  it("is enabled/disabled only by messages carrying the current nonce", () => {
    const send = (nonce: string, cmd: string) =>
      window.dispatchEvent(new MessageEvent("message", { data: { source: "bugclone-capture-content", nonce, cmd }, source: window }));
    send("wrong", "enable");
    expect(hookState().enabled).toBe(false);
    send("nonce-2", "enable");
    expect(hookState().enabled).toBe(true);
    send("nonce-2", "disable");
    expect(hookState().enabled).toBe(false);
  });
});
