// SPDX-License-Identifier: Apache-2.0
import { isHttpsRequest, serializeCookie, type CookieOptions } from "@/server/http";
import { type WebConfig } from "@/server/config";

/** httpOnly cookie that carries the API bearer token. Client JavaScript can never read it. */
export const SESSION_COOKIE = "bc_session";
/** Short-lived httpOnly cookie with OIDC state / nonce / PKCE verifier during the redirect dance. */
export const OIDC_COOKIE = "bc_oidc";

export const SESSION_MAX_AGE_S = 8 * 60 * 60;
export const OIDC_MAX_AGE_S = 10 * 60;
export const MAX_TOKEN_LENGTH = 8192;

function baseOptions(request: Request, config: WebConfig): CookieOptions {
  return {
    httpOnly: true,
    // Lax (not Strict) so the session survives the top-level redirect back from an OIDC provider;
    // cross-site POSTs never carry it, and mutations are additionally origin-checked.
    sameSite: "Lax",
    secure: config.forceSecureCookies || isHttpsRequest(request),
    path: "/",
  };
}

export function sessionCookie(request: Request, config: WebConfig, token: string): string {
  return serializeCookie(SESSION_COOKIE, token, { ...baseOptions(request, config), maxAge: SESSION_MAX_AGE_S });
}

export function clearSessionCookie(request: Request, config: WebConfig): string {
  return serializeCookie(SESSION_COOKIE, "", { ...baseOptions(request, config), maxAge: 0 });
}

export function oidcCookie(request: Request, config: WebConfig, value: string): string {
  return serializeCookie(OIDC_COOKIE, value, {
    ...baseOptions(request, config),
    path: "/api/auth/oidc",
    maxAge: OIDC_MAX_AGE_S,
  });
}

export function clearOidcCookie(request: Request, config: WebConfig): string {
  return serializeCookie(OIDC_COOKIE, "", { ...baseOptions(request, config), path: "/api/auth/oidc", maxAge: 0 });
}

/** Token syntax check before it is ever sent upstream (no whitespace / control characters). */
export function isPlausibleToken(token: unknown): token is string {
  return (
    typeof token === "string" &&
    token.length > 0 &&
    token.length <= MAX_TOKEN_LENGTH &&
    /^[\x21-\x7e]+$/.test(token)
  );
}
