// SPDX-License-Identifier: Apache-2.0
/** Errors, retries, backoff, idempotency keys and transport security. */
import { describe, expect, it } from "vitest";
import {
  ApprovalInvalidError,
  ApprovalRequiredError,
  BadRequestError,
  BudgetExhaustedError,
  BugCloneApiError,
  BugCloneClient,
  ConflictError,
  ConnectionFailedError,
  ForbiddenError,
  GoneError,
  IdempotencyConflictError,
  InvalidResponseError,
  NotFoundError,
  PayloadTooLargeError,
  PolicyDeniedError,
  RateLimitedError,
  ServerError,
  ServerUnavailableError,
  UnauthenticatedError,
  UnsupportedMediaError,
  ValidationFailedError,
  VersionConflictError,
} from "../src/index.js";
import { FakeFetch, P, envelope, json, makeClient, netError, sleeps } from "./helpers.js";

describe("error envelope mapping", () => {
  it.each([
    ["INVALID_REQUEST", 400, BadRequestError],
    ["UNAUTHENTICATED", 401, UnauthenticatedError],
    ["FORBIDDEN", 403, ForbiddenError],
    ["POLICY_DENIED", 403, PolicyDeniedError],
    ["APPROVAL_EXPIRED", 403, ApprovalInvalidError],
    ["APPROVAL_SCOPE_MISMATCH", 403, ApprovalInvalidError],
    ["NOT_FOUND", 404, NotFoundError],
    ["CONFLICT", 409, ConflictError],
    ["IDEMPOTENCY_CONFLICT", 409, IdempotencyConflictError],
    ["VERSION_CONFLICT", 409, VersionConflictError],
    ["PAYLOAD_TOO_LARGE", 413, PayloadTooLargeError],
    ["UNSUPPORTED_MEDIA", 415, UnsupportedMediaError],
    ["VALIDATION_FAILED", 422, ValidationFailedError],
    ["INTEGRITY_ERROR", 422, ValidationFailedError],
    ["QUOTA_EXCEEDED", 429, RateLimitedError],
    ["BUDGET_EXHAUSTED", 429, BudgetExhaustedError],
    ["ENGINE_ERROR", 500, ServerError],
    ["INTERNAL", 500, ServerError],
  ] as const)("%s (HTTP %i)", async (code, status, cls) => {
    const fake = new FakeFetch();
    fake.on("GET", "/api/v1/cases/c1", envelope(code, "server said no", { field: "x" }, status));
    const error = await makeClient(fake, { retry: { maxRetries: 0 } })
      .getCase("c1")
      .catch((e: unknown) => e);
    expect(error).toBeInstanceOf(cls);
    expect(error).toBeInstanceOf(BugCloneApiError);
    const apiError = error as BugCloneApiError;
    expect(apiError.code).toBe(code);
    expect(apiError.rawCode).toBe(code);
    expect(apiError.statusCode).toBe(status);
    expect(apiError.message).toBe("server said no");
    expect(apiError.requestId).toBe("req-9");
    expect(apiError.details).toEqual({ field: "x" });
  });

  it("APPROVAL_REQUIRED exposes the approval id", async () => {
    const fake = new FakeFetch();
    fake.on(
      "POST",
      "/api/v1/runs/r1/capsules",
      envelope("APPROVAL_REQUIRED", "needs approval", { approval_id: "ap5" }, 403),
    );
    const error = await makeClient(fake)
      .requestCapsule("r1")
      .catch((e: unknown) => e);
    expect(error).toBeInstanceOf(ApprovalRequiredError);
    expect((error as ApprovalRequiredError).approvalId).toBe("ap5");
    expect(String(error)).toContain("(HTTP 403, APPROVAL_REQUIRED) [request req-9]");
  });

  it("unknown codes fall back to the status class and keep the raw code", async () => {
    const fake = new FakeFetch();
    fake.on("GET", "/api/v1/cases/c1", envelope("SHINY_NEW_CODE", "x", {}, 404));
    const error = (await makeClient(fake)
      .getCase("c1")
      .catch((e: unknown) => e)) as BugCloneApiError;
    expect(error).toBeInstanceOf(NotFoundError);
    expect(error.rawCode).toBe("SHINY_NEW_CODE");
    expect(error.code).toBe("NOT_FOUND");
  });

  it("410 is always GoneError", async () => {
    const fake = new FakeFetch();
    fake.on("GET", "/api/v1/runs/r1/events", envelope("CONFLICT", "cursor expired", {}, 410));
    expect(
      await makeClient(fake)
        .listRunEvents("r1")
        .catch((e: unknown) => e),
    ).toBeInstanceOf(GoneError);
  });

  it("never copies non-envelope bodies into errors", async () => {
    const fake = new FakeFetch();
    fake.on(
      "GET",
      "/api/v1/cases/c1",
      new Response("<html>stack trace with SECRET=abc</html>", { status: 500, statusText: "Internal Server Error" }),
    );
    const error = (await makeClient(fake, { retry: { maxRetries: 0 } })
      .getCase("c1")
      .catch((e: unknown) => e)) as BugCloneApiError;
    expect(error).toBeInstanceOf(ServerError);
    expect(error.message).toBe("HTTP 500 Internal Server Error");
    expect(JSON.stringify(error) + String(error)).not.toContain("SECRET");
  });

  it("malformed success bodies raise InvalidResponseError", async () => {
    const fake = new FakeFetch();
    fake.on("GET", "/api/v1/cases/c1", new Response("not json", { status: 200 }));
    fake.on("GET", "/api/v1/projects", json({ unexpected: true }));
    const client = makeClient(fake);
    await expect(client.getCase("c1")).rejects.toBeInstanceOf(InvalidResponseError);
    await expect(client.listProjects()).rejects.toBeInstanceOf(InvalidResponseError);
  });

  it("redirects are not followed", async () => {
    const fake = new FakeFetch();
    fake.on(
      "GET",
      "/api/v1/cases/c1",
      new Response(null, { status: 302, headers: { location: "https://evil.example" } }),
    );
    const error = (await makeClient(fake)
      .getCase("c1")
      .catch((e: unknown) => e)) as BugCloneApiError;
    expect(error).toBeInstanceOf(BugCloneApiError);
    expect(error.statusCode).toBe(302);
    expect(fake.calls).toHaveLength(1);
  });
});

describe("retries", () => {
  it("retries idempotent requests on 502/503/504 with exponential backoff", async () => {
    const fake = new FakeFetch();
    fake.on(
      "GET",
      "/api/v1/runs/r1",
      new Response(null, { status: 502 }),
      new Response(null, { status: 504 }),
      json(P.run),
    );
    const run = await makeClient(fake).getRun("r1");
    expect(run.id).toBe("r1");
    expect(fake.calls).toHaveLength(3);
    expect(sleeps).toEqual([250, 500]);
    expect(new Set(fake.calls.map((c) => c.headers.get("x-request-id"))).size).toBe(1);
  });

  it("reuses the same Idempotency-Key for every retry of a POST", async () => {
    const fake = new FakeFetch();
    fake.on("POST", "/api/v1/cases/c1/runs", new Response(null, { status: 503 }), json(P.run, 202));
    await makeClient(fake).startRun("c1", {});
    const keys = fake.calls.map((c) => c.headers.get("idempotency-key"));
    expect(keys[0]).toBeTruthy();
    expect(keys[0]).toBe(keys[1]);
    expect(JSON.parse(fake.calls[1]!.body).idempotency_key).toBe(keys[0]);
  });

  it("honours Retry-After (capped) and gives up after maxRetries", async () => {
    const fake = new FakeFetch();
    fake.on("GET", "/api/v1/runs/r1", envelope("QUOTA_EXCEEDED", "slow down", {}, 429));
    const limited = new Response(JSON.stringify({ error: { code: "QUOTA_EXCEEDED", message: "slow" } }), {
      status: 429,
      headers: { "Retry-After": "2" },
    });
    fake.on("GET", "/api/v1/runs/r1", limited);
    await expect(makeClient(fake, { retry: { maxRetries: 2 } }).getRun("r1")).rejects.toBeInstanceOf(RateLimitedError);
    expect(sleeps).toEqual([2000, 2000]);
    expect(fake.calls).toHaveLength(3);
  });

  it("never retries an exhausted budget", async () => {
    const fake = new FakeFetch();
    fake.on("GET", "/api/v1/runs/r1", envelope("BUDGET_EXHAUSTED", "budget", {}, 429));
    await expect(makeClient(fake).getRun("r1")).rejects.toBeInstanceOf(BudgetExhaustedError);
    expect(fake.calls).toHaveLength(1);
  });

  it("does not retry 4xx", async () => {
    const fake = new FakeFetch();
    fake.on("GET", "/api/v1/runs/r1", envelope("NOT_FOUND", "x", {}, 404));
    await expect(makeClient(fake).getRun("r1")).rejects.toBeInstanceOf(NotFoundError);
    expect(fake.calls).toHaveLength(1);
  });

  it("retries connection refusals and then reports ConnectionFailedError", async () => {
    const fake = new FakeFetch();
    fake.on("GET", "/api/v1/runs/r1", netError("ECONNREFUSED"));
    const error = await makeClient(fake)
      .getRun("r1")
      .catch((e: unknown) => e);
    expect(error).toBeInstanceOf(ConnectionFailedError);
    expect(error).toBeInstanceOf(ServerUnavailableError);
    expect((error as Error).message).toContain("ECONNREFUSED");
    expect(fake.calls).toHaveLength(4);
  });

  it("retries ambiguous failures only for idempotent requests", async () => {
    const fake = new FakeFetch();
    fake.on("POST", "/api/v1/integrations/github/webhooks", netError("ECONNRESET"));
    const client = makeClient(fake);
    await expect(client.deliverWebhook("github", "{}", { headers: {} })).rejects.toBeInstanceOf(ConnectionFailedError);
    expect(fake.calls).toHaveLength(1);
    fake.on("GET", "/api/v1/runs/r1", netError("ECONNRESET"), json(P.run));
    expect((await client.getRun("r1")).id).toBe("r1");
  });

  it("a declined 503 is retried even for non-idempotent requests", async () => {
    const fake = new FakeFetch();
    fake.on(
      "POST",
      "/api/v1/integrations/github/webhooks",
      new Response(null, { status: 503 }),
      new Response(null, { status: 202 }),
    );
    await makeClient(fake).deliverWebhook("github", "{}", { headers: {} });
    expect(fake.calls).toHaveLength(2);
  });

  it("aborts propagate without retries", async () => {
    const fake = new FakeFetch();
    const controller = new AbortController();
    fake.on("POST", "/api/v1/runs/r1/cancel", () => {
      controller.abort(new DOMException("stop", "AbortError"));
      return netError("ECONNRESET");
    });
    await expect(makeClient(fake).cancelRun("r1", { signal: controller.signal })).rejects.toMatchObject({
      name: "AbortError",
    });
    expect(fake.calls).toHaveLength(1);
  });

  it("per-request timeouts surface as ConnectionFailedError", async () => {
    const fake = new FakeFetch();
    fake.on(
      "GET",
      "/api/v1/runs/r1",
      (req) =>
        new Promise<Response>((_, reject) => {
          req.raw.signal.addEventListener("abort", () => reject(req.raw.signal.reason));
        }),
    );
    const error = await makeClient(fake, { timeoutMs: 20, retry: { maxRetries: 0 } })
      .getRun("r1")
      .catch((e: unknown) => e);
    expect(error).toBeInstanceOf(ConnectionFailedError);
    expect((error as Error).message).toContain("timeout");
  });
});

describe("headers and security", () => {
  it("sends User-Agent and Accept, and no Authorization without a token", async () => {
    const fake = new FakeFetch();
    fake.on("GET", "/healthz", json({ status: "ok" }));
    const client = new BugCloneClient({ baseUrl: "http://127.0.0.1:7460", token: "", fetch: fake.fetch });
    await client.healthz();
    const call = fake.calls[0]!;
    expect(call.headers.get("user-agent")).toMatch(/^bugclone-sdk-typescript\//u);
    expect(call.headers.get("accept")).toBe("application/json");
    expect(call.headers.get("authorization")).toBeNull();
  });

  it("refuses plain HTTP to a remote host unless allowed", () => {
    const fetch = new FakeFetch().fetch;
    expect(() => new BugCloneClient({ baseUrl: "http://bugclone.example.com", token: "x", fetch })).toThrow(
      ValidationFailedError,
    );
    expect(
      () => new BugCloneClient({ baseUrl: "http://bugclone.example.com", token: "x", fetch, allowInsecureHttp: true }),
    ).not.toThrow();
    expect(() => new BugCloneClient({ baseUrl: "https://bugclone.example.com", token: "x", fetch })).not.toThrow();
  });

  it("refuses tokens in a browser runtime unless dangerouslyAllowBrowser", () => {
    const g = globalThis as Record<string, unknown>;
    g["window"] = {};
    g["document"] = {};
    try {
      const fetch = new FakeFetch().fetch;
      expect(() => new BugCloneClient({ token: "secret", fetch })).toThrow(/browser/u);
      expect(() => new BugCloneClient({ token: "secret", fetch, dangerouslyAllowBrowser: true })).not.toThrow();
      expect(() => new BugCloneClient({ fetch })).not.toThrow();
    } finally {
      delete g["window"];
      delete g["document"];
    }
  });

  it("error messages never contain the token", async () => {
    const fake = new FakeFetch();
    fake.on("GET", "/api/v1/me", envelope("UNAUTHENTICATED", "token revoked", {}, 401));
    const error = await makeClient(fake, { token: "bct_super_secret" })
      .me()
      .catch((e: unknown) => e);
    expect(error).toBeInstanceOf(UnauthenticatedError);
    expect(String(error) + JSON.stringify(error)).not.toContain("bct_super_secret");
  });
});
