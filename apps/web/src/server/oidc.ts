// SPDX-License-Identifier: Apache-2.0
/**
 * OpenID Connect sign-in (team mode, §10.1 / FR-47): authorization code flow with PKCE (S256),
 * state and nonce. The resulting token is verified against the API (GET /me) — the API performs
 * the JWT signature/audience validation — and stored only in the httpOnly session cookie.
 */
import { createHash, randomBytes, timingSafeEqual } from "node:crypto";

import { verifyToken } from "@/server/auth";
import { getConfig, type OidcConfig, type WebConfig } from "@/server/config";
import { errorResponse, readCookie, safeNextPath } from "@/server/http";
import {
  OIDC_COOKIE,
  clearOidcCookie,
  isPlausibleToken,
  oidcCookie,
  sessionCookie,
} from "@/server/session";

export interface OidcDeps {
  fetch: typeof fetch;
  config: WebConfig;
  now: () => number;
}

interface DiscoveryDocument {
  issuer: string;
  authorization_endpoint: string;
  token_endpoint: string;
}

interface PendingLogin {
  state: string;
  nonce: string;
  verifier: string;
  next: string;
}

export function base64Url(bytes: Buffer): string {
  return bytes.toString("base64").replace(/\+/g, "-").replace(/\//g, "_").replace(/=+$/, "");
}

export function pkceChallenge(verifier: string): string {
  return base64Url(createHash("sha256").update(verifier).digest());
}

function randomToken(bytes = 32): string {
  return base64Url(randomBytes(bytes));
}

function safeEqual(a: string, b: string): boolean {
  const left = Buffer.from(a);
  const right = Buffer.from(b);
  return left.length === right.length && timingSafeEqual(left, right);
}

export async function discover(oidc: OidcConfig, doFetch: typeof fetch): Promise<DiscoveryDocument> {
  const response = await doFetch(`${oidc.issuer}/.well-known/openid-configuration`, {
    headers: { accept: "application/json" },
    cache: "no-store",
  });
  if (!response.ok) throw new Error(`discovery failed with HTTP ${response.status}`);
  const doc = (await response.json()) as Partial<DiscoveryDocument>;
  if (
    typeof doc.authorization_endpoint !== "string" ||
    typeof doc.token_endpoint !== "string" ||
    typeof doc.issuer !== "string"
  ) {
    throw new Error("discovery document is incomplete");
  }
  if (doc.issuer.replace(/\/+$/, "") !== oidc.issuer) throw new Error("issuer mismatch in discovery document");
  for (const endpoint of [doc.authorization_endpoint, doc.token_endpoint]) {
    const url = new URL(endpoint);
    if (url.protocol !== "https:" && !["localhost", "127.0.0.1", "[::1]"].includes(url.hostname)) {
      throw new Error("OIDC endpoints must use https");
    }
  }
  return doc as DiscoveryDocument;
}

export function redirectUri(request: Request, oidc: OidcConfig): string {
  const base = oidc.publicUrl ?? new URL(request.url).origin;
  return `${base}/api/auth/oidc/callback`;
}

/** Decodes (without verifying) the payload of a JWT received directly from the token endpoint over TLS. */
export function decodeJwtPayload(jwt: string): Record<string, unknown> | null {
  const part = jwt.split(".")[1];
  if (!part) return null;
  try {
    const json = Buffer.from(part.replace(/-/g, "+").replace(/_/g, "/"), "base64").toString("utf8");
    const value: unknown = JSON.parse(json);
    return value && typeof value === "object" ? (value as Record<string, unknown>) : null;
  } catch {
    return null;
  }
}

/** OIDC Core 3.1.3.7 checks that do not need the signature (TLS-authenticated token endpoint). */
export function checkIdToken(
  idToken: string,
  expected: { issuer: string; clientId: string; nonce: string; nowSeconds: number },
): string | null {
  const claims = decodeJwtPayload(idToken);
  if (!claims) return "id_token is not a JWT";
  if (typeof claims.iss !== "string" || claims.iss.replace(/\/+$/, "") !== expected.issuer) return "issuer mismatch";
  const aud = claims.aud;
  const audiences = Array.isArray(aud) ? aud : [aud];
  if (!audiences.includes(expected.clientId)) return "audience mismatch";
  if (typeof claims.nonce !== "string" || !safeEqual(claims.nonce, expected.nonce)) return "nonce mismatch";
  if (typeof claims.exp !== "number" || claims.exp + 60 < expected.nowSeconds) return "id_token expired";
  return null;
}

function redirect(location: string, cookies: string[]): Response {
  const headers = new Headers({ location, "cache-control": "no-store" });
  for (const cookie of cookies) headers.append("set-cookie", cookie);
  return new Response(null, { status: 303, headers });
}

export async function handleOidcLogin(request: Request, deps: Partial<OidcDeps> = {}): Promise<Response> {
  const config = deps.config ?? getConfig();
  const doFetch = deps.fetch ?? fetch;
  const oidc = config.oidc;
  if (!oidc) return errorResponse(404, "NOT_FOUND", "OIDC sign-in is not configured.");
  let doc: DiscoveryDocument;
  try {
    doc = await discover(oidc, doFetch);
  } catch {
    return errorResponse(503, "BACKEND_UNAVAILABLE", "The identity provider is unavailable.");
  }
  const pending: PendingLogin = {
    state: randomToken(),
    nonce: randomToken(),
    verifier: randomToken(48),
    next: safeNextPath(new URL(request.url).searchParams.get("next")),
  };
  const url = new URL(doc.authorization_endpoint);
  url.searchParams.set("response_type", "code");
  url.searchParams.set("client_id", oidc.clientId);
  url.searchParams.set("redirect_uri", redirectUri(request, oidc));
  url.searchParams.set("scope", oidc.scopes);
  url.searchParams.set("state", pending.state);
  url.searchParams.set("nonce", pending.nonce);
  url.searchParams.set("code_challenge", pkceChallenge(pending.verifier));
  url.searchParams.set("code_challenge_method", "S256");
  return redirect(url.toString(), [oidcCookie(request, config, JSON.stringify(pending))]);
}

function loginError(request: Request, config: WebConfig, reason: string): Response {
  const target = new URL("/login", request.url);
  target.searchParams.set("error", reason);
  return redirect(`${target.pathname}${target.search}`, [clearOidcCookie(request, config)]);
}

export async function handleOidcCallback(request: Request, deps: Partial<OidcDeps> = {}): Promise<Response> {
  const config = deps.config ?? getConfig();
  const doFetch = deps.fetch ?? fetch;
  const now = deps.now ?? Date.now;
  const oidc = config.oidc;
  if (!oidc) return errorResponse(404, "NOT_FOUND", "OIDC sign-in is not configured.");

  const params = new URL(request.url).searchParams;
  if (params.get("error")) return loginError(request, config, "oidc_denied");

  let pending: PendingLogin;
  try {
    pending = JSON.parse(readCookie(request.headers.get("cookie"), OIDC_COOKIE) ?? "") as PendingLogin;
  } catch {
    return loginError(request, config, "oidc_state");
  }
  const state = params.get("state");
  const code = params.get("code");
  if (!pending?.state || !state || !safeEqual(state, pending.state) || !code) {
    return loginError(request, config, "oidc_state");
  }

  let tokens: { access_token?: unknown; id_token?: unknown };
  try {
    const doc = await discover(oidc, doFetch);
    const form = new URLSearchParams({
      grant_type: "authorization_code",
      code,
      redirect_uri: redirectUri(request, oidc),
      client_id: oidc.clientId,
      code_verifier: pending.verifier,
    });
    if (oidc.clientSecret) form.set("client_secret", oidc.clientSecret);
    const response = await doFetch(doc.token_endpoint, {
      method: "POST",
      headers: { "content-type": "application/x-www-form-urlencoded", accept: "application/json" },
      body: form.toString(),
      cache: "no-store",
    });
    if (!response.ok) return loginError(request, config, "oidc_exchange");
    tokens = (await response.json()) as typeof tokens;
  } catch {
    return loginError(request, config, "oidc_exchange");
  }

  if (typeof tokens.id_token !== "string") return loginError(request, config, "oidc_exchange");
  const problem = checkIdToken(tokens.id_token, {
    issuer: oidc.issuer,
    clientId: oidc.clientId,
    nonce: pending.nonce,
    nowSeconds: Math.floor(now() / 1000),
  });
  if (problem) return loginError(request, config, "oidc_token");

  const token = oidc.tokenKind === "id_token" ? tokens.id_token : tokens.access_token;
  if (!isPlausibleToken(token)) return loginError(request, config, "oidc_token");
  const verified = await verifyToken(token, { config, fetch: doFetch });
  if (!verified.ok) {
    return loginError(request, config, verified.code === "UNAUTHENTICATED" ? "oidc_rejected" : "api_unavailable");
  }
  return redirect(safeNextPath(pending.next), [
    clearOidcCookie(request, config),
    sessionCookie(request, config, token),
  ]);
}
