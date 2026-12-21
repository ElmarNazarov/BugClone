// SPDX-License-Identifier: Apache-2.0
/** SSE decoding and run-event streaming with Last-Event-ID resume (NFR-04). */
import { describe, expect, it } from "vitest";
import { InvalidResponseError, SSEDecoder, ServerUnavailableError, iterSSE, type RunEventOut } from "../src/index.js";
import { FakeFetch, P, brokenSse, envelope, json, makeClient, netError, sse } from "./helpers.js";

function streamOf(...chunks: string[]): ReadableStream<Uint8Array> {
  const encoder = new TextEncoder();
  return new ReadableStream({
    start(controller) {
      for (const chunk of chunks) controller.enqueue(encoder.encode(chunk));
      controller.close();
    },
  });
}

async function collect<T>(iterable: AsyncIterable<T>): Promise<T[]> {
  const out: T[] = [];
  for await (const item of iterable) out.push(item);
  return out;
}

describe("SSE decoder", () => {
  it("handles multi-line data, comments, ids, retry and custom events", () => {
    const decoder = new SSEDecoder();
    const lines = [": keep-alive", "event: progress", "id: 7", "retry: 1500", "data: line one", "data: line two", ""];
    const events = lines.map((l) => decoder.feed(l)).filter((e) => e !== undefined);
    expect(events).toEqual([{ event: "progress", data: "line one\nline two", id: "7", retry: 1500 }]);
    expect(decoder.lastEventId).toBe("7");
    expect(decoder.feed("data:no-space")).toBeUndefined();
    expect(decoder.feed("")).toMatchObject({ event: "message", data: "no-space", id: "7" });
  });

  it("ignores ids containing NUL and non-numeric retry", () => {
    const decoder = new SSEDecoder();
    decoder.feed("id: a\u0000b");
    decoder.feed("retry: soon");
    decoder.feed("data: x");
    expect(decoder.feed("")).toEqual({ event: "message", data: "x", id: undefined, retry: undefined });
  });

  it("enforces the event size limit", () => {
    const decoder = new SSEDecoder(10);
    expect(() => decoder.feed(`data: ${"x".repeat(20)}`)).toThrow(/size limit/u);
  });

  it("splits CRLF, CR and LF across chunk boundaries (including multi-byte UTF-8)", async () => {
    const encoded = new TextEncoder().encode("data: é\r\n\r\ndata: b\r\rdata: c\n\n");
    const parts = [encoded.slice(0, 7), encoded.slice(7, 9), encoded.slice(9)];
    const stream = new ReadableStream<Uint8Array>({
      start(controller) {
        for (const part of parts) controller.enqueue(part);
        controller.close();
      },
    });
    const events = await collect(iterSSE(stream));
    expect(events.map((e) => e.data)).toEqual(["é", "b", "c"]);
    expect((await collect(iterSSE(streamOf("data: tail")))).length).toBe(0);
  });
});

describe("streamEvents", () => {
  it("yields events in order and stops at run_terminal", async () => {
    const fake = new FakeFetch();
    fake.on("GET", "/api/v1/runs/r1/events", sse([P.event(1), P.event(2), P.event(3, "run_terminal"), P.event(4)]));
    const events = await collect(makeClient(fake).events("r1"));
    expect(events.map((e) => e.seq)).toEqual([1, 2, 3]);
    expect(fake.calls[0]!.headers.get("accept")).toBe("text/event-stream");
    expect(fake.calls[0]!.headers.get("last-event-id")).toBe("0");
  });

  it("resumes with Last-Event-ID after a dropped connection and drops duplicates", async () => {
    const fake = new FakeFetch();
    const route = fake.on(
      "GET",
      "/api/v1/runs/r1/events",
      brokenSse([P.event(1), P.event(2)]),
      sse([P.event(2), P.event(3), P.event(4, "run_terminal")]),
    );
    const events = await collect(makeClient(fake).streamEvents("r1"));
    expect(events.map((e) => e.seq)).toEqual([1, 2, 3, 4]);
    expect(route.calls.map((c) => c.headers.get("last-event-id"))).toEqual([null, "2"]);
  });

  it("reconnects after 5xx and honours the server retry hint", async () => {
    const fake = new FakeFetch();
    fake.on(
      "GET",
      "/api/v1/runs/r1/events",
      envelope("BACKEND_UNAVAILABLE", "restarting", {}, 503),
      sse([P.event(1, "run_terminal")], "retry: 2500\n\n"),
    );
    const client = makeClient(fake);
    expect((await collect(client.streamEvents("r1", { reconnectDelayMs: 50 }))).map((e) => e.seq)).toEqual([1]);
  });

  it("catches up through the JSON endpoint when the resume cursor expired", async () => {
    const fake = new FakeFetch();
    const stream = fake.on("GET", "/api/v1/runs/r1/events", (req) => {
      if (req.headers.get("accept") === "text/event-stream") return envelope("CONFLICT", "cursor expired", {}, 410);
      expect(req.url.searchParams.get("after")).toBe("5");
      return json([P.event(6), P.event(7, "run_terminal")]);
    });
    const events = await collect(makeClient(fake).streamEvents("r1", { after: 5 }));
    expect(events.map((e) => e.seq)).toEqual([6, 7]);
    expect(stream.calls).toHaveLength(2);
  });

  it("polls when the server answers with JSON instead of SSE", async () => {
    const fake = new FakeFetch();
    fake.on(
      "GET",
      "/api/v1/runs/r1/events",
      json({ items: [P.event(2), P.event(1)] }),
      json([P.event(3, "run_terminal")]),
    );
    fake.on("GET", "/api/v1/runs/r1", json({ ...P.run, status: "SEARCHING", next_poll_seconds: 3 }));
    const events = await collect(makeClient(fake).streamEvents("r1"));
    expect(events.map((e) => e.seq)).toEqual([1, 2, 3]);
  });

  it("stops when the stream closes and the run is already terminal", async () => {
    const fake = new FakeFetch();
    fake.on("GET", "/api/v1/runs/r1/events", (req) =>
      req.headers.get("accept") === "text/event-stream" ? sse([P.event(1)]) : json([P.event(1), P.event(2)]),
    );
    fake.on("GET", "/api/v1/runs/r1", json({ ...P.run, status: "COMPLETED" }));
    const events = await collect(makeClient(fake).streamEvents("r1"));
    expect(events.map((e) => e.seq)).toEqual([1, 2]);
  });

  it("[NFR-04] [FR-39] the terminal catch-up reads every event page", async () => {
    const fake = new FakeFetch();
    const pages = fake.on("GET", "/api/v1/runs/r1/events", (req) => {
      if (req.headers.get("accept") === "text/event-stream") return sse([P.event(1)]);
      expect(req.url.searchParams.get("limit")).toBe("1000");
      return req.url.searchParams.get("after") === "1"
        ? json({ items: [P.event(2), P.event(3)], next_cursor: "3" })
        : json({ items: [P.event(4, "run_terminal")], next_cursor: null });
    });
    fake.on("GET", "/api/v1/runs/r1", json({ ...P.run, status: "COMPLETED" }));
    const events = await collect(makeClient(fake).streamEvents("r1"));
    expect(events.map((e) => e.seq)).toEqual([1, 2, 3, 4]);
    expect(pages.calls.map((c) => c.url.searchParams.get("after"))).toEqual([null, "1", "3"]);
  });

  it("follow=false returns when the server closes the stream", async () => {
    const fake = new FakeFetch();
    fake.on("GET", "/api/v1/runs/r1/events", sse([P.event(1)]));
    expect((await collect(makeClient(fake).events("r1", { follow: false }))).length).toBe(1);
  });

  it("gives up after maxReconnects", async () => {
    const fake = new FakeFetch();
    fake.on("GET", "/api/v1/runs/r1/events", netError("ECONNREFUSED"));
    await expect(collect(makeClient(fake).streamEvents("r1", { maxReconnects: 2 }))).rejects.toBeInstanceOf(
      ServerUnavailableError,
    );
    expect(fake.calls).toHaveLength(3);
  });

  it("rejects malformed events", async () => {
    const fake = new FakeFetch();
    fake.on(
      "GET",
      "/api/v1/runs/r1/events",
      new Response('data: {"oops": true}\n\n', { headers: { "content-type": "text/event-stream" } }),
    );
    await expect(collect(makeClient(fake).streamEvents("r1"))).rejects.toBeInstanceOf(InvalidResponseError);
  });

  it("can be cancelled with an AbortSignal", async () => {
    const fake = new FakeFetch();
    const controller = new AbortController();
    fake.on("GET", "/api/v1/runs/r1/events", sse([P.event(1), P.event(2)]));
    const seen: RunEventOut[] = [];
    await expect(
      (async () => {
        for await (const event of makeClient(fake).streamEvents("r1", { signal: controller.signal })) {
          seen.push(event);
          controller.abort(new DOMException("stop", "AbortError"));
          throw controller.signal.reason;
        }
      })(),
    ).rejects.toMatchObject({ name: "AbortError" });
    expect(seen).toHaveLength(1);
  });
});
