// SPDX-License-Identifier: Apache-2.0
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import { subscribeRunEvents, type StreamState } from "@/lib/api/events";
import { type RunEventOut } from "@/lib/api/types";
import { FakeEventSource, fakeEventSourceFactory } from "@/test/fake-event-source";
import { makeEvent } from "@/test/fixtures";

describe("run event stream (FR-39 live progress, §10.1 SSE)", () => {
  beforeEach(() => FakeEventSource.reset());
  afterEach(() => vi.useRealTimers());

  it("FR-39: opens SSE through the same-origin proxy and delivers events in order exactly once", () => {
    const events: number[] = [];
    const states: StreamState[] = [];
    const stop = subscribeRunEvents({
      runId: "run 1",
      eventSourceFactory: fakeEventSourceFactory,
      onEvent: (e) => events.push(e.seq),
      onStateChange: (s) => states.push(s),
      fetchEvents: vi.fn(),
    });
    const es = FakeEventSource.latest();
    expect(new URL(es.url).pathname).toBe("/api/proxy/runs/run%201/events");
    es.open();
    es.emit(makeEvent(1));
    es.emit(makeEvent(2), "stage_progress");
    es.emit(makeEvent(2));
    es.emit(makeEvent(1));
    expect(events).toEqual([1, 2]);
    expect(states).toEqual(["connecting", "live"]);
    stop();
    expect(es.closed).toBe(true);
  });

  it("FR-39: ignores malformed frames", () => {
    const onEvent = vi.fn();
    subscribeRunEvents({ runId: "r", eventSourceFactory: fakeEventSourceFactory, onEvent, fetchEvents: vi.fn() });
    const es = FakeEventSource.latest();
    es.emit({ nonsense: true } as unknown as RunEventOut);
    expect(onEvent).not.toHaveBeenCalled();
  });

  it("FR-39: run_terminal closes the stream", () => {
    const states: StreamState[] = [];
    subscribeRunEvents({
      runId: "r",
      eventSourceFactory: fakeEventSourceFactory,
      onEvent: () => undefined,
      onStateChange: (s) => states.push(s),
      fetchEvents: vi.fn(),
    });
    const es = FakeEventSource.latest();
    es.open();
    es.emit(makeEvent(5, { event_type: "run_terminal", state: "COMPLETED" }));
    expect(es.closed).toBe(true);
    expect(states.at(-1)).toBe("closed");
  });

  it("FR-39: falls back to JSON polling (?after=N) when SSE fails, then retries SSE", async () => {
    vi.useFakeTimers();
    const fetchEvents = vi
      .fn()
      .mockResolvedValueOnce({ items: [makeEvent(3), makeEvent(2)], next_cursor: null })
      .mockResolvedValue({ items: [], next_cursor: null });
    const delivered: number[] = [];
    const states: StreamState[] = [];
    const stop = subscribeRunEvents({
      runId: "r",
      after: 1,
      eventSourceFactory: fakeEventSourceFactory,
      onEvent: (e) => delivered.push(e.seq),
      onStateChange: (s) => states.push(s),
      fetchEvents,
      pollIntervalMs: 1000,
      sseRetryMs: 5000,
    });
    FakeEventSource.latest().fail();
    await vi.advanceTimersByTimeAsync(0);
    expect(fetchEvents).toHaveBeenCalledWith("r", 1, expect.any(AbortSignal));
    expect(delivered).toEqual([2, 3]);
    await vi.advanceTimersByTimeAsync(1000);
    expect(fetchEvents).toHaveBeenLastCalledWith("r", 3, expect.any(AbortSignal));
    await vi.advanceTimersByTimeAsync(5000);
    expect(FakeEventSource.instances).toHaveLength(2);
    expect(states).toEqual(["connecting", "polling", "connecting"]);
    stop();
  });

  it("FR-39: polls directly when EventSource is unavailable", async () => {
    vi.useFakeTimers();
    const fetchEvents = vi.fn().mockResolvedValue({ items: [makeEvent(1)], next_cursor: null });
    const states: StreamState[] = [];
    const stop = subscribeRunEvents({
      runId: "r",
      eventSourceFactory: null,
      onEvent: () => undefined,
      onStateChange: (s) => states.push(s),
      fetchEvents,
      pollIntervalMs: 500,
    });
    await vi.advanceTimersByTimeAsync(1600);
    expect(states).toEqual(["polling"]);
    expect(fetchEvents.mock.calls.length).toBeGreaterThanOrEqual(3);
    stop();
    const calls = fetchEvents.mock.calls.length;
    await vi.advanceTimersByTimeAsync(2000);
    expect(fetchEvents.mock.calls.length).toBe(calls);
  });

  it("FR-39: transient SSE errors keep the connection (browser reconnects with Last-Event-ID)", () => {
    const states: StreamState[] = [];
    subscribeRunEvents({
      runId: "r",
      eventSourceFactory: fakeEventSourceFactory,
      onEvent: () => undefined,
      onStateChange: (s) => states.push(s),
      fetchEvents: vi.fn(),
    });
    const es = FakeEventSource.latest();
    es.open();
    es.fail(false);
    expect(states).toEqual(["connecting", "live", "connecting"]);
    expect(FakeEventSource.instances).toHaveLength(1);
  });
});
