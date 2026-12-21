// SPDX-License-Identifier: Apache-2.0
import { BugCloneClient, type ClientOptions } from "../src/index.js";

export const BASE = "http://127.0.0.1:7460";
export const API = `${BASE}/api/v1`;
export const NOW = "2026-12-20T00:00:00Z";

export interface Recorded {
  method: string;
  url: URL;
  headers: Headers;
  body: string;
  raw: Request;
}

type Reply = Response | Error | ((req: Recorded) => Response | Error | Promise<Response | Error>);

interface Route {
  method: string;
  path: string | RegExp;
  replies: Reply[];
  calls: Recorded[];
}

/** A tiny fetch double: routes match method + path, replies are consumed in order (last repeats). */
export class FakeFetch {
  readonly calls: Recorded[] = [];
  private readonly routes: Route[] = [];

  on(method: string, path: string | RegExp, ...replies: Reply[]): Route {
    const route: Route = { method, path, replies, calls: [] };
    this.routes.unshift(route);
    return route;
  }

  readonly fetch: typeof globalThis.fetch = async (input, init) => {
    const request = new Request(input, init);
    const recorded: Recorded = {
      method: request.method,
      url: new URL(request.url),
      headers: request.headers,
      body: request.body ? await request.clone().text() : "",
      raw: request,
    };
    this.calls.push(recorded);
    const path = recorded.url.pathname;
    const route = this.routes.find(
      (r) => r.method === recorded.method && (typeof r.path === "string" ? r.path === path : r.path.test(path)),
    );
    if (!route) throw new Error(`unexpected request ${recorded.method} ${recorded.url}`);
    route.calls.push(recorded);
    const shifted = route.replies.length > 1;
    const reply = shifted ? route.replies.shift()! : route.replies[0]!;
    const value = typeof reply === "function" ? await reply(recorded) : reply;
    if (value instanceof Error) throw value;
    // A one-shot reply is handed over as is (streams stay un-teed); the repeating last reply is cloned.
    return shifted || typeof reply === "function" ? value : value.clone();
  };
}

export function json(body: unknown, status = 200, headers: Record<string, string> = {}): Response {
  return new Response(JSON.stringify(body), {
    status,
    headers: { "content-type": "application/json", ...headers },
  });
}

export function envelope(
  code: string,
  message = "nope",
  details: Record<string, unknown> = {},
  status = 400,
): Response {
  return json({ error: { code, message, request_id: "req-9", details } }, status);
}

export function sse(events: Array<Record<string, unknown>>, extra = ""): Response {
  const text = events.map((e) => `id: ${String(e["seq"])}\ndata: ${JSON.stringify(e)}\n\n`).join("") + extra;
  return new Response(text, { status: 200, headers: { "content-type": "text/event-stream" } });
}

/** An SSE body that delivers `events` and then fails mid-stream (connection drop). */
export function brokenSse(events: Array<Record<string, unknown>>): Response {
  const text = events.map((e) => `id: ${String(e["seq"])}\ndata: ${JSON.stringify(e)}\n\n`).join("");
  const bytes = new TextEncoder().encode(text);
  let sent = false;
  const stream = new ReadableStream<Uint8Array>({
    pull(controller) {
      if (!sent) {
        sent = true;
        controller.enqueue(bytes);
        return;
      }
      controller.error(new TypeError("terminated"));
    },
  });
  return new Response(stream, { status: 200, headers: { "content-type": "text/event-stream" } });
}

export function netError(code: string): Error {
  return Object.assign(new TypeError("fetch failed"), { cause: Object.assign(new Error(code), { code }) });
}

export const sleeps: number[] = [];

export function makeClient(fake: FakeFetch, options: ClientOptions = {}): BugCloneClient {
  sleeps.length = 0;
  return new BugCloneClient({
    baseUrl: BASE,
    token: "t-test",
    fetch: fake.fetch,
    sleep: async (ms) => {
      sleeps.push(ms);
    },
    retry: { jitter: false },
    ...options,
  });
}

export const P = {
  project: {
    id: "p1",
    slug: "demo",
    name: "demo",
    status: "ACTIVE",
    policy_version: 1,
    owner_id: "u1",
    created_at: NOW,
    version: 3,
  },
  case: {
    id: "c1",
    project_id: "p1",
    title: "Overshipment",
    state: "DRAFT",
    created_by: "u1",
    created_at: NOW,
    updated_at: NOW,
  },
  run: {
    id: "r1",
    case_id: "c1",
    project_id: "p1",
    kind: "reproduce",
    status: "QUEUED",
    workflow_id: "wf-1",
    created_by: "u1",
    created_at: NOW,
    next_poll_seconds: 1,
  },
  approval: {
    id: "ap1",
    project_id: "p1",
    approval_type: "EXPORT_CAPSULE",
    scope: { approval_type: "EXPORT_CAPSULE", project_id: "p1", spec_hash: "sha256:00", action: "export" },
    scope_hash: "sha256:abc",
    status: "PENDING",
    requested_by: "u1",
    created_at: NOW,
    expires_at: NOW,
  },
  capsule: {
    id: "cap1",
    case_id: "c1",
    run_id: "r1",
    variant: "SOURCE_REFERENCE",
    verification_state: "VERIFIED",
    export_gate: "PASSED",
    created_at: NOW,
    artifact_id: "a9",
  },
  campaign: {
    id: "cm1",
    project_id: "p1",
    status: "EXPLORING",
    spec: { project_id: "p1", source_ref: "s1" },
    spec_hash: "sha256:22",
    created_by: "u1",
    created_at: NOW,
  },
  artifact: {
    id: "a1",
    project_id: "p1",
    sha256: "0".repeat(64),
    media_type: "image/png",
    bytes: 4,
    role: "screenshot",
    status: "VALIDATED",
    created_at: NOW,
  },
  event: (seq: number, eventType = "stage_started"): Record<string, unknown> => ({
    run_id: "r1",
    seq,
    event_type: eventType,
    occurred_at: NOW,
    payload: {},
  }),
  page: (...items: unknown[]): Record<string, unknown> => ({ items, next_cursor: null }),
};
