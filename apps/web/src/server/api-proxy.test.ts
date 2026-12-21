// SPDX-License-Identifier: Apache-2.0
// @vitest-environment node
import { describe, expect, it, vi } from "vitest";

import { buildUpstreamUrl, isSafeSegment, proxyRequest } from "@/server/api-proxy";
import { getConfig } from "@/server/config";

const config = getConfig({ BUGCLONE_API_URL: "http://127.0.0.1:59999" });
const ORIGIN = "http://localhost:7999";

function request(path: string, init: RequestInit & { cookie?: string | null; origin?: string | null } = {}) {
  const headers = new Headers(init.headers);
  headers.set("host", "localhost:7999");
  if (init.cookie !== null) headers.set("cookie", init.cookie ?? "bc_session=tok_abc123; other=1");
  if (init.origin) headers.set("origin", init.origin);
  return new Request(`${ORIGIN}/api/proxy/${path}`, { ...init, headers });
}

function upstream(body: BodyInit | null, init: ResponseInit = {}) {
  return vi.fn<typeof fetch>().mockResolvedValue(new Response(body, init));
}

describe("same-origin API proxy (NFR-25, TH-07, §10.3 no token in browser JS)", () => {
  it("NFR-25: attaches the bearer token from the httpOnly cookie and drops browser cookies", async () => {
    const fetchMock = upstream(JSON.stringify({ items: [] }), { status: 200, headers: { "content-type": "application/json" } });
    const response = await proxyRequest(request("projects?limit=5", { headers: { accept: "application/json", "x-evil": "1" } }), ["projects"], {
      config,
      fetch: fetchMock,
    });
    expect(response.status).toBe(200);
    const [url, init] = fetchMock.mock.calls[0]!;
    expect(url).toBe("http://127.0.0.1:59999/api/v1/projects?limit=5");
    const headers = new Headers(init?.headers);
    expect(headers.get("authorization")).toBe("Bearer tok_abc123");
    expect(headers.get("cookie")).toBeNull();
    expect(headers.get("x-evil")).toBeNull();
    expect(headers.get("x-request-id")).toBeTruthy();
    expect(init?.redirect).toBe("manual");
  });

  it("NFR-25: rejects requests without a session cookie with the error envelope", async () => {
    const fetchMock = upstream(null);
    const response = await proxyRequest(request("projects", { cookie: null }), ["projects"], { config, fetch: fetchMock });
    expect(response.status).toBe(401);
    expect(await response.json()).toMatchObject({ error: { code: "UNAUTHENTICATED" } });
    expect(fetchMock).not.toHaveBeenCalled();
  });

  it("TH-07: refuses traversal and encoded path segments before contacting the API", async () => {
    for (const segments of [["..", "admin"], ["projects", "a/b"], ["a%2Fb"], ["x\\y"], [], ["ok", "."]]) {
      const fetchMock = upstream(null);
      const response = await proxyRequest(request("x"), segments, { config, fetch: fetchMock });
      expect(response.status).toBe(400);
      expect(fetchMock).not.toHaveBeenCalled();
    }
    expect(isSafeSegment("run_01HZ")).toBe(true);
    expect(buildUpstreamUrl("http://a/api/v1", ["cases", "c 1"], "")).toBe("http://a/api/v1/cases/c%201");
  });

  it("TH-15: rejects cross-site mutations (CSRF) but allows same-origin ones", async () => {
    const fetchMock = upstream(JSON.stringify({ id: "p" }), { status: 201, headers: { "content-type": "application/json" } });
    const crossSite = await proxyRequest(
      request("projects", { method: "POST", body: "{}", origin: "https://evil.example" }),
      ["projects"],
      { config, fetch: fetchMock },
    );
    expect(crossSite.status).toBe(403);
    const noOrigin = await proxyRequest(request("projects", { method: "POST", body: "{}" }), ["projects"], { config, fetch: fetchMock });
    expect(noOrigin.status).toBe(403);
    expect(fetchMock).not.toHaveBeenCalled();

    const sameOrigin = await proxyRequest(
      request("projects", { method: "POST", body: '{"name":"x"}', origin: ORIGIN, headers: { "content-type": "application/json", "idempotency-key": "k1" } }),
      ["projects"],
      { config, fetch: fetchMock },
    );
    expect(sameOrigin.status).toBe(201);
    const init = fetchMock.mock.calls[0]![1]!;
    expect(new Headers(init.headers).get("idempotency-key")).toBe("k1");
    expect(init.method).toBe("POST");
  });

  it("NFR-25: never relays upstream Set-Cookie and clears the session when the API answers 401", async () => {
    const fetchMock = upstream(JSON.stringify({ error: { code: "UNAUTHENTICATED", message: "expired" } }), {
      status: 401,
      headers: { "content-type": "application/json", "set-cookie": "upstream=1" },
    });
    const response = await proxyRequest(request("me"), ["me"], { config, fetch: fetchMock });
    expect(response.status).toBe(401);
    const setCookie = response.headers.get("set-cookie") ?? "";
    expect(setCookie).not.toContain("upstream=1");
    expect(setCookie).toContain("bc_session=;");
    expect(setCookie).toContain("Max-Age=0");
  });

  it("FR-39: streams SSE with buffering disabled", async () => {
    const fetchMock = upstream("id: 1\ndata: {}\n\n", { status: 200, headers: { "content-type": "text/event-stream", "content-length": "18" } });
    const response = await proxyRequest(request("runs/r1/events", { headers: { "last-event-id": "7" } }), ["runs", "r1", "events"], {
      config,
      fetch: fetchMock,
    });
    expect(response.headers.get("content-type")).toBe("text/event-stream");
    expect(response.headers.get("cache-control")).toBe("no-cache, no-transform");
    expect(response.headers.get("x-accel-buffering")).toBe("no");
    expect(response.headers.get("content-length")).toBeNull();
    expect(new Headers(fetchMock.mock.calls[0]![1]!.headers).get("last-event-id")).toBe("7");
  });

  it("NFR-17: reports an unreachable API as 503 BACKEND_UNAVAILABLE without leaking the token", async () => {
    const fetchMock = vi.fn<typeof fetch>().mockRejectedValue(new TypeError("connect ECONNREFUSED"));
    const response = await proxyRequest(request("projects"), ["projects"], { config, fetch: fetchMock });
    expect(response.status).toBe(503);
    const text = await response.text();
    expect(text).toContain("BACKEND_UNAVAILABLE");
    expect(text).not.toContain("tok_abc123");
  });
});
