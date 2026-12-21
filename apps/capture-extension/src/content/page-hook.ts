// SPDX-License-Identifier: Apache-2.0
/**
 * MAIN-world hook, injected with `chrome.scripting.executeScript({ world: "MAIN", func: pageHook })`
 * only into a tab the user is recording. It must be fully self-contained (it is serialized and
 * re-evaluated in the page), so it imports nothing.
 *
 * It observes what an isolated content script cannot see: console errors, uncaught errors and
 * rejections, fetch/XMLHttpRequest summaries (method, URL, status, timing - never headers or
 * bodies), failed resource loads and SPA history navigation. Raw observations are posted to the
 * content script, which redacts them before anything leaves the page. Optional JSON response
 * *shape* (keys and value types, no values) is computed only when the user enabled it.
 *
 * Page scripts share this world and can observe the posted messages; at worst they can inject
 * fake observations into the user's own capture, which still passes redaction and the review.
 */
export function pageHook(nonce: string, allowlist: string[], captureShape: boolean, enabled: boolean): void {
  type Payload =
    | { type: "network"; data: Record<string, unknown> }
    | { type: "console"; data: Record<string, unknown> }
    | { type: "nav"; data: { url: string } };
  interface HookState {
    nonce: string;
    enabled: boolean;
    shape: boolean;
    allowlist: string[];
  }
  const KEY = "__bugcloneCaptureHookState";
  const w = window as unknown as Record<string, unknown>;
  const existing = w[KEY] as HookState | undefined;
  if (existing) {
    existing.nonce = nonce;
    existing.enabled = enabled;
    existing.shape = captureShape;
    existing.allowlist = allowlist;
    return;
  }
  const state: HookState = { nonce, enabled, shape: captureShape, allowlist };
  Object.defineProperty(window, KEY, { value: state, enumerable: false, configurable: false, writable: false });

  const targetOrigin = window.location.origin === "null" ? "*" : window.location.origin;
  const post = (payload: Payload): void => {
    if (!state.enabled) return;
    try {
      window.postMessage({ source: "bugclone-capture-hook", nonce: state.nonce, payload }, targetOrigin);
    } catch {
      /* never break the page */
    }
  };

  window.addEventListener("message", (event: MessageEvent) => {
    const d = event.data as { source?: string; nonce?: string; cmd?: string } | null;
    if (event.source !== window || !d || d.source !== "bugclone-capture-content" || d.nonce !== state.nonce) return;
    if (d.cmd === "disable") state.enabled = false;
    if (d.cmd === "enable") state.enabled = true;
  });

  const describe = (v: unknown): string => {
    if (v instanceof Error) return `${v.name}: ${v.message}`;
    if (typeof v === "string") return v;
    if (v === null || v === undefined || typeof v === "number" || typeof v === "boolean") return String(v);
    try {
      return JSON.stringify(v).slice(0, 500);
    } catch {
      return Object.prototype.toString.call(v);
    }
  };
  const errorClass = (args: unknown[], fallback: string): string => {
    for (const a of args) if (a instanceof Error) return a.name || fallback;
    return fallback;
  };

  // ---------------------------------------------------------------- console / errors
  const origError = console.error;
  console.error = function (this: unknown, ...args: unknown[]) {
    try {
      post({
        type: "console",
        data: {
          kind: "console",
          message: args.map(describe).join(" ").slice(0, 2000),
          error_class: errorClass(args, "ConsoleError"),
          source: null,
          epoch_ms: Date.now(),
        },
      });
    } catch {
      /* ignore */
    }
    return origError.apply(this, args);
  };
  window.addEventListener(
    "error",
    (e: Event) => {
      if (!(e instanceof ErrorEvent)) return;
      post({
        type: "console",
        data: {
          kind: "error",
          message: String(e.message || "").slice(0, 2000),
          error_class: e.error instanceof Error ? e.error.name : "Error",
          source: e.filename ? String(e.filename) : null,
          epoch_ms: Date.now(),
        },
      });
    },
    true,
  );
  window.addEventListener("unhandledrejection", (e: PromiseRejectionEvent) => {
    const r = e.reason as unknown;
    post({
      type: "console",
      data: {
        kind: "rejection",
        message: describe(r).slice(0, 2000),
        error_class: r instanceof Error ? r.name : "UnhandledRejection",
        source: null,
        epoch_ms: Date.now(),
      },
    });
  });

  // ---------------------------------------------------------------- JSON shape (opt-in)
  const shapeOf = (v: unknown, depth: number): unknown => {
    if (depth > 6) return "…";
    if (v === null) return "null";
    if (Array.isArray(v)) return v.length ? [shapeOf(v[0], depth + 1)] : [];
    if (typeof v === "object") {
      const out: Record<string, unknown> = {};
      for (const k of Object.keys(v as object).slice(0, 50)) out[k] = shapeOf((v as Record<string, unknown>)[k], depth + 1);
      return out;
    }
    return typeof v;
  };
  const allowedForShape = (url: string): boolean => {
    try {
      return state.allowlist.includes(new URL(url).origin);
    } catch {
      return false;
    }
  };
  const absolute = (u: string): string => {
    try {
      return new URL(u, window.location.href).href;
    } catch {
      return String(u);
    }
  };

  // ---------------------------------------------------------------- fetch
  const origFetch = window.fetch;
  if (typeof origFetch === "function") {
    window.fetch = function (this: unknown, input: RequestInfo | URL, init?: RequestInit): Promise<Response> {
      const started = Date.now();
      const t0 = performance.now();
      let method = "GET";
      let url = "";
      try {
        if (typeof Request !== "undefined" && input instanceof Request) {
          method = input.method;
          url = input.url;
        } else {
          url = input instanceof URL ? input.href : String(input);
        }
        if (init && init.method) method = String(init.method);
        url = absolute(url);
      } catch {
        /* ignore */
      }
      const promise = origFetch.call(this as typeof globalThis, input, init);
      promise.then(
        (res) => {
          const data: Record<string, unknown> = {
            kind: "fetch",
            method: method.toUpperCase(),
            url,
            status: res.status,
            start_epoch_ms: started,
            duration_ms: Math.round(performance.now() - t0),
            error: null,
            initiator: "fetch",
            response_shape: null,
          };
          const ctype = res.headers.get("content-type") || "";
          if (state.shape && allowedForShape(url) && /json/i.test(ctype)) {
            res
              .clone()
              .text()
              .then((t) => {
                if (t.length <= 262144) data.response_shape = shapeOf(JSON.parse(t), 0);
                post({ type: "network", data });
              })
              .catch(() => post({ type: "network", data }));
          } else {
            post({ type: "network", data });
          }
        },
        (err: unknown) => {
          post({
            type: "network",
            data: {
              kind: "fetch",
              method: method.toUpperCase(),
              url,
              status: null,
              start_epoch_ms: started,
              duration_ms: Math.round(performance.now() - t0),
              error: err instanceof Error ? err.name : "NetworkError",
              initiator: "fetch",
              response_shape: null,
            },
          });
        },
      );
      return promise;
    };
  }

  // ---------------------------------------------------------------- XMLHttpRequest
  const meta = new WeakMap<XMLHttpRequest, { method: string; url: string; started: number; t0: number }>();
  const origOpen = XMLHttpRequest.prototype.open;
  const origSend = XMLHttpRequest.prototype.send;
  XMLHttpRequest.prototype.open = function (this: XMLHttpRequest, method: string, url: string | URL, ...rest: unknown[]) {
    try {
      meta.set(this, { method: String(method).toUpperCase(), url: absolute(String(url)), started: 0, t0: 0 });
    } catch {
      /* ignore */
    }
    return (origOpen as (...a: unknown[]) => void).call(this, method, url, ...rest);
  } as typeof XMLHttpRequest.prototype.open;
  XMLHttpRequest.prototype.send = function (this: XMLHttpRequest, body?: Document | XMLHttpRequestBodyInit | null) {
    const m = meta.get(this);
    if (m) {
      m.started = Date.now();
      m.t0 = performance.now();
      this.addEventListener("loadend", () => {
        post({
          type: "network",
          data: {
            kind: "xhr",
            method: m.method,
            url: m.url,
            status: this.status || null,
            start_epoch_ms: m.started,
            duration_ms: Math.round(performance.now() - m.t0),
            error: this.status ? null : "NetworkError",
            initiator: "xmlhttprequest",
            response_shape: null,
          },
        });
      });
    }
    return origSend.call(this, body);
  };

  // ---------------------------------------------------------------- failed resources + navigation timing
  try {
    const nav = performance.getEntriesByType("navigation")[0] as PerformanceNavigationTiming | undefined;
    if (nav) {
      const status = (nav as PerformanceNavigationTiming & { responseStatus?: number }).responseStatus;
      post({
        type: "network",
        data: {
          kind: "navigation",
          method: "GET",
          url: window.location.href,
          status: typeof status === "number" && status > 0 ? status : null,
          start_epoch_ms: Math.round(performance.timeOrigin),
          duration_ms: Math.round(nav.duration || 0),
          error: null,
          initiator: "navigation",
          response_shape: null,
        },
      });
    }
    const observer = new PerformanceObserver((list) => {
      for (const entry of list.getEntries() as PerformanceResourceTiming[]) {
        if (entry.initiatorType === "fetch" || entry.initiatorType === "xmlhttprequest") continue;
        const status = (entry as PerformanceResourceTiming & { responseStatus?: number }).responseStatus;
        // responseStatus is 0 for opaque cross-origin responses, so 0 only means "failed" same-origin.
        let sameOrigin = false;
        try {
          sameOrigin = new URL(entry.name).origin === window.location.origin;
        } catch {
          sameOrigin = false;
        }
        const failed = typeof status === "number" && (status >= 400 || (status === 0 && sameOrigin));
        if (!failed) continue;
        post({
          type: "network",
          data: {
            kind: "resource",
            method: "GET",
            url: entry.name,
            status: typeof status === "number" && status > 0 ? status : null,
            start_epoch_ms: Math.round(performance.timeOrigin + entry.startTime),
            duration_ms: Math.round(entry.duration),
            error: status === 0 ? "failed" : null,
            initiator: entry.initiatorType,
            response_shape: null,
          },
        });
      }
    });
    // buffered: failed resources of the current page load are reported even though the hook is
    // injected after the document finished loading
    observer.observe({ type: "resource", buffered: true });
  } catch {
    /* PerformanceObserver unsupported */
  }

  // ---------------------------------------------------------------- SPA navigation
  const wrapHistory = (name: "pushState" | "replaceState"): void => {
    const orig = history[name];
    history[name] = function (this: History, ...args: Parameters<History["pushState"]>) {
      const ret = orig.apply(this, args);
      post({ type: "nav", data: { url: window.location.href } });
      return ret;
    };
  };
  wrapHistory("pushState");
  wrapHistory("replaceState");
}
