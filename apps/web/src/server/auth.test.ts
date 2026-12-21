// SPDX-License-Identifier: Apache-2.0
// @vitest-environment node
import { describe, expect, it, vi } from "vitest";

import { handleLogin, handleLogout } from "@/server/auth";
import { ConfigError, getConfig } from "@/server/config";
import { isSameOriginMutation, readCookie, safeNextPath } from "@/server/http";
import { isPlausibleToken } from "@/server/session";

const config = getConfig({ BUGCLONE_API_URL: "http://127.0.0.1:59998/" });
const ORIGIN = "http://localhost:7998";

function loginRequest(body: unknown, origin: string | null = ORIGIN) {
  const headers = new Headers({ host: "localhost:7998", "content-type": "application/json" });
  if (origin) headers.set("origin", origin);
  return new Request(`${ORIGIN}/api/auth/login`, { method: "POST", headers, body: JSON.stringify(body) });
}

describe("token sign-in (FR-47, NFR-25)", () => {
  it("FR-47: verifies the token with GET /me and stores it only in an httpOnly cookie", async () => {
    const fetchMock = vi.fn<typeof fetch>().mockResolvedValue(Response.json({ id: "usr_1", display_name: "Ada", kind: "user" }));
    const response = await handleLogin(loginRequest({ token: "  tok_good  " }), { config, fetch: fetchMock });
    expect(response.status).toBe(200);
    const [url, init] = fetchMock.mock.calls[0]!;
    expect(url).toBe("http://127.0.0.1:59998/api/v1/me");
    expect(new Headers(init?.headers).get("authorization")).toBe("Bearer tok_good");
    const cookie = response.headers.get("set-cookie") ?? "";
    expect(cookie).toMatch(/^bc_session=tok_good;/);
    expect(cookie).toContain("HttpOnly");
    expect(cookie).toContain("SameSite=Lax");
    expect(cookie).not.toContain("Secure");
    const body = await response.json();
    expect(body).toEqual({ principal: { id: "usr_1", display_name: "Ada", kind: "user" } });
    expect(JSON.stringify(body)).not.toContain("tok_good");
  });

  it("NFR-25: rejected tokens get 401 and no cookie", async () => {
    const fetchMock = vi.fn<typeof fetch>().mockResolvedValue(new Response("{}", { status: 401 }));
    const response = await handleLogin(loginRequest({ token: "tok_bad" }), { config, fetch: fetchMock });
    expect(response.status).toBe(401);
    expect(response.headers.get("set-cookie")).toBeNull();
  });

  it("NFR-17: an unreachable API yields 503 BACKEND_UNAVAILABLE", async () => {
    const fetchMock = vi.fn<typeof fetch>().mockRejectedValue(new TypeError("ECONNREFUSED"));
    const response = await handleLogin(loginRequest({ token: "tok" }), { config, fetch: fetchMock });
    expect(response.status).toBe(503);
    expect(await response.json()).toMatchObject({ error: { code: "BACKEND_UNAVAILABLE" } });
  });

  it("TH-15: login and logout refuse cross-site requests; malformed tokens never reach the API", async () => {
    const fetchMock = vi.fn<typeof fetch>();
    expect((await handleLogin(loginRequest({ token: "tok" }, "https://evil.example"), { config, fetch: fetchMock })).status).toBe(403);
    expect((await handleLogin(loginRequest({ token: "has space" }), { config, fetch: fetchMock })).status).toBe(400);
    expect((await handleLogin(loginRequest({}), { config, fetch: fetchMock })).status).toBe(400);
    expect(fetchMock).not.toHaveBeenCalled();
    const logout = handleLogout(
      new Request(`${ORIGIN}/api/auth/logout`, { method: "POST", headers: { host: "localhost:7998", origin: ORIGIN } }),
      { config },
    );
    expect(logout.status).toBe(204);
    expect(logout.headers.get("set-cookie")).toContain("Max-Age=0");
  });

  it("NFR-25: Secure cookies behind HTTPS (x-forwarded-proto) or when forced", async () => {
    const fetchMock = vi.fn<typeof fetch>().mockResolvedValue(Response.json({ id: "u" }));
    const request = loginRequest({ token: "tok" });
    request.headers.set("x-forwarded-proto", "https");
    const response = await handleLogin(request, { config, fetch: fetchMock });
    expect(response.headers.get("set-cookie")).toContain("Secure");
    const forced = getConfig({ BUGCLONE_WEB_SECURE_COOKIES: "true" });
    expect(forced.forceSecureCookies).toBe(true);
  });
});

describe("server helpers", () => {
  it("FR-47: config validates BUGCLONE_API_URL and rejects embedded credentials", () => {
    expect(getConfig({}).apiBase).toBe("http://127.0.0.1:7460/api/v1");
    expect(() => getConfig({ BUGCLONE_API_URL: "ftp://x" })).toThrow(ConfigError);
    expect(() => getConfig({ BUGCLONE_API_URL: "http://user:pw@host" })).toThrow(ConfigError);
    expect(getConfig({}).oidc).toBeNull();
    expect(getConfig({ BUGCLONE_OIDC_ISSUER: "https://idp.example/", BUGCLONE_WEB_OIDC_CLIENT_ID: "web" }).oidc).toMatchObject({
      issuer: "https://idp.example",
      tokenKind: "access_token",
      scopes: "openid profile email",
    });
  });

  it("TH-04: post-login redirects stay inside the app", () => {
    expect(safeNextPath("/cases/c1?tab=plan")).toBe("/cases/c1?tab=plan");
    for (const bad of ["https://evil.example", "//evil.example", "/\\evil", "/api/proxy/me", "/login", "", null, "/x\u0000"]) {
      expect(safeNextPath(bad)).toBe("/projects");
    }
  });

  it("TH-15: origin check accepts same-origin and Fetch-Metadata same-origin requests only", () => {
    const make = (headers: Record<string, string>) => new Request("http://localhost:7998/x", { method: "POST", headers: { host: "localhost:7998", ...headers } });
    expect(isSameOriginMutation(make({ origin: "http://localhost:7998" }))).toBe(true);
    expect(isSameOriginMutation(make({ "sec-fetch-site": "same-origin" }))).toBe(true);
    expect(isSameOriginMutation(make({ "sec-fetch-site": "cross-site", origin: "http://localhost:7998" }))).toBe(false);
    expect(isSameOriginMutation(make({ origin: "null" }))).toBe(false);
    expect(isSameOriginMutation(make({}))).toBe(false);
  });

  it("NFR-25: cookie parsing and token syntax checks", () => {
    expect(readCookie("a=1; bc_session=tok%20x; b=2", "bc_session")).toBe("tok x");
    expect(readCookie(null, "bc_session")).toBeNull();
    expect(isPlausibleToken("bc_abc.def-123")).toBe(true);
    expect(isPlausibleToken("a b")).toBe(false);
    expect(isPlausibleToken("x".repeat(9000))).toBe(false);
  });
});
