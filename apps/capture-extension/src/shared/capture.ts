// SPDX-License-Identifier: Apache-2.0
/**
 * Content-side processing (runs in the page's isolated world): converts raw hook observations and
 * user interactions into redacted `CaptureItem`s. Nothing unredacted leaves this module.
 */
import { locatorCandidates } from "./locators.js";
import type { CaptureItem, EventDraft } from "./messages.js";
import { isSensitiveField, maskText, redactUrl, truncate, type RedactionCounter } from "./redact.js";
import { LIMITS, type CaptureEventType } from "./types.js";

export interface ProcessContext {
  allowlist: readonly string[];
  startedEpochMs: number;
  count: RedactionCounter;
  now: () => number;
}

function draft(type: CaptureEventType, relative: number, extra: Partial<EventDraft> = {}): EventDraft {
  return {
    relative_ms: Math.max(0, Math.round(relative)),
    type,
    locator_candidates: [],
    url_pattern: null,
    method: null,
    status: null,
    frame_id: "0",
    error_class: null,
    artifact_refs: [],
    ...extra,
  };
}

const isObj = (v: unknown): v is Record<string, unknown> => typeof v === "object" && v !== null;
const asStr = (v: unknown): string => (typeof v === "string" ? v : "");
const asNum = (v: unknown): number | null => (typeof v === "number" && Number.isFinite(v) ? v : null);

const ERROR_CLASS_RE = /^[A-Za-z_$][A-Za-z0-9_$.]{0,79}$/;

function errorClass(v: unknown, fallback: string): string {
  const s = asStr(v);
  return ERROR_CLASS_RE.test(s) ? s : fallback;
}

/** Convert one message posted by the page hook. Returns null for malformed payloads. */
export function processHookPayload(payload: unknown, ctx: ProcessContext): CaptureItem | null {
  if (!isObj(payload) || !isObj(payload.data)) return null;
  const d = payload.data;
  if (payload.type === "network") {
    const kind = asStr(d.kind);
    if (!["fetch", "xhr", "resource", "navigation"].includes(kind)) return null;
    const rawUrl = asStr(d.url);
    if (!rawUrl) return null;
    const r = redactUrl(rawUrl, ctx.allowlist, ctx.count);
    const method = (asStr(d.method) || "GET").toUpperCase().replace(/[^A-Z]/g, "").slice(0, 10) || "GET";
    const statusRaw = asNum(d.status);
    const status = statusRaw !== null && statusRaw >= 100 && statusRaw <= 999 ? Math.round(statusRaw) : null;
    const start = asNum(d.start_epoch_ms) ?? ctx.now();
    const relative = Math.max(0, start - ctx.startedEpochMs);
    const err = asStr(d.error);
    return {
      kind: "network",
      event: draft("network", relative, { url_pattern: r.pattern, method, status }),
      record: {
        relative_ms: Math.round(relative),
        kind: kind as "fetch" | "xhr" | "resource" | "navigation",
        method,
        url: r.url,
        url_pattern: r.pattern,
        cross_origin: r.crossOrigin,
        status,
        duration_ms: asNum(d.duration_ms) !== null ? Math.max(0, Math.round(asNum(d.duration_ms)!)) : null,
        error: err ? errorClass(err, "NetworkError") : null,
        initiator: asStr(d.initiator).slice(0, 40) || null,
        // shape is structural only (keys + type names); never values
        response_shape: r.crossOrigin ? null : sanitizeShape(d.response_shape, 0, ctx.count),
      },
    };
  }
  if (payload.type === "console") {
    const kind = asStr(d.kind);
    if (!["console", "error", "rejection"].includes(kind)) return null;
    const at = asNum(d.epoch_ms) ?? ctx.now();
    const relative = Math.max(0, at - ctx.startedEpochMs);
    const cls = errorClass(d.error_class, kind === "console" ? "ConsoleError" : "Error");
    const message = truncate(maskText(asStr(d.message), ctx.count), LIMITS.messageChars);
    const rawSource = asStr(d.source);
    const source = rawSource ? redactUrl(rawSource, ctx.allowlist, ctx.count).url : null;
    const type: CaptureEventType = kind === "console" ? "console_error" : "error";
    return {
      kind: "console",
      event: draft(type, relative, { error_class: cls, url_pattern: source ? redactUrl(rawSource, ctx.allowlist).pattern : null }),
      record: {
        relative_ms: Math.round(relative),
        kind: kind as "console" | "error" | "rejection",
        error_class: cls,
        message,
        source,
      },
    };
  }
  if (payload.type === "nav") {
    const url = asStr(d.url);
    if (!url) return null;
    return { kind: "event", event: navigationDraft(url, ctx) };
  }
  return null;
}

const SHAPE_LEAVES = new Set(["string", "number", "boolean", "null", "undefined", "bigint", "\u2026"]);

/**
 * Re-validate a JSON shape computed in the page world: only keys (masked, bounded) and closed-set
 * type names survive, so a page cannot smuggle values through the "shape".
 */
export function sanitizeShape(v: unknown, depth: number, count: RedactionCounter): unknown {
  if (v === null || v === undefined) return null;
  if (depth > 6) return "\u2026";
  if (Array.isArray(v)) return v.length ? [sanitizeShape(v[0], depth + 1, count)] : [];
  if (typeof v === "object") {
    const out: Record<string, unknown> = {};
    for (const k of Object.keys(v).slice(0, 50)) {
      out[truncate(maskText(k, count), 60)] = sanitizeShape((v as Record<string, unknown>)[k], depth + 1, count);
    }
    return out;
  }
  if (typeof v === "string" && SHAPE_LEAVES.has(v)) return v;
  return typeof v === "string" ? "string" : typeof v;
}

export function navigationDraft(url: string, ctx: ProcessContext): EventDraft {
  const r = redactUrl(url, ctx.allowlist, ctx.count);
  return draft("navigation", ctx.now() - ctx.startedEpochMs, { url_pattern: r.crossOrigin ? "[outside origin allowlist]" : r.pattern });
}

/**
 * User step (click / input / submit). Returns null when the step must not be recorded at all:
 * inputs into password/OTP/payment/identity fields (§12.2) - only a redaction counter is kept.
 */
export function userStep(
  type: "click" | "input" | "submit",
  el: Element,
  pageUrl: string,
  ctx: ProcessContext,
): CaptureItem | null {
  if (type === "input" && isSensitiveField(el)) {
    ctx.count("sensitive_field_input");
    return null;
  }
  const page = redactUrl(pageUrl, ctx.allowlist);
  return {
    kind: "event",
    event: draft(type, ctx.now() - ctx.startedEpochMs, {
      locator_candidates: locatorCandidates(el, ctx.count),
      url_pattern: page.crossOrigin ? "[outside origin allowlist]" : page.pattern,
    }),
  };
}
