// SPDX-License-Identifier: Apache-2.0
import type { CaptureItem, EventDraft } from "../src/shared/messages.js";
import { createSession } from "../src/shared/session.js";
import type { CaptureSession } from "../src/shared/types.js";

export const ORIGIN = "https://app.example.test";
export const T0 = Date.UTC(2026, 11, 20, 9, 0, 0);

export function newSession(overrides: Partial<CaptureSession> = {}): CaptureSession {
  return {
    ...createSession({
      sessionId: "11111111-2222-4333-8444-555555555555",
      tabId: 7,
      origin: ORIGIN,
      now: T0,
      ttlMs: 60 * 60_000,
      browser: "Chrome/143",
      captureJsonShape: false,
    }),
    ...overrides,
  };
}

export function draft(type: EventDraft["type"], relative = 100, extra: Partial<EventDraft> = {}): EventDraft {
  return {
    relative_ms: relative,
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

export function clickItem(relative = 100, locator = "testid=save"): CaptureItem {
  return { kind: "event", event: draft("click", relative, { locator_candidates: [locator], url_pattern: `${ORIGIN}/a` }) };
}

export function networkItem(relative = 200, status = 500): CaptureItem {
  return {
    kind: "network",
    event: draft("network", relative, { method: "GET", status, url_pattern: `${ORIGIN}/api/items/:id` }),
    record: {
      relative_ms: relative,
      kind: "fetch",
      method: "GET",
      url: `${ORIGIN}/api/items/5?page=1`,
      url_pattern: `${ORIGIN}/api/items/:id`,
      cross_origin: false,
      status,
      duration_ms: 12,
      error: null,
      initiator: "fetch",
      response_shape: { id: "number" },
    },
  };
}

export function consoleItem(relative = 300): CaptureItem {
  return {
    kind: "console",
    event: draft("console_error", relative, { error_class: "TypeError" }),
    record: { relative_ms: relative, kind: "console", error_class: "TypeError", message: "x is undefined", source: null },
  };
}
