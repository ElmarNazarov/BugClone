// SPDX-License-Identifier: Apache-2.0
/** Small HTTP helpers shared by the route handlers (error envelope, cookies, origin checks). */

export type ErrorCodeLike =
  | "INVALID_REQUEST"
  | "UNAUTHENTICATED"
  | "FORBIDDEN"
  | "NOT_FOUND"
  | "BACKEND_UNAVAILABLE"
  | "INTERNAL";

export function newRequestId(): string {
  return crypto.randomUUID();
}

/** Builds a response in the stable BugClone error envelope (§10.1). Never put secrets in `message`. */
export function errorResponse(
  status: number,
  code: ErrorCodeLike,
  message: string,
  init: { details?: Record<string, unknown>; headers?: HeadersInit; requestId?: string } = {},
): Response {
  const requestId = init.requestId ?? newRequestId();
  const headers = new Headers(init.headers);
  headers.set("content-type", "application/json");
  headers.set("cache-control", "no-store");
  headers.set("x-request-id", requestId);
  return new Response(
    JSON.stringify({ error: { code, message, request_id: requestId, details: init.details ?? {} } }),
    { status, headers },
  );
}

export function readCookie(header: string | null, name: string): string | null {
  if (!header) return null;
  for (const part of header.split(";")) {
    const index = part.indexOf("=");
    if (index < 0) continue;
    if (part.slice(0, index).trim() !== name) continue;
    const value = part.slice(index + 1).trim();
    try {
      return decodeURIComponent(value);
    } catch {
      return value;
    }
  }
  return null;
}

export interface CookieOptions {
  maxAge?: number;
  httpOnly?: boolean;
  secure?: boolean;
  sameSite?: "Strict" | "Lax";
  path?: string;
}

export function serializeCookie(name: string, value: string, options: CookieOptions = {}): string {
  const parts = [`${name}=${encodeURIComponent(value)}`, `Path=${options.path ?? "/"}`];
  if (options.maxAge !== undefined) parts.push(`Max-Age=${Math.max(0, Math.floor(options.maxAge))}`);
  if (options.httpOnly) parts.push("HttpOnly");
  if (options.secure) parts.push("Secure");
  parts.push(`SameSite=${options.sameSite ?? "Lax"}`);
  return parts.join("; ");
}

/** Host the browser used to reach this server (honours a reverse proxy's forwarded host). */
export function requestHost(request: Request): string {
  const forwarded = request.headers.get("x-forwarded-host")?.split(",")[0]?.trim();
  return forwarded || request.headers.get("host") || new URL(request.url).host;
}

export function isHttpsRequest(request: Request): boolean {
  const proto = request.headers.get("x-forwarded-proto")?.split(",")[0]?.trim();
  if (proto) return proto === "https";
  return new URL(request.url).protocol === "https:";
}

/**
 * Cross-site request forgery guard for state-changing requests: the browser must report a
 * same-origin `Origin` (or `Sec-Fetch-Site`), which a foreign page cannot forge.
 */
export function isSameOriginMutation(request: Request): boolean {
  const fetchSite = request.headers.get("sec-fetch-site");
  if (fetchSite && fetchSite !== "same-origin" && fetchSite !== "none") return false;
  const origin = request.headers.get("origin");
  if (origin) {
    try {
      return new URL(origin).host === requestHost(request);
    } catch {
      return false;
    }
  }
  // Without Origin, only accept when Fetch Metadata proved same-origin.
  return fetchSite === "same-origin";
}

/** Only allow in-app relative redirect targets ("/x"), never protocol-relative or absolute URLs. */
export function safeNextPath(raw: string | null | undefined, fallback = "/projects"): string {
  if (!raw || typeof raw !== "string") return fallback;
  if (!raw.startsWith("/") || raw.startsWith("//") || raw.startsWith("/\\")) return fallback;
  if (/[\u0000-\u001f\\]/.test(raw)) return fallback;
  if (raw.startsWith("/api/") || raw === "/login" || raw.startsWith("/login?")) return fallback;
  return raw.length > 2048 ? fallback : raw;
}
