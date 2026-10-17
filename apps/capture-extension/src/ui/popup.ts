/** Toolbar popup: per-tab opt-in recording controls. */
import { api } from "../shared/browser-api.js";
import type { BackgroundRequest, BackgroundResponse } from "../shared/messages.js";
import { originOf, summarize } from "../shared/session.js";
import type { CaptureSession } from "../shared/types.js";

const $ = <T extends HTMLElement = HTMLElement>(id: string): T => {
  const el = document.getElementById(id);
  if (!el) throw new Error(`missing #${id}`);
  return el as T;
};

let tabId: number | null = null;
let windowId: number | null = null;
let tabUrl = "";

async function send(msg: BackgroundRequest): Promise<BackgroundResponse> {
  try {
    return (await api.runtime.sendMessage(msg)) as BackgroundResponse;
  } catch {
    return { ok: false, error: "the extension background is not available" };
  }
}

function setMessage(text: string, kind: "error" | "ok" | "" = ""): void {
  const m = $("message");
  m.textContent = text;
  m.className = kind;
}

function render(s: CaptureSession | null | undefined): void {
  const origin = originOf(tabUrl);
  $("origin").textContent = origin ?? "This page cannot be recorded (only http/https pages).";
  $("idle").classList.toggle("hidden", Boolean(s) || !origin);
  $("active").classList.toggle("hidden", !s || s.state === "stopped");
  $("stopped").classList.toggle("hidden", !s || s.state !== "stopped");
  $<HTMLButtonElement>("pause").disabled = s?.state !== "recording";
  $<HTMLButtonElement>("resume").disabled = s?.state !== "paused";
  const status = $("status");
  status.textContent = !s
    ? "Not recording."
    : s.state === "recording"
      ? "Recording this tab."
      : s.state === "paused"
        ? "Paused - nothing is recorded."
        : "Stopped. Review the capture before exporting.";
  const counts = $("counts");
  counts.classList.toggle("hidden", !s);
  counts.replaceChildren();
  if (s) {
    const sum = summarize(s, Date.now());
    const rows: [string, string][] = [
      ["Steps & events", String(sum.events)],
      ["Requests", String(sum.network)],
      ["Console errors", String(sum.console)],
      ["Screenshots", String(sum.screenshots)],
      ["DOM snapshots", String(sum.dom_snapshots)],
      ["Redactions", String(sum.redactions)],
      ["Out-of-scope dropped", String(sum.out_of_scope_dropped)],
      ["Buffer expires in", `${Math.ceil(sum.expires_in_s / 60)} min of inactivity`],
    ];
    for (const [k, v] of rows) {
      const dt = document.createElement("dt");
      dt.textContent = k;
      const dd = document.createElement("dd");
      dd.textContent = v;
      counts.append(dt, dd);
    }
  }
}

async function refresh(): Promise<void> {
  if (tabId === null) return;
  const r = await send({ type: "session/get", tab_id: tabId });
  if (r.ok) render(r.session ?? null);
  else setMessage(r.error, "error");
}

async function act(msg: BackgroundRequest, okText = ""): Promise<void> {
  setMessage("");
  const r = await send(msg);
  if (r.ok) {
    render(r.session ?? null);
    if (okText) setMessage(okText, "ok");
  } else {
    setMessage(r.error, "error");
  }
}

async function requestOriginAccess(origin: string): Promise<boolean> {
  const origins = [`${origin}/*`];
  if (__TARGET__ === "firefox") {
    // Firefox built-in data consent; older versions reject the unknown key -> origins only.
    try {
      return await api.permissions.request({ origins, data_collection: ["websiteActivity", "websiteContent"] } as chrome.permissions.Permissions);
    } catch {
      /* fall through */
    }
  }
  return api.permissions.request({ origins });
}

async function start(): Promise<void> {
  const origin = originOf(tabUrl);
  if (tabId === null || windowId === null || !origin) return;
  setMessage("");
  let granted = false;
  try {
    granted = await requestOriginAccess(origin);
  } catch {
    granted = false;
  }
  if (!granted) {
    setMessage(`Recording needs access to ${origin}. Nothing was recorded.`, "error");
    return;
  }
  await act({ type: "session/start", tab_id: tabId, window_id: windowId, url: tabUrl }, "Recording started.");
}

async function init(): Promise<void> {
  const [tab] = await api.tabs.query({ active: true, currentWindow: true });
  tabId = tab?.id ?? null;
  windowId = tab?.windowId ?? null;
  tabUrl = tab?.url ?? "";
  $("start").addEventListener("click", () => void start());
  $("pause").addEventListener("click", () => tabId !== null && void act({ type: "session/pause", tab_id: tabId }));
  $("resume").addEventListener("click", () => tabId !== null && void act({ type: "session/resume", tab_id: tabId }));
  $("stop").addEventListener("click", () => tabId !== null && void act({ type: "session/stop", tab_id: tabId }));
  $("marker").addEventListener("click", () => tabId !== null && void act({ type: "session/marker", tab_id: tabId }, "Bug moment marked."));
  $("screenshot").addEventListener(
    "click",
    () =>
      tabId !== null &&
      windowId !== null &&
      void act({ type: "session/screenshot", tab_id: tabId, window_id: windowId }, "Screenshot added (form fields masked)."),
  );
  $("dom").addEventListener("click", () => tabId !== null && void act({ type: "session/dom-snapshot", tab_id: tabId }, "Masked DOM snapshot added."));
  $("discard").addEventListener("click", () => tabId !== null && void act({ type: "session/discard", tab_id: tabId }, "Capture discarded."));
  $("review").addEventListener("click", () => {
    if (tabId === null) return;
    void api.tabs.create({ url: api.runtime.getURL(`preview.html?tab=${tabId}`) });
    window.close();
  });
  $("options").addEventListener("click", () => void api.runtime.openOptionsPage());
  await refresh();
}

void init();
