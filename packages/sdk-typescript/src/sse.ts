// SPDX-License-Identifier: Apache-2.0
/** Server-Sent Events decoding (WHATWG HTML "event stream interpretation"). */

export const MAX_EVENT_BYTES = 1024 * 1024;

export interface SSEEvent {
  event: string;
  data: string;
  id: string | undefined;
  retry: number | undefined;
}

/** Incremental line decoder. Feed lines without their terminators; an empty line dispatches. */
export class SSEDecoder {
  lastEventId: string | undefined;
  private eventType = "";
  private data: string[] = [];
  private size = 0;
  private retry: number | undefined;

  constructor(private readonly maxEventBytes: number = MAX_EVENT_BYTES) {}

  feed(line: string): SSEEvent | undefined {
    if (line === "") return this.dispatch();
    if (line.startsWith(":")) return undefined;
    const colon = line.indexOf(":");
    const field = colon === -1 ? line : line.slice(0, colon);
    let value = colon === -1 ? "" : line.slice(colon + 1);
    if (value.startsWith(" ")) value = value.slice(1);
    switch (field) {
      case "event":
        this.eventType = value;
        break;
      case "data":
        this.size += value.length + 1;
        if (this.size > this.maxEventBytes) throw new RangeError("SSE event exceeds the size limit");
        this.data.push(value);
        break;
      case "id":
        if (!value.includes("\u0000")) this.lastEventId = value;
        break;
      case "retry":
        if (/^\d+$/u.test(value)) this.retry = Number(value);
        break;
      default:
        break;
    }
    return undefined;
  }

  private dispatch(): SSEEvent | undefined {
    const retry = this.retry;
    this.retry = undefined;
    if (this.data.length === 0) {
      this.eventType = "";
      this.size = 0;
      return retry === undefined ? undefined : { event: "", data: "", id: this.lastEventId, retry };
    }
    const event: SSEEvent = {
      event: this.eventType || "message",
      data: this.data.join("\n"),
      id: this.lastEventId,
      retry,
    };
    this.eventType = "";
    this.data = [];
    this.size = 0;
    return event;
  }
}

/** Split a byte stream into lines (CRLF, CR or LF), decoding UTF-8 incrementally. */
export async function* iterLines(
  stream: ReadableStream<Uint8Array>,
  maxLineBytes: number = MAX_EVENT_BYTES,
): AsyncGenerator<string> {
  const reader = stream.getReader();
  const decoder = new TextDecoder("utf-8");
  let buffer = "";
  let pendingCR = false;
  try {
    for (;;) {
      const { done, value } = await reader.read();
      buffer += done ? decoder.decode() : decoder.decode(value, { stream: true });
      let start = 0;
      for (let i = 0; i < buffer.length; i++) {
        const ch = buffer[i];
        if (pendingCR) {
          pendingCR = false;
          if (ch === "\n") {
            start = i + 1;
            continue;
          }
        }
        if (ch === "\n" || ch === "\r") {
          yield buffer.slice(start, i);
          start = i + 1;
          pendingCR = ch === "\r";
        }
      }
      buffer = buffer.slice(start);
      if (buffer.length > maxLineBytes) throw new RangeError("SSE line exceeds the size limit");
      if (done) {
        if (buffer.length > 0) yield buffer;
        return;
      }
    }
  } finally {
    void reader.cancel().catch(() => undefined);
    reader.releaseLock();
  }
}

/** Decode SSE events from a response body. */
export async function* iterSSE(
  stream: ReadableStream<Uint8Array>,
  maxEventBytes: number = MAX_EVENT_BYTES,
): AsyncGenerator<SSEEvent> {
  const decoder = new SSEDecoder(maxEventBytes);
  for await (const line of iterLines(stream, maxEventBytes)) {
    const event = decoder.feed(line);
    if (event !== undefined) yield event;
  }
}
