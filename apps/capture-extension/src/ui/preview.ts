// SPDX-License-Identifier: Apache-2.0
/**
 * Local redaction preview (§12.2 "redaction preview before export"). Everything shown here is
 * already redacted; the user can additionally drop events/requests/errors/artifacts and black
 * out screenshot regions. Nothing leaves the browser until Download or Upload is clicked.
 */
import { api } from "../shared/browser-api.js";
import { base64ToBytes, buildExport, emptySelection, exportBaseName, type BuiltExport, type ExportSelection } from "../shared/bundle.js";
import type { BackgroundRequest, BackgroundResponse } from "../shared/messages.js";
import { summarize } from "../shared/session.js";
import { uploadConfigured } from "../shared/settings.js";
import { DEFAULT_SETTINGS, type CaptureSession, type Settings, type StoredArtifact } from "../shared/types.js";
import { UploadError, uploadExport } from "../shared/upload.js";
import { buildZip } from "../shared/zip.js";
import { snapshotSrcdoc } from "./srcdoc.js";

const tabId = Number(new URLSearchParams(location.search).get("tab"));
const selection: ExportSelection = emptySelection();
const manualMasks = new Map<string, { rects: [number, number, number, number][]; redraw: () => void; canvas: HTMLCanvasElement }>();
let session: CaptureSession | null = null;
let settings: Settings = DEFAULT_SETTINGS;

const $ = <T extends HTMLElement = HTMLElement>(id: string): T => document.getElementById(id) as T;

async function send(msg: BackgroundRequest): Promise<BackgroundResponse> {
  try {
    return (await api.runtime.sendMessage(msg)) as BackgroundResponse;
  } catch {
    return { ok: false, error: "the extension background is not available" };
  }
}

function status(text: string, kind: "ok" | "error" | "" = ""): void {
  const s = $("status");
  s.textContent = text;
  s.className = kind;
}

const fmtMs = (ms: number): string => `+${(ms / 1000).toFixed(1)}s`;

function cell(text: string, mono = false): HTMLTableCellElement {
  const td = document.createElement("td");
  td.textContent = text;
  if (mono) td.className = "mono";
  return td;
}

function includeBox(eventId: string): HTMLTableCellElement {
  const td = document.createElement("td");
  const box = document.createElement("input");
  box.type = "checkbox";
  box.checked = !selection.excludedEvents.has(eventId);
  box.dataset.eventId = eventId;
  box.setAttribute("aria-label", `Include ${eventId}`);
  box.addEventListener("change", () => {
    if (box.checked) selection.excludedEvents.delete(eventId);
    else selection.excludedEvents.add(eventId);
    syncEventBoxes(eventId);
  });
  td.append(box);
  return td;
}

function syncEventBoxes(eventId: string): void {
  const excluded = selection.excludedEvents.has(eventId);
  document.querySelectorAll<HTMLInputElement>(`input[data-event-id="${eventId}"]`).forEach((b) => {
    b.checked = !excluded;
    b.closest("tr")?.classList.toggle("excluded", excluded);
  });
}

function renderTables(s: CaptureSession): void {
  const events = $("events").querySelector("tbody")!;
  for (const ev of s.events) {
    const tr = document.createElement("tr");
    const what = ev.locator_candidates.length ? ev.locator_candidates.join("  |  ") : (ev.url_pattern ?? "");
    tr.append(
      includeBox(ev.event_id),
      cell(fmtMs(ev.relative_ms)),
      cell(ev.type),
      cell(what, true),
      cell(ev.method ?? ""),
      cell(ev.status === null ? "" : String(ev.status)),
      cell(ev.error_class ?? ""),
    );
    events.append(tr);
  }
  $("events-count").textContent = `(${s.events.length})`;
  const network = $("network").querySelector("tbody")!;
  for (const n of s.network) {
    const tr = document.createElement("tr");
    tr.append(
      includeBox(n.event_id),
      cell(fmtMs(n.relative_ms)),
      cell(n.kind),
      cell(n.method),
      cell(n.url, true),
      cell(n.status === null ? (n.error ?? "failed") : String(n.status)),
      cell(n.duration_ms === null ? "" : `${n.duration_ms} ms`),
    );
    network.append(tr);
  }
  $("network-count").textContent = `(${s.network.length})`;
  const consoleBody = $("console").querySelector("tbody")!;
  for (const c of s.console) {
    const tr = document.createElement("tr");
    tr.append(includeBox(c.event_id), cell(fmtMs(c.relative_ms)), cell(c.error_class), cell(c.message, true), cell(c.source ?? "", true));
    consoleBody.append(tr);
  }
  $("console-count").textContent = `(${s.console.length})`;
}

function renderRedactions(s: CaptureSession): void {
  const ul = $("redactions");
  const entries = Object.entries(s.redactions).sort(([a], [b]) => a.localeCompare(b));
  if (!entries.length) {
    const li = document.createElement("li");
    li.textContent = "No sensitive values were detected; structural redaction (no values, headers, bodies) still applies.";
    ul.append(li);
  }
  for (const [k, n] of entries) {
    const li = document.createElement("li");
    li.textContent = `${k.replace(/_/g, " ")}: ${n}`;
    ul.append(li);
  }
  if (s.dropped.out_of_scope) {
    const li = document.createElement("li");
    li.textContent = `items from non-allowlisted origins discarded: ${s.dropped.out_of_scope}`;
    ul.append(li);
  }
}

function artifactHeader(a: StoredArtifact, wrap: HTMLElement): HTMLElement {
  const row = document.createElement("div");
  row.className = "row";
  const box = document.createElement("input");
  box.type = "checkbox";
  box.checked = true;
  box.id = `inc-${a.id}`;
  box.addEventListener("change", () => {
    if (box.checked) selection.excludedArtifacts.delete(a.id);
    else selection.excludedArtifacts.add(a.id);
    wrap.classList.toggle("excluded", !box.checked);
  });
  const label = document.createElement("label");
  label.htmlFor = box.id;
  label.style.margin = "0";
  label.textContent = `${a.name} (${Math.round(a.bytes / 1024)} KB, ${fmtMs(a.relative_ms)})`;
  row.append(box, label);
  for (const note of a.notes) {
    const span = document.createElement("span");
    span.className = "muted";
    span.textContent = `- ${note}`;
    row.append(span);
  }
  return row;
}

async function renderScreenshot(a: StoredArtifact, wrap: HTMLElement): Promise<void> {
  const blob = new Blob([base64ToBytes(a.data_base64) as Uint8Array<ArrayBuffer>], { type: "image/png" });
  const bitmap = await createImageBitmap(blob);
  const canvas = document.createElement("canvas");
  canvas.width = bitmap.width;
  canvas.height = bitmap.height;
  canvas.setAttribute("aria-label", `${a.name}: drag to black out a region`);
  const ctx = canvas.getContext("2d")!;
  const state = { rects: [] as [number, number, number, number][], redraw: () => undefined as void, canvas };
  let drag: { x: number; y: number } | null = null;
  let preview: [number, number, number, number] | null = null;
  state.redraw = () => {
    ctx.drawImage(bitmap, 0, 0);
    ctx.fillStyle = "#000";
    for (const r of state.rects) ctx.fillRect(...r);
    if (preview) {
      ctx.strokeStyle = "#ef5350";
      ctx.lineWidth = Math.max(2, canvas.width / 600);
      ctx.strokeRect(...preview);
    }
  };
  const toImage = (e: PointerEvent): { x: number; y: number } => {
    const box = canvas.getBoundingClientRect();
    return { x: ((e.clientX - box.left) * canvas.width) / box.width, y: ((e.clientY - box.top) * canvas.height) / box.height };
  };
  const norm = (p: { x: number; y: number }, q: { x: number; y: number }): [number, number, number, number] => [
    Math.round(Math.min(p.x, q.x)),
    Math.round(Math.min(p.y, q.y)),
    Math.round(Math.abs(q.x - p.x)),
    Math.round(Math.abs(q.y - p.y)),
  ];
  canvas.addEventListener("pointerdown", (e) => {
    drag = toImage(e);
    canvas.setPointerCapture(e.pointerId);
  });
  canvas.addEventListener("pointermove", (e) => {
    if (!drag) return;
    preview = norm(drag, toImage(e));
    state.redraw();
  });
  canvas.addEventListener("pointerup", (e) => {
    if (!drag) return;
    const r = norm(drag, toImage(e));
    drag = null;
    preview = null;
    if (r[2] >= 4 && r[3] >= 4) state.rects.push(r);
    state.redraw();
  });
  const undo = document.createElement("button");
  undo.type = "button";
  undo.textContent = "Undo last mask";
  undo.addEventListener("click", () => {
    state.rects.pop();
    state.redraw();
  });
  const clear = document.createElement("button");
  clear.type = "button";
  clear.textContent = "Clear manual masks";
  clear.addEventListener("click", () => {
    state.rects = [];
    state.redraw();
  });
  const tools = document.createElement("div");
  tools.className = "row";
  tools.append(undo, clear);
  state.redraw();
  manualMasks.set(a.id, state);
  wrap.append(tools, canvas);
}

function renderDom(a: StoredArtifact, wrap: HTMLElement): void {
  const iframe = document.createElement("iframe");
  iframe.setAttribute("sandbox", ""); // no scripts, no same-origin, no forms, no navigation
  iframe.setAttribute("referrerpolicy", "no-referrer");
  iframe.title = `${a.name} (masked DOM snapshot preview)`;
  iframe.srcdoc = snapshotSrcdoc(new TextDecoder().decode(base64ToBytes(a.data_base64)));
  wrap.append(iframe);
}

async function renderArtifacts(s: CaptureSession): Promise<void> {
  const root = $("artifacts");
  if (!s.artifacts.length) {
    root.textContent = "No screenshots or DOM snapshots were taken.";
    return;
  }
  for (const a of s.artifacts) {
    const wrap = document.createElement("div");
    wrap.className = "artifact";
    wrap.append(artifactHeader(a, wrap));
    root.append(wrap);
    if (a.kind === "screenshot") await renderScreenshot(a, wrap);
    else renderDom(a, wrap);
  }
}

async function applyManualMasks(): Promise<void> {
  selection.replacedArtifacts.clear();
  for (const [id, m] of manualMasks) {
    if (!m.rects.length) continue;
    m.redraw();
    const blob = await new Promise<Blob | null>((resolve) => m.canvas.toBlob(resolve, "image/png"));
    if (!blob) throw new Error("could not encode the masked screenshot");
    const name = session?.artifacts.find((a) => a.id === id)?.name ?? "screenshot";
    selection.replacedArtifacts.set(id, {
      data: new Uint8Array(await blob.arrayBuffer()),
      notes: [`${m.rects.length} region(s) masked manually in ${name}`],
    });
  }
}

async function prepare(): Promise<BuiltExport> {
  if (!session) throw new Error("no capture loaded");
  await applyManualMasks();
  return buildExport(session, selection, { now: new Date(), recorderVersion: __VERSION__ });
}

function download(name: string, data: Uint8Array, type: string): void {
  const url = URL.createObjectURL(new Blob([data as Uint8Array<ArrayBuffer>], { type }));
  const a = document.createElement("a");
  a.href = url;
  a.download = name;
  document.body.append(a);
  a.click();
  a.remove();
  setTimeout(() => URL.revokeObjectURL(url), 30_000);
}

async function onDownloadJson(): Promise<void> {
  const out = await prepare();
  download(out.bundleFile.name, out.bundleFile.data, "application/json");
  status(
    out.files.length
      ? `Saved ${out.bundleFile.name}. It references ${out.files.length} artifact file(s) by hash; use the .zip to keep them.`
      : `Saved ${out.bundleFile.name}.`,
    "ok",
  );
}

async function onDownloadZip(): Promise<void> {
  if (!session) return;
  const out = await prepare();
  const zip = buildZip([{ name: out.bundleFile.name, data: out.bundleFile.data }, ...out.files.map((f) => ({ name: f.name, data: f.data }))]);
  download(`${exportBaseName(session)}.zip`, zip, "application/zip");
  status(`Saved ${exportBaseName(session)}.zip (${out.files.length + 1} files).`, "ok");
}

async function onUpload(): Promise<void> {
  const out = await prepare();
  status("Uploading...");
  try {
    const report = await uploadExport(settings, out.files, out.bundleFile, (url, init) => fetch(url, init));
    status(
      `Uploaded ${report.files.length} file(s); evidence bundle artifact ${report.bundle_artifact_id}` +
        (report.case_id ? `, attached to case ${report.case_id}.` : ".") +
        " You can discard the local capture now.",
      "ok",
    );
  } catch (e) {
    if (e instanceof UploadError) {
      const extra = e.code === "APPROVAL_REQUIRED" ? " An approver must allow this upload in BugClone first." : "";
      status(`Upload failed (${e.code}): ${e.message}.${extra}`, "error");
    } else {
      status("Upload failed.", "error");
    }
  }
}

/**
 * Firefox built-in data collection consent: captured website activity/content leaves the browser
 * only on upload, so consent is asked here (synchronously inside the click, as Firefox requires).
 * Browsers without that consent API have nothing to ask.
 */
function requestUploadConsent(): Promise<boolean> {
  if (__TARGET__ !== "firefox") return Promise.resolve(true);
  try {
    return api.permissions
      .request({ data_collection: ["websiteActivity", "websiteContent"] } as chrome.permissions.Permissions)
      .catch(() => true);
  } catch {
    return Promise.resolve(true);
  }
}

function onUploadClick(): void {
  requestUploadConsent()
    .then((granted) => {
      if (!granted) {
        status("Upload cancelled: the browser's data sharing consent was declined. Nothing was sent.", "error");
        return;
      }
      return onUpload();
    })
    .catch(() => status("The export could not be prepared.", "error"));
}

async function onDiscard(): Promise<void> {
  const r = await send({ type: "session/discard", tab_id: tabId });
  if (!r.ok) {
    status(r.error, "error");
    return;
  }
  session = null;
  $("content").classList.add("hidden");
  $("actions").classList.add("hidden");
  $("summary").textContent = "The capture was discarded from memory.";
}

function guard(fn: () => Promise<void>): () => void {
  return () => {
    fn().catch(() => status("The export could not be prepared.", "error"));
  };
}

async function init(): Promise<void> {
  if (!Number.isInteger(tabId)) {
    $("warning").textContent = "No capture selected.";
    return;
  }
  const [r, stored] = await Promise.all([send({ type: "session/get", tab_id: tabId }), api.storage.local.get("bc_settings")]);
  settings = { ...DEFAULT_SETTINGS, ...((stored.bc_settings as Partial<Settings> | undefined) ?? {}) };
  if (!r.ok || !r.session) {
    $("warning").textContent = r.ok ? "This capture no longer exists (discarded, tab closed or expired)." : r.error;
    return;
  }
  session = r.session;
  const sum = summarize(session, Date.now());
  $("summary").textContent =
    `${session.origin_allowlist.join(", ")} - started ${new Date(session.started_epoch_ms).toLocaleString()} - ` +
    `${session.browser ?? "unknown browser"} - ${sum.events} events, ${sum.network} requests, ${sum.console} console errors`;
  if (session.state !== "stopped") {
    $("warning").textContent = "Recording is still active: stop it from the toolbar popup before exporting.";
  }
  renderRedactions(session);
  renderTables(session);
  $("content").classList.remove("hidden");
  $("actions").classList.remove("hidden");
  await renderArtifacts(session);
  const stopped = session.state === "stopped";
  ($("download-json") as HTMLButtonElement).disabled = !stopped;
  ($("download-zip") as HTMLButtonElement).disabled = !stopped;
  const upload = $("upload") as HTMLButtonElement;
  upload.disabled = !stopped || !uploadConfigured(settings);
  if (!uploadConfigured(settings)) upload.title = "Configure the BugClone API in the extension settings to upload";
  $("download-json").addEventListener("click", guard(onDownloadJson));
  $("download-zip").addEventListener("click", guard(onDownloadZip));
  $("upload").addEventListener("click", onUploadClick);
  $("discard").addEventListener("click", guard(onDiscard));
}

void init();
