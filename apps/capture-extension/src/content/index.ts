// SPDX-License-Identifier: Apache-2.0
/**
 * Content script (isolated world). Injected on demand into the top frame of the one tab the user
 * is recording - never declared in the manifest. Responsibilities:
 *  - persistent visible recording indicator (with a Stop button that only reacts to real clicks);
 *  - user steps (click / input / submit) with locator candidates and NO input values;
 *  - receiving raw observations from the MAIN-world hook, redacting them here, batching to the
 *    background;
 *  - masked DOM snapshot and sensitive-region rectangles for screenshots on request.
 */
import { api } from "../shared/browser-api.js";
import { navigationDraft, processHookPayload, userStep, type ProcessContext } from "../shared/capture.js";
import { sensitiveRects, serializeDom } from "../shared/dom.js";
import { interactiveTarget } from "../shared/locators.js";
import { CONTENT_SOURCE, HOOK_SOURCE, type CaptureItem, type ContentCommand } from "../shared/messages.js";

interface ContentState {
  sessionId: string | null;
  nonce: string | null;
  startedEpochMs: number;
  allowlist: string[];
  state: "recording" | "paused" | "stopped";
  navigationRecorded: boolean;
}

const GLOBAL_KEY = "__bugcloneCaptureContent";
const INDICATOR_ID = "bugclone-capture-indicator";

(() => {
  const g = window as unknown as Record<string, unknown>;
  if (g[GLOBAL_KEY]) return; // already injected into this document; background reconfigures it
  g[GLOBAL_KEY] = true;

  const st: ContentState = {
    sessionId: null,
    nonce: null,
    startedEpochMs: Date.now(),
    allowlist: [],
    state: "stopped",
    navigationRecorded: false,
  };
  let queue: CaptureItem[] = [];
  let redactions: Record<string, number> = {};
  let flushTimer: number | null = null;

  const count = (kind: string, n = 1): void => {
    redactions[kind] = (redactions[kind] ?? 0) + n;
  };
  const ctx = (): ProcessContext => ({ allowlist: st.allowlist, startedEpochMs: st.startedEpochMs, count, now: Date.now });

  const flush = (): void => {
    flushTimer = null;
    if (!st.sessionId || (queue.length === 0 && Object.keys(redactions).length === 0)) return;
    const items = queue;
    const red = redactions;
    queue = [];
    redactions = {};
    api.runtime
      .sendMessage({ type: "capture/items", session_id: st.sessionId, items, redactions: red })
      .catch(() => undefined);
  };
  const enqueue = (item: CaptureItem | null): void => {
    if (!item || st.state !== "recording") return;
    queue.push(item);
    if (queue.length >= 25) flush();
    else if (flushTimer === null) flushTimer = window.setTimeout(flush, 500);
  };

  // ------------------------------------------------------------------ indicator (closed shadow DOM)
  let indicatorHost: HTMLElement | null = null;
  let indicatorLabel: HTMLElement | null = null;
  const renderIndicator = (): void => {
    if (st.state === "stopped") {
      indicatorHost?.remove();
      indicatorHost = null;
      return;
    }
    if (!indicatorHost) {
      indicatorHost = document.createElement("div");
      indicatorHost.id = INDICATOR_ID;
      indicatorHost.setAttribute("data-bugclone-ui", "");
      const root = indicatorHost.attachShadow({ mode: "closed" });
      const style = document.createElement("style");
      style.textContent = `
        .box{position:fixed;right:12px;bottom:12px;z-index:2147483647;display:flex;gap:8px;align-items:center;
          font:600 12px/1.2 system-ui,sans-serif;color:#fff;background:#b71c1c;border-radius:16px;padding:6px 6px 6px 12px;
          box-shadow:0 2px 8px rgba(0,0,0,.35)}
        .box.paused{background:#5d4037}
        .dot{width:8px;height:8px;border-radius:50%;background:#fff}
        button{font:600 12px system-ui,sans-serif;border:0;border-radius:12px;padding:4px 10px;cursor:pointer;background:#fff;color:#b71c1c}
        button:focus-visible{outline:2px solid #fff;outline-offset:2px}`;
      const box = document.createElement("div");
      box.className = "box";
      box.setAttribute("role", "status");
      box.setAttribute("aria-live", "polite");
      const dot = document.createElement("span");
      dot.className = "dot";
      indicatorLabel = document.createElement("span");
      const stop = document.createElement("button");
      stop.type = "button";
      stop.textContent = "Stop";
      stop.setAttribute("aria-label", "Stop BugClone recording");
      stop.addEventListener("click", (e) => {
        if (!e.isTrusted || !st.sessionId) return; // page scripts cannot drive the recorder
        api.runtime.sendMessage({ type: "capture/stop-from-page", session_id: st.sessionId }).catch(() => undefined);
      });
      box.append(dot, indicatorLabel, stop);
      root.append(style, box);
      (document.body ?? document.documentElement).appendChild(indicatorHost);
      indicatorHost.dataset.box = "1";
      (indicatorHost as unknown as { _box: HTMLElement })._box = box;
    }
    const box = (indicatorHost as unknown as { _box: HTMLElement })._box;
    box.classList.toggle("paused", st.state === "paused");
    if (indicatorLabel) {
      indicatorLabel.textContent = st.state === "paused" ? "BugClone capture paused" : "BugClone is recording this tab";
    }
  };
  const setIndicatorVisible = (visible: boolean): void => {
    if (indicatorHost) indicatorHost.style.display = visible ? "" : "none";
  };
  const isOwnUi = (target: EventTarget | null): boolean =>
    Boolean(indicatorHost && target instanceof Node && indicatorHost.contains(target));

  // ------------------------------------------------------------------ hook bridge
  const tellHook = (cmd: "enable" | "disable"): void => {
    if (!st.nonce) return;
    window.postMessage({ source: CONTENT_SOURCE, nonce: st.nonce, cmd }, window.location.origin === "null" ? "*" : window.location.origin);
  };
  window.addEventListener("message", (event: MessageEvent) => {
    const d = event.data as { source?: string; nonce?: string; payload?: unknown } | null;
    if (event.source !== window || !d || d.source !== HOOK_SOURCE || !st.nonce || d.nonce !== st.nonce) return;
    enqueue(processHookPayload(d.payload, ctx()));
  });

  // ------------------------------------------------------------------ user steps (trusted events only)
  // One input step per field edit burst, stamped with the time of the last edit. Pending bursts are
  // flushed before a click/submit so steps stay in the order the user performed them. The value
  // itself is never read.
  const pendingInputs = new Map<Element, { timer: number; at: number }>();
  const flushInput = (el: Element): void => {
    const p = pendingInputs.get(el);
    if (!p) return;
    window.clearTimeout(p.timer);
    pendingInputs.delete(el);
    enqueue(userStep("input", el, location.href, { ...ctx(), now: () => p.at }));
  };
  const flushAllInputs = (): void => {
    for (const el of [...pendingInputs.keys()]) flushInput(el);
  };
  document.addEventListener(
    "click",
    (e) => {
      if (!e.isTrusted || st.state !== "recording" || isOwnUi(e.target)) return;
      flushAllInputs();
      const el = interactiveTarget(e.target);
      if (el) enqueue(userStep("click", el, location.href, ctx()));
    },
    true,
  );
  const onInput = (e: Event): void => {
    if (!e.isTrusted || st.state !== "recording" || isOwnUi(e.target)) return;
    const el = e.target as Element | null;
    if (!el || !el.tagName) return;
    const prev = pendingInputs.get(el);
    if (prev) window.clearTimeout(prev.timer);
    pendingInputs.set(el, { timer: window.setTimeout(() => flushInput(el), 700), at: Date.now() });
  };
  document.addEventListener("input", onInput, true);
  document.addEventListener(
    "change",
    (e) => {
      const el = e.target as Element | null;
      if (!el || !/^(SELECT|INPUT)$/.test(el.tagName)) return;
      const type = (el.getAttribute("type") ?? "").toLowerCase();
      if (el.tagName === "SELECT" || type === "checkbox" || type === "radio" || type === "file") onInput(e);
    },
    true,
  );
  document.addEventListener(
    "submit",
    (e) => {
      if (!e.isTrusted || st.state !== "recording") return;
      flushAllInputs();
      const form = e.target as Element | null;
      if (form) enqueue(userStep("submit", form, location.href, ctx()));
    },
    true,
  );
  window.addEventListener("popstate", () => enqueue({ kind: "event", event: navigationDraft(location.href, ctx()) }));
  window.addEventListener("hashchange", () => enqueue({ kind: "event", event: navigationDraft(location.href, ctx()) }));
  window.addEventListener("pagehide", () => {
    flushAllInputs();
    flush();
  });

  // ------------------------------------------------------------------ commands from the background
  api.runtime.onMessage.addListener((msg: ContentCommand, _sender, sendResponse) => {
    switch (msg?.type) {
      case "content/configure": {
        st.sessionId = msg.session_id;
        st.nonce = msg.nonce;
        st.startedEpochMs = msg.started_epoch_ms;
        st.allowlist = msg.allowlist;
        st.state = msg.state;
        tellHook(st.state === "recording" ? "enable" : "disable");
        renderIndicator();
        if (!st.navigationRecorded && st.state === "recording") {
          st.navigationRecorded = true;
          enqueue({ kind: "event", event: navigationDraft(location.href, ctx()) });
        }
        sendResponse({ ok: true });
        return false;
      }
      case "content/state": {
        if (st.state !== "recording") flushAllInputs();
        st.state = msg.state;
        tellHook(st.state === "recording" ? "enable" : "disable");
        if (st.state !== "recording") flush();
        renderIndicator();
        sendResponse({ ok: true });
        return false;
      }
      case "content/dom-snapshot": {
        const red: Record<string, number> = {};
        const snap = serializeDom(document, {
          allowlist: st.allowlist,
          count: (k, n = 1) => {
            red[k] = (red[k] ?? 0) + n;
          },
          isVisible: (el) => {
            if (el.hasAttribute("data-bugclone-ui")) return false;
            const fn = (el as Element & { checkVisibility?: (o?: object) => boolean }).checkVisibility;
            return typeof fn === "function" ? fn.call(el, { checkVisibilityCSS: true }) : true;
          },
        });
        sendResponse({ ok: true, html: snap.html, truncated: snap.truncated, stats: snap.stats, redactions: red });
        return false;
      }
      case "content/sensitive-rects": {
        sendResponse({
          ok: true,
          rects: sensitiveRects(document),
          viewport: { width: window.innerWidth, height: window.innerHeight },
        });
        return false;
      }
      case "content/indicator": {
        setIndicatorVisible(msg.visible);
        // wait two frames so the hidden indicator is not part of the captured image
        requestAnimationFrame(() => requestAnimationFrame(() => sendResponse({ ok: true })));
        return true;
      }
      default:
        return false;
    }
  });
})();
