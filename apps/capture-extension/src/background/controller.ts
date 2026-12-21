// SPDX-License-Identifier: Apache-2.0
/**
 * Background capture controller. All browser APIs are behind {@link Platform} so the state
 * handling is unit-testable without a browser. Sessions live in `storage.session` (memory only)
 * under `bc_session_<tabId>`; every mutation is serialized through one queue.
 */
import {
  addArtifact,
  addMarker,
  addRedactions,
  appendItems,
  canAddArtifact,
  createSession,
  isExpired,
  originOf,
  transition,
} from "../shared/session.js";
import { browserLabel, bytesToBase64, sha256Hex } from "../shared/bundle.js";
import type { BackgroundRequest, BackgroundResponse, CaptureItem, ContentCommand } from "../shared/messages.js";
import { DEFAULT_SETTINGS, type CaptureSession, type Settings, type StoredArtifact } from "../shared/types.js";

export interface Rect {
  x: number;
  y: number;
  width: number;
  height: number;
}

export interface Platform {
  sessionGet(key: string): Promise<unknown>;
  sessionSet(key: string, value: unknown): Promise<void>;
  sessionRemove(key: string): Promise<void>;
  sessionKeys(): Promise<string[]>;
  loadSettings(): Promise<Partial<Settings>>;
  hasOriginPermission(origin: string): Promise<boolean>;
  /** Inject the content script (isolated world) into the top frame. */
  injectContent(tabId: number): Promise<void>;
  /** Inject the page hook (main world) into the top frame, after the content script is configured. */
  injectHook(tabId: number, nonce: string, allowlist: string[], captureShape: boolean, enabled: boolean): Promise<void>;
  sendToTab<T = unknown>(tabId: number, msg: ContentCommand): Promise<T>;
  getTab(tabId: number): Promise<{ id: number; url: string | null; active: boolean; windowId: number } | null>;
  captureVisibleTab(windowId: number): Promise<string>;
  maskPng(dataUrl: string, rects: Rect[], viewport: { width: number; height: number }): Promise<Uint8Array>;
  setBadge(tabId: number, text: string, color: string): Promise<void>;
  now(): number;
  randomId(): string;
  userAgent: string;
}

export const SESSION_PREFIX = "bc_session_";
const key = (tabId: number) => `${SESSION_PREFIX}${tabId}`;

function isSession(v: unknown): v is CaptureSession {
  return typeof v === "object" && v !== null && typeof (v as CaptureSession).session_id === "string";
}

export interface SenderInfo {
  tabId: number | null;
  frameId: number | null;
  url: string | null;
  /** True when the sender is one of this extension's own pages (popup, preview, options). */
  extensionPage: boolean;
}

export class CaptureController {
  private queue: Promise<unknown> = Promise.resolve();
  /** Per-session nonce shared with the page hook (not persisted with captured data). */
  private nonces = new Map<string, string>();
  /** Tabs where an "outside allowlist" marker was already added for the current page. */
  private outsideNoted = new Set<number>();

  constructor(private readonly p: Platform) {}

  private serial<T>(fn: () => Promise<T>): Promise<T> {
    const run = this.queue.then(fn, fn);
    this.queue = run.catch(() => undefined);
    return run;
  }

  private async load(tabId: number): Promise<CaptureSession | null> {
    const v = await this.p.sessionGet(key(tabId));
    if (!isSession(v)) return null;
    if (isExpired(v, this.p.now())) {
      await this.purge(tabId, v);
      return null;
    }
    return v;
  }

  private async save(s: CaptureSession): Promise<void> {
    await this.p.sessionSet(key(s.tab_id), s);
  }

  private async purge(tabId: number, s: CaptureSession | null): Promise<void> {
    await this.p.sessionRemove(key(tabId));
    if (s) this.nonces.delete(s.session_id);
    this.outsideNoted.delete(tabId);
    await this.p.setBadge(tabId, "", "#000000").catch(() => undefined);
    await this.p.sendToTab(tabId, { type: "content/state", state: "stopped" }).catch(() => undefined);
  }

  private async badge(s: CaptureSession): Promise<void> {
    const [text, color] =
      s.state === "recording" ? ["REC", "#b71c1c"] : s.state === "paused" ? ["PAU", "#5d4037"] : ["", "#000000"];
    await this.p.setBadge(s.tab_id, text, color).catch(() => undefined);
  }

  private nonceFor(s: CaptureSession): string {
    let n = this.nonces.get(s.session_id);
    if (!n) {
      n = this.p.randomId().replace(/-/g, "");
      this.nonces.set(s.session_id, n);
    }
    return n;
  }

  /** Inject and configure the recorder in the tab's current top-level document. */
  private async attach(s: CaptureSession): Promise<void> {
    const nonce = this.nonceFor(s);
    // content first (so it knows the nonce), then the hook (whose first messages it must accept)
    await this.p.injectContent(s.tab_id);
    await this.p.sendToTab(s.tab_id, {
      type: "content/configure",
      session_id: s.session_id,
      nonce,
      started_epoch_ms: s.started_epoch_ms,
      allowlist: s.origin_allowlist,
      state: s.state === "paused" ? "paused" : "recording",
    });
    await this.p.injectHook(s.tab_id, nonce, s.origin_allowlist, s.capture_json_shape, s.state === "recording");
  }

  async settings(): Promise<Settings> {
    return { ...DEFAULT_SETTINGS, ...(await this.p.loadSettings()) };
  }

  // ------------------------------------------------------------------ user actions (extension pages)

  start(tabId: number, url: string): Promise<BackgroundResponse> {
    return this.serial(async () => {
      const origin = originOf(url);
      if (!origin) return { ok: false, error: "only http(s) pages can be recorded" };
      const existing = await this.load(tabId);
      if (existing && existing.state !== "stopped") return { ok: true, session: existing, detail: "already recording" };
      if (existing) return { ok: false, error: "export or discard the previous capture of this tab first" };
      if (!(await this.p.hasOriginPermission(origin))) {
        return { ok: false, error: `access to ${origin} was not granted; click Start again and allow access` };
      }
      const cfg = await this.settings();
      const s = createSession({
        sessionId: this.p.randomId(),
        tabId,
        origin,
        now: this.p.now(),
        ttlMs: cfg.session_ttl_minutes * 60_000,
        browser: browserLabel(this.p.userAgent),
        captureJsonShape: cfg.capture_json_shape,
      });
      await this.save(s);
      try {
        await this.attach(s);
      } catch {
        await this.purge(tabId, s);
        return { ok: false, error: "the recorder could not be started in this tab (restricted page?)" };
      }
      await this.badge(s);
      return { ok: true, session: s };
    });
  }

  setState(tabId: number, to: "recording" | "paused" | "stopped"): Promise<BackgroundResponse> {
    return this.serial(async () => {
      const s = await this.load(tabId);
      if (!s) return { ok: false, error: "no capture in this tab" };
      if (!transition(s, to, this.p.now())) return { ok: false, error: `cannot change from ${s.state} to ${to}` };
      await this.save(s);
      if (to === "stopped") this.nonces.delete(s.session_id);
      await this.p.sendToTab(tabId, { type: "content/state", state: to }).catch(() => undefined);
      await this.badge(s);
      return { ok: true, session: s };
    });
  }

  discard(tabId: number): Promise<BackgroundResponse> {
    return this.serial(async () => {
      const v = await this.p.sessionGet(key(tabId));
      await this.purge(tabId, isSession(v) ? v : null);
      return { ok: true, session: null };
    });
  }

  marker(tabId: number): Promise<BackgroundResponse> {
    return this.serial(async () => {
      const s = await this.load(tabId);
      if (!s || s.state === "stopped") return { ok: false, error: "no active capture in this tab" };
      addMarker(s, this.p.now(), "marker");
      await this.save(s);
      return { ok: true, session: s };
    });
  }

  get(tabId: number): Promise<BackgroundResponse> {
    return this.serial(async () => ({ ok: true, session: await this.load(tabId) }));
  }

  screenshot(tabId: number): Promise<BackgroundResponse> {
    return this.serial(async () => {
      const s = await this.load(tabId);
      if (!s || s.state === "stopped") return { ok: false, error: "no active capture in this tab" };
      const blocked = canAddArtifact(s, "screenshot", 0);
      if (blocked) return { ok: false, error: blocked };
      const tab = await this.p.getTab(tabId);
      if (!tab || !tab.active) return { ok: false, error: "the recorded tab must be the visible tab" };
      const origin = originOf(tab.url);
      if (!origin || !s.origin_allowlist.includes(origin)) {
        return { ok: false, error: "the tab is on a page outside the capture's origin allowlist" };
      }
      let dataUrl: string;
      let rects: Rect[] = [];
      let viewport = { width: 0, height: 0 };
      try {
        const r = await this.p.sendToTab<{ ok: boolean; rects: Rect[]; viewport: { width: number; height: number } }>(tabId, {
          type: "content/sensitive-rects",
        });
        rects = Array.isArray(r?.rects) ? r.rects.slice(0, 500) : [];
        viewport = r?.viewport ?? viewport;
      } catch {
        return { ok: false, error: "the page is not responding; reload it and try again" };
      }
      await this.p.sendToTab(tabId, { type: "content/indicator", visible: false }).catch(() => undefined);
      try {
        dataUrl = await this.p.captureVisibleTab(tab.windowId);
      } catch {
        return { ok: false, error: "the browser refused the screenshot; open the popup from the toolbar and retry" };
      } finally {
        await this.p.sendToTab(tabId, { type: "content/indicator", visible: true }).catch(() => undefined);
      }
      const png = await this.p.maskPng(dataUrl, rects, viewport);
      const sha = await sha256Hex(png);
      const b64 = bytesToBase64(png);
      const no = s.artifacts.filter((a) => a.kind === "screenshot").length + 1;
      const artifact: StoredArtifact = {
        id: this.p.randomId(),
        kind: "screenshot",
        name: `screenshot-${no}.png`,
        media_type: "image/png",
        sha256: sha,
        bytes: png.byteLength,
        data_base64: b64,
        relative_ms: Math.max(0, this.p.now() - s.started_epoch_ms),
        notes: rects.length ? [`${rects.length} form field region(s) blacked out automatically`] : [],
      };
      const err = addArtifact(s, artifact, this.p.now());
      if (err) return { ok: false, error: err };
      if (rects.length) addRedactions(s, { screenshot_input_region: rects.length });
      await this.save(s);
      return { ok: true, session: s };
    });
  }

  domSnapshot(tabId: number): Promise<BackgroundResponse> {
    return this.serial(async () => {
      const s = await this.load(tabId);
      if (!s || s.state === "stopped") return { ok: false, error: "no active capture in this tab" };
      const blocked = canAddArtifact(s, "dom_snapshot", 0);
      if (blocked) return { ok: false, error: blocked };
      const tab = await this.p.getTab(tabId);
      const origin = originOf(tab?.url);
      if (!origin || !s.origin_allowlist.includes(origin)) {
        return { ok: false, error: "the tab is on a page outside the capture's origin allowlist" };
      }
      let r: { ok: boolean; html: string; truncated: boolean; redactions: Record<string, number> };
      try {
        r = await this.p.sendToTab(tabId, { type: "content/dom-snapshot" });
      } catch {
        return { ok: false, error: "the page is not responding; reload it and try again" };
      }
      if (!r || typeof r.html !== "string") return { ok: false, error: "the page returned no snapshot" };
      const bytes = new TextEncoder().encode(r.html);
      const no = s.artifacts.filter((a) => a.kind === "dom_snapshot").length + 1;
      const artifact: StoredArtifact = {
        id: this.p.randomId(),
        kind: "dom_snapshot",
        name: `dom-snapshot-${no}.html`,
        media_type: "text/html",
        sha256: await sha256Hex(bytes),
        bytes: bytes.byteLength,
        data_base64: bytesToBase64(bytes),
        relative_ms: Math.max(0, this.p.now() - s.started_epoch_ms),
        notes: r.truncated ? ["snapshot truncated at the size limit"] : [],
      };
      const err = addArtifact(s, artifact, this.p.now());
      if (err) return { ok: false, error: err };
      addRedactions(s, r.redactions ?? {});
      await this.save(s);
      return { ok: true, session: s };
    });
  }

  // ------------------------------------------------------------------ content script traffic

  items(sender: SenderInfo, sessionId: string, items: CaptureItem[], redactions: Record<string, number>): Promise<BackgroundResponse> {
    return this.serial(async () => {
      if (sender.tabId === null || sender.frameId !== 0) return { ok: false, error: "rejected sender" };
      const s = await this.load(sender.tabId);
      if (!s || s.session_id !== sessionId) return { ok: false, error: "no matching capture" };
      const result = appendItems(s, Array.isArray(items) ? items : [], originOf(sender.url), this.p.now());
      if (result.reason === null) addRedactions(s, redactions ?? {});
      await this.save(s);
      return { ok: result.reason === null, ...(result.reason ? { error: result.reason } : {}) } as BackgroundResponse;
    });
  }

  stopFromPage(sender: SenderInfo, sessionId: string): Promise<BackgroundResponse> {
    if (sender.tabId === null) return Promise.resolve({ ok: false, error: "rejected sender" });
    const tabId = sender.tabId;
    return this.serial(async (): Promise<boolean> => {
      const s = await this.load(tabId);
      return Boolean(s && s.session_id === sessionId);
    }).then((matches): Promise<BackgroundResponse> | BackgroundResponse =>
      matches ? this.setState(tabId, "stopped") : { ok: false, error: "no matching capture" },
    );
  }

  // ------------------------------------------------------------------ tab lifecycle

  /** Top-level page finished loading: re-attach on allowlisted origins, note departures otherwise. */
  tabLoaded(tabId: number, url: string): Promise<void> {
    return this.serial(async () => {
      const s = await this.load(tabId);
      if (!s || s.state === "stopped") return;
      const origin = originOf(url);
      if (origin && s.origin_allowlist.includes(origin) && (await this.p.hasOriginPermission(origin))) {
        this.outsideNoted.delete(tabId);
        // A failed injection (e.g. the page is an error page) leaves the session waiting for the next load.
        await this.attach(s).catch(() => undefined);
        await this.badge(s);
        return;
      }
      if (!this.outsideNoted.has(tabId)) {
        this.outsideNoted.add(tabId);
        const ev = addMarker(s, this.p.now(), "navigation");
        if (ev) ev.url_pattern = "[outside origin allowlist]";
        await this.save(s);
      }
      await this.badge(s);
    });
  }

  tabRemoved(tabId: number): Promise<void> {
    return this.serial(async () => {
      const v = await this.p.sessionGet(key(tabId));
      if (v !== undefined && v !== null) {
        await this.p.sessionRemove(key(tabId));
        if (isSession(v)) this.nonces.delete(v.session_id);
      }
      this.outsideNoted.delete(tabId);
    });
  }

  /** Purge every expired buffer (alarm sweep + startup). Returns the number of purged sessions. */
  sweep(): Promise<number> {
    return this.serial(async () => {
      let purged = 0;
      for (const k of await this.p.sessionKeys()) {
        if (!k.startsWith(SESSION_PREFIX)) continue;
        const v = await this.p.sessionGet(k);
        const tabId = Number(k.slice(SESSION_PREFIX.length));
        if (!isSession(v)) {
          await this.p.sessionRemove(k);
          continue;
        }
        if (isExpired(v, this.p.now())) {
          await this.purge(tabId, v);
          purged += 1;
        }
      }
      return purged;
    });
  }

  list(): Promise<BackgroundResponse> {
    return this.serial(async () => {
      const sessions: CaptureSession[] = [];
      for (const k of await this.p.sessionKeys()) {
        if (!k.startsWith(SESSION_PREFIX)) continue;
        const s = await this.load(Number(k.slice(SESSION_PREFIX.length)));
        if (s) sessions.push(s);
      }
      return { ok: true, sessions };
    });
  }

  /** Router used by the runtime.onMessage listener. */
  async handle(msg: BackgroundRequest, sender: SenderInfo): Promise<BackgroundResponse> {
    if (!msg || typeof msg !== "object" || typeof msg.type !== "string") return { ok: false, error: "bad message" };
    if (msg.type === "capture/items") return this.items(sender, msg.session_id, msg.items, msg.redactions);
    if (msg.type === "capture/stop-from-page") return this.stopFromPage(sender, msg.session_id);
    // everything else is only accepted from the extension's own pages
    if (!sender.extensionPage) return { ok: false, error: "rejected sender" };
    switch (msg.type) {
      case "session/get":
        return this.get(msg.tab_id);
      case "session/list":
        return this.list();
      case "session/start":
        return this.start(msg.tab_id, msg.url);
      case "session/pause":
        return this.setState(msg.tab_id, "paused");
      case "session/resume":
        return this.setState(msg.tab_id, "recording");
      case "session/stop":
        return this.setState(msg.tab_id, "stopped");
      case "session/discard":
        return this.discard(msg.tab_id);
      case "session/marker":
        return this.marker(msg.tab_id);
      case "session/screenshot":
        return this.screenshot(msg.tab_id);
      case "session/dom-snapshot":
        return this.domSnapshot(msg.tab_id);
      default:
        return { ok: false, error: "unknown message" };
    }
  }
}
