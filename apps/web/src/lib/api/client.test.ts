// SPDX-License-Identifier: Apache-2.0
import { describe, expect, it, vi } from "vitest";

import { ApiError, UNAUTHENTICATED_EVENT, apiRequest, asPage, proxyUrl } from "@/lib/api/client";
import { api } from "@/lib/api/endpoints";
import { api as route, envelope, http, HttpResponse, server } from "@/test/server";

describe("API client (FR-40 REST parity, guide §7 error envelope)", () => {
  it("FR-40: builds same-origin proxy URLs and drops empty query values", () => {
    const url = new URL(proxyUrl("/projects/p 1/cases", { limit: 20, cursor: undefined, state: "" }));
    expect(url.pathname).toBe("/api/proxy/projects/p%201/cases");
    expect(url.searchParams.get("limit")).toBe("20");
    expect(url.searchParams.has("cursor")).toBe(false);
    expect(url.searchParams.has("state")).toBe(false);
  });

  it("TH-11: maps 403 APPROVAL_REQUIRED to an ApiError carrying the approval id", async () => {
    server.use(
      http.post(route("runs/run_1/capsules"), () =>
        envelope(403, "APPROVAL_REQUIRED", "Export needs approval", { approval_id: "apr_9" }),
      ),
    );
    const error = await api.createCapsule("run_1", { idempotency_key: "k1" }).catch((e: unknown) => e);
    expect(error).toBeInstanceOf(ApiError);
    const apiError = error as ApiError;
    expect(apiError.status).toBe(403);
    expect(apiError.isApprovalRequired).toBe(true);
    expect(apiError.approvalId).toBe("apr_9");
    expect(apiError.requestId).toBe("req-test");
  });

  it("FR-40: other error codes never expose an approval id", async () => {
    server.use(http.get(route("cases/x"), () => envelope(403, "FORBIDDEN", "no", { approval_id: "apr_9" })));
    const error = (await api.getCase("x").catch((e: unknown) => e)) as ApiError;
    expect(error.code).toBe("FORBIDDEN");
    expect(error.approvalId).toBeNull();
  });

  it("FR-40: falls back to FastAPI `detail` bodies without the envelope", async () => {
    server.use(http.get(route("cases/y"), () => HttpResponse.json({ detail: "Case missing" }, { status: 404 })));
    const error = (await api.getCase("y").catch((e: unknown) => e)) as ApiError;
    expect(error.code).toBe("NOT_FOUND");
    expect(error.message).toBe("Case missing");
    expect(error.isNotFound).toBe(true);
  });

  it("NFR-25: a 401 broadcasts the unauthenticated event so the shell can redirect to login", async () => {
    const listener = vi.fn();
    window.addEventListener(UNAUTHENTICATED_EVENT, listener);
    server.use(http.get(route("me"), () => envelope(401, "UNAUTHENTICATED", "expired")));
    await expect(api.me()).rejects.toBeInstanceOf(ApiError);
    expect(listener).toHaveBeenCalledTimes(1);
    window.removeEventListener(UNAUTHENTICATED_EVENT, listener);
  });

  it("NFR-15: sends idempotency keys and If-Match versions as headers", async () => {
    const seen: Record<string, string | null> = {};
    server.use(
      http.post(route("projects"), ({ request }) => {
        seen.idem = request.headers.get("idempotency-key");
        return HttpResponse.json({ id: "p" }, { status: 201 });
      }),
      http.patch(route("projects/p"), ({ request }) => {
        seen.ifMatch = request.headers.get("if-match");
        return HttpResponse.json({ id: "p" });
      }),
    );
    await api.createProject({ name: "Demo" }, "idem-123");
    await api.patchProject("p", { name: "Demo 2" }, 7);
    expect(seen).toEqual({ idem: "idem-123", ifMatch: "7" });
  });

  it("FR-40: 204 responses resolve to undefined and non-JSON bodies are rejected", async () => {
    server.use(
      http.delete(route("tokens/t1"), () => new HttpResponse(null, { status: 204 })),
      http.get(route("healthz"), () => new HttpResponse("<html>", { status: 200, headers: { "content-type": "text/html" } })),
    );
    await expect(api.revokeToken("t1")).resolves.toBeUndefined();
    await expect(apiRequest("healthz")).rejects.toMatchObject({ code: "UNEXPECTED_RESPONSE" });
  });

  it("FR-40: cursor pagination accepts Page objects and bare lists", async () => {
    expect(asPage([1, 2])).toEqual({ items: [1, 2], next_cursor: null });
    expect(asPage({ items: [3], next_cursor: "c2" })).toEqual({ items: [3], next_cursor: "c2" });
    expect(asPage(null)).toEqual({ items: [], next_cursor: null });
    let cursor: string | null = null;
    server.use(
      http.get(route("projects"), ({ request }) => {
        cursor = new URL(request.url).searchParams.get("cursor");
        return HttpResponse.json({ items: [], next_cursor: null });
      }),
    );
    await api.listProjects({ cursor: "abc" });
    expect(cursor).toBe("abc");
  });

  it("[FR-40] aborts from another realm stay aborts instead of becoming NETWORK_ERROR", async () => {
    // Regression for 0e211c64eda6: only same-realm DOMException aborts were recognised, so an
    // AbortError from another realm (a plain Error named "AbortError") or a fetch rejection after
    // the caller's signal was aborted surfaced as a NETWORK_ERROR ApiError.
    const fetchSpy = vi.spyOn(globalThis, "fetch");
    try {
      const crossRealm = Object.assign(new Error("The operation was aborted."), { name: "AbortError" });
      fetchSpy.mockRejectedValueOnce(crossRealm);
      const first = await apiRequest("healthz").catch((e: unknown) => e);
      expect(first).toBe(crossRealm);
      expect(first).not.toBeInstanceOf(ApiError);

      const controller = new AbortController();
      controller.abort();
      const rejection = new TypeError("fetch failed");
      fetchSpy.mockRejectedValueOnce(rejection);
      const second = await apiRequest("healthz", { signal: controller.signal }).catch((e: unknown) => e);
      expect(second).toBe(rejection);
      expect(second).not.toBeInstanceOf(ApiError);
    } finally {
      fetchSpy.mockRestore();
    }
  });

  it("FR-40: network failures become NETWORK_ERROR", async () => {
    server.use(http.get(route("projects/z"), () => HttpResponse.error()));
    await expect(api.getProject("z")).rejects.toMatchObject({ code: "NETWORK_ERROR", status: 0 });
  });
});
