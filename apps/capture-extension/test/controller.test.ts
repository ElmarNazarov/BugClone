// SPDX-License-Identifier: Apache-2.0
import { describe, expect, it } from "vitest";
import { CaptureController, SESSION_PREFIX, type Platform, type Rect, type SenderInfo } from "../src/background/controller.js";
import type { ContentCommand } from "../src/shared/messages.js";
import type { CaptureSession } from "../src/shared/types.js";
import { ORIGIN, T0, clickItem } from "./helpers.js";

const PNG = "data:image/png;base64,iVBORw0KGgo=";

class FakePlatform implements Platform {
  store = new Map<string, unknown>();
  granted = new Set<string>([ORIGIN]);
  settings: Record<string, unknown> = {};
  clock = T0;
  ids = 0;
  log: string[] = [];
  sent: { tabId: number; msg: ContentCommand }[] = [];
  tabs = new Map<number, { url: string | null; active: boolean; windowId: number }>([[7, { url: `${ORIGIN}/start`, active: true, windowId: 1 }]]);
  rects: Rect[] = [{ x: 1, y: 2, width: 30, height: 10 }];
  injectFails = false;
  domHtml = "<!DOCTYPE html><html><body>[masked]</body></html>";
  userAgent = "Mozilla/5.0 Chrome/143.0.0.0 Safari/537.36";

  async sessionGet(key: string) {
    // structured clone, like the real storage
    const v = this.store.get(key);
    return v === undefined ? undefined : structuredClone(v);
  }
  async sessionSet(key: string, value: unknown) {
    this.store.set(key, structuredClone(value));
  }
  async sessionRemove(key: string) {
    this.store.delete(key);
  }
  async sessionKeys() {
    return [...this.store.keys()];
  }
  async loadSettings() {
    return this.settings;
  }
  async hasOriginPermission(origin: string) {
    return this.granted.has(origin);
  }
  async injectContent(tabId: number) {
    if (this.injectFails) throw new Error("Cannot access contents of the page");
    this.log.push(`content:${tabId}`);
  }
  async injectHook(tabId: number, nonce: string, allowlist: string[], shape: boolean, enabled: boolean) {
    this.log.push(`hook:${tabId}:${nonce.length}:${allowlist.join(",")}:${shape}:${enabled}`);
  }
  async sendToTab<T>(tabId: number, msg: ContentCommand): Promise<T> {
    this.sent.push({ tabId, msg });
    if (msg.type === "content/sensitive-rects") return { ok: true, rects: this.rects, viewport: { width: 800, height: 600 } } as T;
    if (msg.type === "content/dom-snapshot") return { ok: true, html: this.domHtml, truncated: false, redactions: { email: 2 } } as T;
    return { ok: true } as T;
  }
  async getTab(tabId: number) {
    const t = this.tabs.get(tabId);
    return t ? { id: tabId, ...t } : null;
  }
  async captureVisibleTab() {
    this.log.push("capture");
    return PNG;
  }
  async maskPng(dataUrl: string, rects: Rect[]) {
    this.log.push(`mask:${rects.length}`);
    return new Uint8Array([0x89, 0x50, 0x4e, 0x47, rects.length]);
  }
  async setBadge(tabId: number, text: string) {
    this.log.push(`badge:${tabId}:${text}`);
  }
  now() {
    return this.clock;
  }
  randomId() {
    this.ids += 1;
    return `00000000-0000-4000-8000-${String(this.ids).padStart(12, "0")}`;
  }
}

const page: SenderInfo = { tabId: null, frameId: null, url: "chrome-extension://id/popup.html", extensionPage: true };
const content = (url = `${ORIGIN}/start`, frameId = 0, tabId = 7): SenderInfo => ({ tabId, frameId, url, extensionPage: false });

async function started(p = new FakePlatform()) {
  const c = new CaptureController(p);
  const r = await c.handle({ type: "session/start", tab_id: 7, window_id: 1, url: `${ORIGIN}/start?token=x` }, page);
  expect(r.ok).toBe(true);
  return { c, p, s: (r as { session: CaptureSession }).session };
}

describe("FP-08 explicit opt-in recording per tab and origin", () => {
  it("[FR-06] [FP-08] starts only with the origin permission and injects content before the hook", async () => {
    const p = new FakePlatform();
    p.granted.clear();
    const c = new CaptureController(p);
    const denied = await c.handle({ type: "session/start", tab_id: 7, window_id: 1, url: `${ORIGIN}/x` }, page);
    expect(denied).toMatchObject({ ok: false });
    expect(p.store.size).toBe(0);
    expect(p.log).toEqual([]);

    p.granted.add(ORIGIN);
    const ok = await c.handle({ type: "session/start", tab_id: 7, window_id: 1, url: `${ORIGIN}/x` }, page);
    expect(ok.ok).toBe(true);
    expect(p.log).toEqual(["content:7", `hook:7:32:${ORIGIN}:false:true`, "badge:7:REC"]);
    const configure = p.sent.find((m) => m.msg.type === "content/configure")!.msg;
    expect(configure).toMatchObject({ type: "content/configure", allowlist: [ORIGIN], state: "recording" });
    const s = p.store.get(`${SESSION_PREFIX}7`) as CaptureSession;
    expect(s.origin_allowlist).toEqual([ORIGIN]);
    expect(s.browser).toBe("Chrome/143");
    expect(JSON.stringify(s)).not.toContain("nonce");
  });

  it("refuses non-http pages and restricted tabs without leaving state behind", async () => {
    const p = new FakePlatform();
    const c = new CaptureController(p);
    expect(await c.handle({ type: "session/start", tab_id: 7, window_id: 1, url: "chrome://settings" }, page)).toMatchObject({ ok: false });
    p.injectFails = true;
    expect(await c.handle({ type: "session/start", tab_id: 7, window_id: 1, url: `${ORIGIN}/` }, page)).toMatchObject({
      ok: false,
      error: expect.stringMatching(/could not be started/),
    });
    expect(p.store.size).toBe(0);
  });

  it("accepts session commands only from the extension's own pages", async () => {
    const { c } = await started();
    for (const type of ["session/stop", "session/discard", "session/get"] as const) {
      expect(await c.handle({ type, tab_id: 7 }, content())).toEqual({ ok: false, error: "rejected sender" });
    }
  });

  it("pauses, resumes and stops; a stopped capture must be exported or discarded first", async () => {
    const { c, p } = await started();
    expect((await c.handle({ type: "session/pause", tab_id: 7 }, page)).ok).toBe(true);
    expect(p.sent.at(-1)!.msg).toEqual({ type: "content/state", state: "paused" });
    expect(p.log.at(-1)).toBe("badge:7:PAU");
    expect((await c.handle({ type: "session/resume", tab_id: 7 }, page)).ok).toBe(true);
    expect((await c.handle({ type: "session/stop", tab_id: 7 }, page)).ok).toBe(true);
    expect(p.sent.at(-1)!.msg).toEqual({ type: "content/state", state: "stopped" });
    expect(await c.handle({ type: "session/resume", tab_id: 7 }, page)).toMatchObject({ ok: false });
    expect(await c.handle({ type: "session/start", tab_id: 7, window_id: 1, url: `${ORIGIN}/` }, page)).toMatchObject({
      ok: false,
      error: expect.stringMatching(/export or discard/),
    });
    expect((await c.handle({ type: "session/discard", tab_id: 7 }, page)).ok).toBe(true);
    expect(p.store.size).toBe(0);
  });

  it("lets the in-page Stop button stop only the matching session", async () => {
    const { c, s } = await started();
    expect(await c.handle({ type: "capture/stop-from-page", session_id: "other" }, content())).toMatchObject({ ok: false });
    expect((await c.handle({ type: "capture/stop-from-page", session_id: s.session_id }, content())).ok).toBe(true);
    expect(((await c.get(7)) as { session: CaptureSession }).session.state).toBe("stopped");
  });
});

describe("FT-07 scope enforcement for content traffic", () => {
  it("stores items from the recorded tab's top frame on an allowlisted origin", async () => {
    const { c, p, s } = await started();
    const r = await c.handle({ type: "capture/items", session_id: s.session_id, items: [clickItem()], redactions: { email: 1 } }, content());
    expect(r.ok).toBe(true);
    const stored = p.store.get(`${SESSION_PREFIX}7`) as CaptureSession;
    expect(stored.events).toHaveLength(1);
    expect(stored.redactions).toEqual({ email: 1 });
  });

  it("[FT-07] rejects items from other origins, subframes, other tabs and stale sessions", async () => {
    const { c, p, s } = await started();
    const items = [clickItem()];
    expect(await c.handle({ type: "capture/items", session_id: s.session_id, items, redactions: {} }, content("https://evil.other.test/"))).toMatchObject({
      ok: false,
      error: "origin_not_allowlisted",
    });
    expect((await c.handle({ type: "capture/items", session_id: s.session_id, items, redactions: {} }, content(`${ORIGIN}/`, 3))).ok).toBe(false);
    expect((await c.handle({ type: "capture/items", session_id: s.session_id, items, redactions: {} }, content(`${ORIGIN}/`, 0, 8))).ok).toBe(false);
    expect((await c.handle({ type: "capture/items", session_id: "stale", items, redactions: {} }, content())).ok).toBe(false);
    const stored = p.store.get(`${SESSION_PREFIX}7`) as CaptureSession;
    expect(stored.events).toHaveLength(0);
    expect(stored.dropped.out_of_scope).toBe(1);
  });

  it("re-attaches after navigation within the allowlist and only notes departures", async () => {
    const { c, p } = await started();
    p.log = [];
    await c.tabLoaded(7, `${ORIGIN}/next`);
    expect(p.log.slice(0, 2)).toEqual(["content:7", `hook:7:32:${ORIGIN}:false:true`]);
    p.log = [];
    await c.tabLoaded(7, "https://bank.other.test/account");
    await c.tabLoaded(7, "https://bank.other.test/account/2");
    expect(p.log.filter((l) => l.startsWith("content") || l.startsWith("hook"))).toEqual([]);
    const s = p.store.get(`${SESSION_PREFIX}7`) as CaptureSession;
    const outside = s.events.filter((e) => e.url_pattern === "[outside origin allowlist]");
    expect(outside).toHaveLength(1);
    expect(JSON.stringify(s)).not.toContain("bank.other.test");
  });

  it("does not inject into a paused capture's new page as recording", async () => {
    const { c, p } = await started();
    await c.handle({ type: "session/pause", tab_id: 7 }, page);
    p.log = [];
    p.sent = [];
    await c.tabLoaded(7, `${ORIGIN}/next`);
    expect(p.log).toContain(`hook:7:32:${ORIGIN}:false:false`);
    expect(p.sent.find((m) => m.msg.type === "content/configure")!.msg).toMatchObject({ state: "paused" });
  });
});

describe("FP-08 TH-05 screenshots and DOM snapshots", () => {
  it("hides the indicator, captures, masks form regions and stores a hash-referenced artifact", async () => {
    const { c, p } = await started();
    p.log = [];
    const r = await c.handle({ type: "session/screenshot", tab_id: 7, window_id: 1 }, page);
    expect(r.ok).toBe(true);
    expect(p.sent.map((m) => m.msg.type).slice(-3)).toEqual(["content/sensitive-rects", "content/indicator", "content/indicator"]);
    expect(p.sent.at(-2)!.msg).toEqual({ type: "content/indicator", visible: false });
    expect(p.sent.at(-1)!.msg).toEqual({ type: "content/indicator", visible: true });
    expect(p.log).toEqual(["capture", "mask:1"]);
    const s = (r as { session: CaptureSession }).session;
    const a = s.artifacts[0]!;
    expect(a).toMatchObject({ kind: "screenshot", name: "screenshot-1.png", media_type: "image/png", bytes: 5 });
    expect(a.sha256).toMatch(/^[0-9a-f]{64}$/);
    expect(s.events.at(-1)).toMatchObject({ type: "screenshot", artifact_refs: [`sha256:${a.sha256}`] });
    expect(s.redactions.screenshot_input_region).toBe(1);
  });

  it("refuses screenshots of background tabs or pages outside the allowlist", async () => {
    const { c, p } = await started();
    p.tabs.set(7, { url: `${ORIGIN}/x`, active: false, windowId: 1 });
    expect(await c.handle({ type: "session/screenshot", tab_id: 7, window_id: 1 }, page)).toMatchObject({ ok: false });
    p.tabs.set(7, { url: "https://bank.other.test/", active: true, windowId: 1 });
    expect(await c.handle({ type: "session/screenshot", tab_id: 7, window_id: 1 }, page)).toMatchObject({ ok: false });
    expect(p.log).not.toContain("capture");
  });

  it("stores masked DOM snapshots and their redaction counts", async () => {
    const { c } = await started();
    const r = await c.handle({ type: "session/dom-snapshot", tab_id: 7 }, page);
    const s = (r as { session: CaptureSession }).session;
    expect(s.artifacts[0]).toMatchObject({ kind: "dom_snapshot", name: "dom-snapshot-1.html", media_type: "text/html" });
    expect(s.redactions.email).toBe(2);
    expect(s.events.at(-1)!.type).toBe("marker");
  });

  it("adds bug-moment markers", async () => {
    const { c, p } = await started();
    p.clock += 2500;
    const r = await c.handle({ type: "session/marker", tab_id: 7 }, page);
    expect((r as { session: CaptureSession }).session.events.at(-1)).toMatchObject({ type: "marker", relative_ms: 2500, artifact_refs: [] });
  });
});

describe("FP-08 automatic expiration and cleanup", () => {
  it("purges expired buffers on sweep and on access", async () => {
    const { c, p } = await started();
    p.clock += 60 * 60_000 + 1;
    expect(await c.sweep()).toBe(1);
    expect(p.store.size).toBe(0);
    expect(p.sent.at(-1)!.msg).toEqual({ type: "content/state", state: "stopped" });

    const again = await started(p);
    p.clock += 61 * 60_000;
    expect(await again.c.handle({ type: "session/get", tab_id: 7 }, page)).toEqual({ ok: true, session: null });
    expect(p.store.size).toBe(0);
  });

  it("uses the configured TTL and discards the buffer when the tab closes", async () => {
    const p = new FakePlatform();
    p.settings = { session_ttl_minutes: 5 };
    const { c } = await started(p);
    expect((p.store.get(`${SESSION_PREFIX}7`) as CaptureSession).ttl_ms).toBe(5 * 60_000);
    await c.tabRemoved(7);
    expect(p.store.size).toBe(0);
  });

  it("lists live sessions and drops corrupt entries", async () => {
    const { c, p } = await started();
    p.store.set(`${SESSION_PREFIX}99`, { bogus: true });
    await c.sweep();
    expect(p.store.has(`${SESSION_PREFIX}99`)).toBe(false);
    const r = await c.handle({ type: "session/list" }, page);
    expect((r as { sessions: CaptureSession[] }).sessions).toHaveLength(1);
  });
});
