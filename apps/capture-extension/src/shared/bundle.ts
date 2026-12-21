// SPDX-License-Identifier: Apache-2.0
/**
 * Export: turns the reviewed capture into an `EvidenceBundle` (`.bugclone-evidence.json`) plus the
 * artifact files it references by hash (`sha256:<hex>`). Only items the user kept in the redaction
 * preview are exported; everything else is dropped and reported in `redactions`.
 */
import {
  EVIDENCE_BUNDLE_SCHEMA,
  RECORDER_NAME,
  type CaptureEvent,
  type CaptureSession,
  type EvidenceBundle,
  type EvidenceBundleArtifact,
} from "./types.js";

export interface ExportFile {
  name: string;
  media_type: string;
  data: Uint8Array;
  sha256: string;
  role: "screenshot" | "other" | "log" | "evidence_bundle";
}

export interface ExportSelection {
  /** Event ids to exclude (user unticked them in the preview). */
  excludedEvents: Set<string>;
  /** Artifact ids to exclude. */
  excludedArtifacts: Set<string>;
  /** Replacement bytes for artifacts edited in the preview (e.g. screenshots with manual masks). */
  replacedArtifacts: Map<string, { data: Uint8Array; notes: string[] }>;
}

export function emptySelection(): ExportSelection {
  return { excludedEvents: new Set(), excludedArtifacts: new Set(), replacedArtifacts: new Map() };
}

export async function sha256Hex(data: Uint8Array): Promise<string> {
  const digest = await crypto.subtle.digest("SHA-256", data as Uint8Array<ArrayBuffer>);
  return Array.from(new Uint8Array(digest), (b) => b.toString(16).padStart(2, "0")).join("");
}

export function base64ToBytes(b64: string): Uint8Array {
  const bin = atob(b64);
  const out = new Uint8Array(bin.length);
  for (let i = 0; i < bin.length; i++) out[i] = bin.charCodeAt(i);
  return out;
}

export function bytesToBase64(bytes: Uint8Array): string {
  let bin = "";
  const chunk = 0x8000;
  for (let i = 0; i < bytes.length; i += chunk) {
    bin += String.fromCharCode(...bytes.subarray(i, i + chunk));
  }
  return btoa(bin);
}

const enc = new TextEncoder();

function describeRedactions(s: CaptureSession, sel: ExportSelection, excludedNetwork: number, excludedConsole: number): string[] {
  const out: string[] = [
    "input values, keystrokes, cookies, request/response headers and bodies are never captured",
    "secret query parameters stripped and other query values masked in every URL",
    "URLs outside the origin allowlist reduced to their origin",
    "emails, long numbers and token-like strings masked in DOM text, console messages and locators",
  ];
  const labels: Record<string, string> = {
    input_value: "input values masked",
    form_state: "checked/selected form state removed",
    hidden_input: "hidden inputs removed",
    masked_region: "contenteditable / data-bugclone-mask regions masked",
    email: "emails masked",
    long_number: "long numbers masked",
    token: "tokens masked",
    secret_value: "key=value secrets masked",
    url_credentials: "URL credentials removed",
    url_fragment: "URL fragments removed",
    cross_origin_url: "cross-origin URLs reduced to origin",
    sensitive_field_input: "inputs to password/OTP/payment fields not recorded",
    screenshot_input_region: "form fields blacked out in screenshots",
  };
  const keys = Object.keys(s.redactions).sort();
  for (const key of keys) {
    const n = s.redactions[key] ?? 0;
    if (key.startsWith("query_param:")) {
      out.push(`query parameter '${key.slice("query_param:".length)}' stripped (${n})`);
    } else {
      out.push(`${labels[key] ?? key.replace(/_/g, " ")} (${n})`);
    }
  }
  for (const [, rep] of sel.replacedArtifacts) {
    for (const note of rep.notes) out.push(note);
  }
  if (sel.excludedEvents.size) out.push(`events removed in review (${sel.excludedEvents.size})`);
  if (excludedNetwork) out.push(`network requests removed in review (${excludedNetwork})`);
  if (excludedConsole) out.push(`console errors removed in review (${excludedConsole})`);
  if (sel.excludedArtifacts.size) out.push(`artifacts removed in review (${sel.excludedArtifacts.size})`);
  if (s.dropped.out_of_scope) out.push(`items from non-allowlisted origins discarded (${s.dropped.out_of_scope})`);
  const overflow = s.dropped.events + s.dropped.network + s.dropped.console + s.dropped.artifacts;
  if (overflow) out.push(`items over capture limits discarded (${overflow})`);
  return out;
}

export interface BuiltExport {
  bundle: EvidenceBundle;
  bundleFile: ExportFile;
  files: ExportFile[];
}

export async function buildExport(
  s: CaptureSession,
  sel: ExportSelection,
  opts: { now: Date; recorderVersion: string },
): Promise<BuiltExport> {
  const files: ExportFile[] = [];
  const originalRefToNew = new Map<string, string>();

  let shotNo = 0;
  let domNo = 0;
  for (const a of s.artifacts) {
    if (sel.excludedArtifacts.has(a.id)) continue;
    const replaced = sel.replacedArtifacts.get(a.id);
    const data = replaced ? replaced.data : base64ToBytes(a.data_base64);
    const sha = replaced ? await sha256Hex(data) : a.sha256;
    const name = a.kind === "screenshot" ? `screenshot-${++shotNo}.png` : `dom-snapshot-${++domNo}.html`;
    files.push({ name, media_type: a.media_type, data, sha256: sha, role: a.kind === "screenshot" ? "screenshot" : "other" });
    originalRefToNew.set(`sha256:${a.sha256}`, `sha256:${sha}`);
  }

  const network = s.network.filter((n) => !sel.excludedEvents.has(n.event_id));
  const consoleRecords = s.console.filter((c) => !sel.excludedEvents.has(c.event_id));
  let networkRef: string | null = null;
  if (network.length) {
    const data = enc.encode(JSON.stringify({ schema: "bugclone.capture-network.v1", requests: network }, null, 2) + "\n");
    const sha = await sha256Hex(data);
    files.push({ name: "network.json", media_type: "application/json", data, sha256: sha, role: "other" });
    networkRef = `sha256:${sha}`;
  }
  let consoleRef: string | null = null;
  if (consoleRecords.length) {
    const lines = consoleRecords.map((c) => {
      const ts = new Date(s.started_epoch_ms + c.relative_ms).toISOString();
      const src = c.source ? ` (${c.source})` : "";
      return `${ts} ERROR [${c.kind}] ${c.error_class}: ${c.message.replace(/\r?\n/g, " ")}${src} event=${c.event_id}`;
    });
    const data = enc.encode(lines.join("\n") + "\n");
    const sha = await sha256Hex(data);
    files.push({ name: "console-errors.log", media_type: "text/plain", data, sha256: sha, role: "log" });
    consoleRef = `sha256:${sha}`;
  }

  const keptRefs = new Set(files.map((f) => `sha256:${f.sha256}`));
  const events: CaptureEvent[] = [];
  for (const ev of s.events) {
    if (sel.excludedEvents.has(ev.event_id)) continue;
    const refs = ev.artifact_refs.map((r) => originalRefToNew.get(r) ?? r).filter((r) => keptRefs.has(r));
    if ((ev.type === "screenshot" || ev.type === "marker") && ev.artifact_refs.length && !refs.length) {
      continue; // the artifact this event points to was removed in review
    }
    if (ev.type === "network" && networkRef) refs.push(networkRef);
    if ((ev.type === "console_error" || ev.type === "error") && consoleRef) refs.push(consoleRef);
    events.push({ ...ev, artifact_refs: refs });
  }

  // chronological order (arrival order differs: debounced inputs, buffered resource timings)
  events.sort((a, b) => a.relative_ms - b.relative_ms || a.event_id.localeCompare(b.event_id));

  const excludedNetwork = s.network.length - network.length;
  const excludedConsole = s.console.length - consoleRecords.length;
  const artifacts: EvidenceBundleArtifact[] = files.map((f) => ({
    name: f.name,
    sha256: f.sha256,
    media_type: f.media_type,
    bytes: f.data.byteLength,
  }));
  const bundle: EvidenceBundle = {
    schema_version: EVIDENCE_BUNDLE_SCHEMA,
    created_at: opts.now.toISOString(),
    recorder: RECORDER_NAME,
    recorder_version: opts.recorderVersion,
    browser: s.browser,
    origin_allowlist: [...s.origin_allowlist],
    events,
    artifacts,
    redactions: describeRedactions(s, sel, excludedNetwork, excludedConsole),
  };
  const bundleData = enc.encode(JSON.stringify(bundle, null, 2) + "\n");
  const bundleFile: ExportFile = {
    name: exportBaseName(s) + ".bugclone-evidence.json",
    media_type: "application/json",
    data: bundleData,
    sha256: await sha256Hex(bundleData),
    role: "evidence_bundle",
  };
  return { bundle, bundleFile, files };
}

export function exportBaseName(s: CaptureSession): string {
  const stamp = s.started_at.replace(/[:]/g, "-").replace(/\..*$/, "");
  return `capture-${stamp}`;
}

/** Browser label from a user agent, e.g. "Chrome/143" or "Firefox/146" (no full UA string). */
export function browserLabel(ua: string): string | null {
  const ff = /Firefox\/(\d+)/.exec(ua);
  if (ff) return `Firefox/${ff[1]}`;
  const edge = /Edg\/(\d+)/.exec(ua);
  if (edge) return `Edge/${edge[1]}`;
  const chrome = /Chrome\/(\d+)/.exec(ua);
  if (chrome) return `Chrome/${chrome[1]}`;
  return null;
}
