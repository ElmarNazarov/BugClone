// SPDX-License-Identifier: Apache-2.0
/**
 * Pure session state machine for one recording tab. The background keeps sessions in
 * `chrome.storage.session` (memory only, never written to disk, cleared when the browser closes)
 * and every access goes through these functions:
 *  - nothing is accepted unless the session is `recording` (opt-in, pause, stop);
 *  - items from frames whose origin is not on the session allowlist are dropped (FT-07);
 *  - the buffer expires after `ttl_ms` without activity (FP-08 automatic expiration);
 *  - collections are bounded; overflow is counted, never silently ignored.
 */
import type { CaptureItem, EventDraft } from "./messages.js";
import { truncate } from "./redact.js";
import { LIMITS, type CaptureEvent, type CaptureSession, type CaptureEventType, type StoredArtifact } from "./types.js";

export interface NewSessionInput {
  sessionId: string;
  tabId: number;
  origin: string;
  now: number;
  ttlMs: number;
  browser: string | null;
  captureJsonShape: boolean;
}

export function createSession(input: NewSessionInput): CaptureSession {
  return {
    session_id: input.sessionId,
    tab_id: input.tabId,
    state: "recording",
    started_at: new Date(input.now).toISOString(),
    started_epoch_ms: input.now,
    last_activity_ms: input.now,
    ttl_ms: input.ttlMs,
    origin_allowlist: [input.origin],
    browser: input.browser,
    capture_json_shape: input.captureJsonShape,
    events: [],
    network: [],
    console: [],
    artifacts: [],
    redactions: {},
    dropped: { events: 0, network: 0, console: 0, artifacts: 0, out_of_scope: 0 },
    seq: 0,
  };
}

export function isExpired(s: CaptureSession, now: number): boolean {
  return now - s.last_activity_ms > s.ttl_ms;
}

export function touch(s: CaptureSession, now: number): void {
  s.last_activity_ms = now;
}

export function nextEventId(s: CaptureSession): string {
  s.seq += 1;
  return `e${String(s.seq).padStart(5, "0")}`;
}

/** Origin of a URL in the `scheme://host[:port]` form used by the allowlist, or null. */
export function originOf(url: string | undefined | null): string | null {
  if (!url) return null;
  try {
    const u = new URL(url);
    if (u.protocol !== "http:" && u.protocol !== "https:") return null;
    return u.origin;
  } catch {
    return null;
  }
}

export function addRedactions(s: CaptureSession, counts: Record<string, number>): void {
  for (const [k, v] of Object.entries(counts)) {
    if (typeof v !== "number" || !Number.isFinite(v) || v <= 0) continue;
    const key = truncate(k.replace(/[^A-Za-z0-9_:.-]/g, "_"), 60);
    s.redactions[key] = (s.redactions[key] ?? 0) + Math.floor(v);
  }
}

const EVENT_TYPES = new Set<CaptureEventType>([
  "navigation",
  "click",
  "input",
  "submit",
  "network",
  "console_error",
  "error",
  "screenshot",
  "marker",
]);

const str = (v: unknown, max: number): string | null => (typeof v === "string" ? truncate(v, max) : null);
const int = (v: unknown, min = 0, max = Number.MAX_SAFE_INTEGER): number | null =>
  typeof v === "number" && Number.isFinite(v) ? Math.min(max, Math.max(min, Math.round(v))) : null;

/**
 * Defensive normalization of a draft coming from a content script: types, bounds and a closed set
 * of event types. Returns null for malformed drafts.
 */
export function sanitizeDraft(d: unknown): EventDraft | null {
  if (!d || typeof d !== "object") return null;
  const o = d as Record<string, unknown>;
  if (!EVENT_TYPES.has(o.type as CaptureEventType)) return null;
  const locators = Array.isArray(o.locator_candidates)
    ? o.locator_candidates.filter((x): x is string => typeof x === "string").slice(0, LIMITS.locatorCandidates)
    : [];
  return {
    relative_ms: int(o.relative_ms) ?? 0,
    type: o.type as CaptureEventType,
    locator_candidates: locators.map((l) => truncate(l, LIMITS.locatorChars)),
    url_pattern: str(o.url_pattern, 500),
    method: str(o.method, 10),
    status: int(o.status, 0, 999),
    frame_id: str(o.frame_id, 20),
    error_class: str(o.error_class, 80),
    artifact_refs: [],
  };
}

export type AppendResult = { accepted: number; rejected: number; reason: string | null };

export function appendItems(
  s: CaptureSession,
  items: CaptureItem[],
  senderOrigin: string | null,
  now: number,
): AppendResult {
  if (s.state !== "recording") {
    return { accepted: 0, rejected: items.length, reason: "not_recording" };
  }
  if (!senderOrigin || !s.origin_allowlist.includes(senderOrigin)) {
    s.dropped.out_of_scope += items.length;
    return { accepted: 0, rejected: items.length, reason: "origin_not_allowlisted" };
  }
  let accepted = 0;
  for (const item of items.slice(0, 200)) {
    const draft = sanitizeDraft(item?.event);
    if (!draft) continue;
    if (s.events.length >= LIMITS.events) {
      s.dropped.events += 1;
      continue;
    }
    if (item.kind === "network") {
      if (s.network.length >= LIMITS.network) {
        s.dropped.network += 1;
        continue;
      }
      const r = item.record;
      const id = nextEventId(s);
      s.network.push({
        event_id: id,
        relative_ms: int(r.relative_ms) ?? draft.relative_ms,
        kind: (["fetch", "xhr", "resource", "navigation"] as const).includes(r.kind) ? r.kind : "resource",
        method: str(r.method, 10) ?? "GET",
        url: str(r.url, 1000) ?? "",
        url_pattern: str(r.url_pattern, 500) ?? "",
        cross_origin: Boolean(r.cross_origin),
        status: int(r.status, 0, 999),
        duration_ms: int(r.duration_ms),
        error: str(r.error, 120),
        initiator: str(r.initiator, 40),
        response_shape: s.capture_json_shape ? boundShape(r.response_shape) : null,
      });
      s.events.push({ event_id: id, ...draft, type: "network" });
    } else if (item.kind === "console") {
      if (s.console.length >= LIMITS.console) {
        s.dropped.console += 1;
        continue;
      }
      const r = item.record;
      const id = nextEventId(s);
      s.console.push({
        event_id: id,
        relative_ms: int(r.relative_ms) ?? draft.relative_ms,
        kind: (["console", "error", "rejection"] as const).includes(r.kind) ? r.kind : "console",
        error_class: str(r.error_class, 80) ?? "Error",
        message: str(r.message, LIMITS.messageChars) ?? "",
        source: str(r.source, 500),
      });
      s.events.push({ event_id: id, ...draft, type: draft.type === "error" ? "error" : "console_error" });
    } else {
      if (draft.type === "network" || draft.type === "console_error" || draft.type === "error") continue;
      s.events.push({ event_id: nextEventId(s), ...draft });
    }
    accepted += 1;
  }
  touch(s, now);
  return { accepted, rejected: items.length - accepted, reason: null };
}

function boundShape(shape: unknown): unknown {
  try {
    const text = JSON.stringify(shape ?? null);
    return text.length <= 20_000 ? JSON.parse(text) : "[shape too large]";
  } catch {
    return null;
  }
}

export function addMarker(s: CaptureSession, now: number, type: CaptureEventType, refs: string[] = []): CaptureEvent | null {
  if (s.events.length >= LIMITS.events) {
    s.dropped.events += 1;
    return null;
  }
  const ev: CaptureEvent = {
    event_id: nextEventId(s),
    relative_ms: Math.max(0, now - s.started_epoch_ms),
    type,
    locator_candidates: [],
    url_pattern: null,
    method: null,
    status: null,
    frame_id: null,
    error_class: null,
    artifact_refs: refs,
  };
  s.events.push(ev);
  touch(s, now);
  return ev;
}

export function artifactBytes(s: CaptureSession): number {
  return s.artifacts.reduce((n, a) => n + a.data_base64.length, 0);
}

export function canAddArtifact(s: CaptureSession, kind: StoredArtifact["kind"], base64Length: number): string | null {
  const max = kind === "screenshot" ? LIMITS.screenshots : LIMITS.domSnapshots;
  if (s.artifacts.filter((a) => a.kind === kind).length >= max) {
    return `limit of ${max} ${kind === "screenshot" ? "screenshots" : "DOM snapshots"} per capture reached`;
  }
  if (artifactBytes(s) + base64Length > LIMITS.artifactBytes) {
    return "capture buffer is full (in-memory limit); export or discard first";
  }
  return null;
}

export function addArtifact(s: CaptureSession, artifact: StoredArtifact, now: number): string | null {
  const blocked = canAddArtifact(s, artifact.kind, artifact.data_base64.length);
  if (blocked) {
    s.dropped.artifacts += 1;
    return blocked;
  }
  s.artifacts.push(artifact);
  addMarker(s, now, artifact.kind === "screenshot" ? "screenshot" : "marker", [`sha256:${artifact.sha256}`]);
  return null;
}

export function transition(s: CaptureSession, to: "recording" | "paused" | "stopped", now: number): boolean {
  const allowed: Record<CaptureSession["state"], CaptureSession["state"][]> = {
    recording: ["paused", "stopped"],
    paused: ["recording", "stopped"],
    stopped: [],
  };
  if (!allowed[s.state].includes(to)) return false;
  s.state = to;
  touch(s, now);
  return true;
}

export interface SessionSummary {
  state: CaptureSession["state"];
  origins: string[];
  events: number;
  network: number;
  console: number;
  screenshots: number;
  dom_snapshots: number;
  redactions: number;
  out_of_scope_dropped: number;
  expires_in_s: number;
}

export function summarize(s: CaptureSession, now: number): SessionSummary {
  return {
    state: s.state,
    origins: [...s.origin_allowlist],
    events: s.events.length,
    network: s.network.length,
    console: s.console.length,
    screenshots: s.artifacts.filter((a) => a.kind === "screenshot").length,
    dom_snapshots: s.artifacts.filter((a) => a.kind === "dom_snapshot").length,
    redactions: Object.values(s.redactions).reduce((a, b) => a + b, 0),
    out_of_scope_dropped: s.dropped.out_of_scope,
    expires_in_s: Math.max(0, Math.round((s.last_activity_ms + s.ttl_ms - now) / 1000)),
  };
}
