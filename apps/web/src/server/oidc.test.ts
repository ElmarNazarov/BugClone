// SPDX-License-Identifier: Apache-2.0
// @vitest-environment node
import { describe, expect, it, vi } from "vitest";

import { getConfig } from "@/server/config";
import { base64Url, checkIdToken, handleOidcCallback, handleOidcLogin, pkceChallenge } from "@/server/oidc";

const ISSUER = "https://idp.example";
const ORIGIN = "http://localhost:7997";
const config = getConfig({
  BUGCLONE_API_URL: "http://127.0.0.1:59997",
  BUGCLONE_OIDC_ISSUER: ISSUER,
  BUGCLONE_WEB_OIDC_CLIENT_ID: "bugclone-web",
});

function jwt(claims: Record<string, unknown>): string {
  return `${base64Url(Buffer.from('{"alg":"RS256"}'))}.${base64Url(Buffer.from(JSON.stringify(claims)))}.sig`;
}

const discovery = () =>
  Response.json({ issuer: ISSUER, authorization_endpoint: `${ISSUER}/authorize`, token_endpoint: `${ISSUER}/token` });

describe("OIDC sign-in (FR-47 team mode, TH-15)", () => {
  it("FR-47: PKCE S256 challenge matches RFC 7636 appendix B", () => {
    expect(pkceChallenge("dBjftJeZ4CVP-mB92K27uhbUJU1p1r_wW1gFWFOEjXk")).toBe("E9Melhoa2OwvFrEMTJguCHaoeK1t8URWbuGJSstw-cM");
  });

  it("FR-47: login redirects to the provider with state, nonce and PKCE and keeps them in an httpOnly cookie", async () => {
    const fetchMock = vi.fn<typeof fetch>().mockResolvedValue(discovery());
    const response = await handleOidcLogin(new Request(`${ORIGIN}/api/auth/oidc/login?next=/cases/c1`), { config, fetch: fetchMock });
    expect(response.status).toBe(303);
    const location = new URL(response.headers.get("location")!);
    expect(location.origin + location.pathname).toBe(`${ISSUER}/authorize`);
    expect(location.searchParams.get("code_challenge_method")).toBe("S256");
    expect(location.searchParams.get("redirect_uri")).toBe(`${ORIGIN}/api/auth/oidc/callback`);
    const cookie = response.headers.get("set-cookie")!;
    expect(cookie).toContain("bc_oidc=");
    expect(cookie).toContain("HttpOnly");
    expect(cookie).toContain("Path=/api/auth/oidc");
  });

  it("TH-15: callback rejects a mismatched state", async () => {
    const pending = encodeURIComponent(JSON.stringify({ state: "s1", nonce: "n1", verifier: "v", next: "/projects" }));
    const response = await handleOidcCallback(
      new Request(`${ORIGIN}/api/auth/oidc/callback?code=c&state=WRONG`, { headers: { cookie: `bc_oidc=${pending}` } }),
      { config, fetch: vi.fn<typeof fetch>() },
    );
    expect(response.status).toBe(303);
    expect(response.headers.get("location")).toBe("/login?error=oidc_state");
  });

  it("FR-47: callback exchanges the code, checks the id_token, verifies with the API and sets the session", async () => {
    const now = 1_800_000_000_000;
    const idToken = jwt({ iss: ISSUER, aud: "bugclone-web", nonce: "n1", exp: now / 1000 + 300 });
    const fetchMock = vi
      .fn<typeof fetch>()
      .mockResolvedValueOnce(discovery())
      .mockResolvedValueOnce(Response.json({ id_token: idToken, access_token: "at_123" }))
      .mockResolvedValueOnce(Response.json({ id: "usr_1" }));
    const pending = encodeURIComponent(JSON.stringify({ state: "s1", nonce: "n1", verifier: "v1", next: "/cases/c1" }));
    const response = await handleOidcCallback(
      new Request(`${ORIGIN}/api/auth/oidc/callback?code=code1&state=s1`, { headers: { cookie: `bc_oidc=${pending}` } }),
      { config, fetch: fetchMock, now: () => now },
    );
    expect(response.headers.get("location")).toBe("/cases/c1");
    const body = String(fetchMock.mock.calls[1]![1]!.body);
    expect(body).toContain("code_verifier=v1");
    expect(new Headers(fetchMock.mock.calls[2]![1]!.headers).get("authorization")).toBe("Bearer at_123");
    const cookies = response.headers.getSetCookie();
    expect(cookies.some((c) => c.startsWith("bc_session=at_123;"))).toBe(true);
  });

  it("TH-11: id_token checks reject wrong nonce, audience, issuer and expiry", () => {
    const base = { issuer: ISSUER, clientId: "bugclone-web", nonce: "n1", nowSeconds: 1000 };
    expect(checkIdToken(jwt({ iss: ISSUER, aud: ["x", "bugclone-web"], nonce: "n1", exp: 2000 }), base)).toBeNull();
    expect(checkIdToken(jwt({ iss: ISSUER, aud: "bugclone-web", nonce: "n2", exp: 2000 }), base)).toBe("nonce mismatch");
    expect(checkIdToken(jwt({ iss: ISSUER, aud: "other", nonce: "n1", exp: 2000 }), base)).toBe("audience mismatch");
    expect(checkIdToken(jwt({ iss: "https://evil", aud: "bugclone-web", nonce: "n1", exp: 2000 }), base)).toBe("issuer mismatch");
    expect(checkIdToken(jwt({ iss: ISSUER, aud: "bugclone-web", nonce: "n1", exp: 100 }), base)).toBe("id_token expired");
    expect(checkIdToken("garbage", base)).toBe("id_token is not a JWT");
  });

  it("FR-47: OIDC routes answer 404 when not configured", async () => {
    const response = await handleOidcLogin(new Request(`${ORIGIN}/api/auth/oidc/login`), { config: getConfig({}) });
    expect(response.status).toBe(404);
  });
});
