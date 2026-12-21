// SPDX-License-Identifier: Apache-2.0
import type { EventSourceFactory, EventSourceLike } from "@/lib/api/events";
import type { RunEventOut } from "@/lib/api/types";

/** Controllable EventSource double (jsdom has no EventSource). */
export class FakeEventSource implements EventSourceLike {
  static instances: FakeEventSource[] = [];
  readyState = 0;
  onopen: EventSourceLike["onopen"] = null;
  onerror: EventSourceLike["onerror"] = null;
  closed = false;
  private listeners = new Map<string, Array<(ev: MessageEvent) => void>>();

  constructor(readonly url: string) {
    FakeEventSource.instances.push(this);
  }

  addEventListener(type: string, listener: (ev: MessageEvent) => void): void {
    this.listeners.set(type, [...(this.listeners.get(type) ?? []), listener]);
  }

  close(): void {
    this.closed = true;
    this.readyState = 2;
  }

  open(): void {
    this.readyState = 1;
    this.onopen?.call(this as unknown as EventSource, new Event("open"));
  }

  emit(event: RunEventOut, type = "message"): void {
    const message = new MessageEvent(type, { data: JSON.stringify(event), lastEventId: String(event.seq) });
    for (const listener of this.listeners.get(type) ?? []) listener(message);
  }

  fail(permanently = true): void {
    if (permanently) this.readyState = 2;
    this.onerror?.call(this as unknown as EventSource, new Event("error"));
  }

  static reset(): void {
    FakeEventSource.instances = [];
  }

  static latest(): FakeEventSource {
    const last = FakeEventSource.instances[FakeEventSource.instances.length - 1];
    if (!last) throw new Error("no EventSource was opened");
    return last;
  }
}

export const fakeEventSourceFactory: EventSourceFactory = (url) => new FakeEventSource(url);
