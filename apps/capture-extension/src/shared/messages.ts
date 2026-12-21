// SPDX-License-Identifier: Apache-2.0
/** Message protocol between page hook, content script, background and extension pages. */
import type { CaptureEvent, CaptureSession, ConsoleRecord, NetworkRecord } from "./types.js";

export type EventDraft = Omit<CaptureEvent, "event_id">;

export type CaptureItem =
  | { kind: "event"; event: EventDraft }
  | { kind: "network"; event: EventDraft; record: Omit<NetworkRecord, "event_id"> }
  | { kind: "console"; event: EventDraft; record: Omit<ConsoleRecord, "event_id"> };

/** Raw observations posted by the MAIN-world page hook (validated and redacted by the content script). */
export interface HookNetwork {
  kind: "fetch" | "xhr" | "resource" | "navigation";
  method: string;
  url: string;
  status: number | null;
  start_epoch_ms: number;
  duration_ms: number | null;
  error: string | null;
  initiator: string | null;
  response_shape: unknown;
}

export interface HookConsole {
  kind: "console" | "error" | "rejection";
  message: string;
  error_class: string;
  source: string | null;
  epoch_ms: number;
}

export type HookPayload = { type: "network"; data: HookNetwork } | { type: "console"; data: HookConsole };

export const HOOK_SOURCE = "bugclone-capture-hook";
export const CONTENT_SOURCE = "bugclone-capture-content";

/** Content script <- background. */
export type ContentCommand =
  | {
      type: "content/configure";
      session_id: string;
      nonce: string;
      started_epoch_ms: number;
      allowlist: string[];
      state: "recording" | "paused";
    }
  | { type: "content/state"; state: "recording" | "paused" | "stopped" }
  | { type: "content/dom-snapshot" }
  | { type: "content/sensitive-rects" }
  | { type: "content/indicator"; visible: boolean };

/** Background <- content script / extension pages. */
export type BackgroundRequest =
  | { type: "capture/items"; session_id: string; items: CaptureItem[]; redactions: Record<string, number> }
  | { type: "capture/stop-from-page"; session_id: string }
  | { type: "session/get"; tab_id: number }
  | { type: "session/list" }
  | { type: "session/start"; tab_id: number; window_id: number; url: string }
  | { type: "session/pause"; tab_id: number }
  | { type: "session/resume"; tab_id: number }
  | { type: "session/stop"; tab_id: number }
  | { type: "session/discard"; tab_id: number }
  | { type: "session/marker"; tab_id: number }
  | { type: "session/screenshot"; tab_id: number; window_id: number }
  | { type: "session/dom-snapshot"; tab_id: number };

export type BackgroundResponse =
  | { ok: true; session?: CaptureSession | null; sessions?: CaptureSession[]; detail?: string }
  | { ok: false; error: string };
