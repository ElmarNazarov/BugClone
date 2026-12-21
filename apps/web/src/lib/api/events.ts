// SPDX-License-Identifier: Apache-2.0
/**
 * Live run events (§10.1): Server-Sent Events through the same-origin proxy, with automatic
 * reconnect (the browser resends Last-Event-ID, which the proxy forwards) and a JSON polling
 * fallback (`GET /runs/{id}/events?after=N`) when SSE is unavailable or keeps failing.
 * Events are delivered in sequence order exactly once.
 */
import { proxyUrl, seg } from "@/lib/api/client";
import { api } from "@/lib/api/endpoints";
import { RUN_EVENT_TYPES, type Page, type RunEventOut } from "@/lib/api/types";

export type StreamState = "connecting" | "live" | "polling" | "closed";

export interface EventSourceLike {
  readonly readyState: number;
  onopen: ((this: EventSource, ev: Event) => unknown) | null;
  onerror: ((this: EventSource, ev: Event) => unknown) | null;
  addEventListener(type: string, listener: (ev: MessageEvent) => void): void;
  close(): void;
}

export type EventSourceFactory = (url: string) => EventSourceLike;

export interface RunEventStreamOptions {
  runId: string;
  /** Last sequence number already known to the caller. */
  after?: number;
  onEvent: (event: RunEventOut) => void;
  onStateChange?: (state: StreamState) => void;
  /** Defaults to the global EventSource; `null` forces polling. */
  eventSourceFactory?: EventSourceFactory | null;
  fetchEvents?: (runId: string, after: number, signal: AbortSignal) => Promise<Page<RunEventOut>>;
  pollIntervalMs?: number;
  /** How long to stay on polling before trying SSE again. */
  sseRetryMs?: number;
}

const CLOSED = 2;

export function isRunEvent(value: unknown): value is RunEventOut {
  if (!value || typeof value !== "object") return false;
  const v = value as Partial<RunEventOut>;
  return typeof v.seq === "number" && typeof v.event_type === "string" && typeof v.run_id === "string";
}

function defaultFactory(): EventSourceFactory | null {
  if (typeof window === "undefined" || typeof window.EventSource !== "function") return null;
  return (url: string) => new window.EventSource(url) as unknown as EventSourceLike;
}

export function subscribeRunEvents(options: RunEventStreamOptions): () => void {
  const factory = options.eventSourceFactory === undefined ? defaultFactory() : options.eventSourceFactory;
  const fetchEvents =
    options.fetchEvents ?? ((runId: string, after: number, signal: AbortSignal) => api.listRunEvents(runId, after, { signal }));
  const pollMs = options.pollIntervalMs ?? 2000;
  const sseRetryMs = options.sseRetryMs ?? 30_000;

  let lastSeq = options.after ?? 0;
  let stopped = false;
  let terminal = false;
  let state: StreamState | null = null;
  let source: EventSourceLike | null = null;
  let pollTimer: ReturnType<typeof setTimeout> | null = null;
  let retryTimer: ReturnType<typeof setTimeout> | null = null;
  const abort = new AbortController();

  const setState = (next: StreamState) => {
    if (state === next) return;
    state = next;
    options.onStateChange?.(next);
  };

  const finish = () => {
    terminal = true;
    source?.close();
    source = null;
    if (pollTimer) clearTimeout(pollTimer);
    if (retryTimer) clearTimeout(retryTimer);
    setState("closed");
  };

  const deliver = (event: RunEventOut) => {
    if (stopped || event.seq <= lastSeq) return;
    lastSeq = event.seq;
    options.onEvent(event);
    if (event.event_type === "run_terminal") finish();
  };

  const poll = async () => {
    if (stopped || terminal) return;
    try {
      const page = await fetchEvents(options.runId, lastSeq, abort.signal);
      [...page.items].sort((a, b) => a.seq - b.seq).forEach(deliver);
    } catch {
      // transient: keep polling; the UI shows the polling state
    }
    if (!stopped && !terminal && state === "polling") pollTimer = setTimeout(poll, pollMs);
  };

  const startPolling = () => {
    if (stopped || terminal) return;
    setState("polling");
    if (pollTimer) clearTimeout(pollTimer);
    void poll();
    if (factory) {
      if (retryTimer) clearTimeout(retryTimer);
      retryTimer = setTimeout(() => {
        if (!stopped && !terminal) {
          if (pollTimer) clearTimeout(pollTimer);
          openSse();
        }
      }, sseRetryMs);
    }
  };

  const openSse = () => {
    if (!factory || stopped || terminal) return startPolling();
    setState("connecting");
    // A fresh EventSource replays from the start (or from Last-Event-ID on automatic reconnects);
    // already-delivered sequence numbers are skipped by `deliver`.
    let es: EventSourceLike;
    try {
      es = factory(proxyUrl(`runs/${seg(options.runId)}/events`));
    } catch {
      return startPolling();
    }
    source = es;
    const onMessage = (message: MessageEvent) => {
      let parsed: unknown;
      try {
        parsed = JSON.parse(String(message.data));
      } catch {
        return;
      }
      if (isRunEvent(parsed)) deliver(parsed);
    };
    es.addEventListener("message", onMessage);
    for (const type of RUN_EVENT_TYPES) es.addEventListener(type, onMessage);
    es.onopen = () => setState("live");
    es.onerror = () => {
      if (stopped || terminal) return;
      if (es.readyState === CLOSED) {
        es.close();
        if (source === es) source = null;
        startPolling();
      } else {
        setState("connecting");
      }
    };
  };

  openSse();

  return () => {
    stopped = true;
    abort.abort();
    source?.close();
    source = null;
    if (pollTimer) clearTimeout(pollTimer);
    if (retryTimer) clearTimeout(retryTimer);
  };
}
