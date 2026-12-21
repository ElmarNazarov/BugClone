// SPDX-License-Identifier: Apache-2.0
/**
 * Same-origin proxy from the browser to the BugClone REST API.
 *
 * The bearer token lives only in the httpOnly session cookie and is attached here, server-side,
 * so it never reaches client JavaScript (§10.3: "no admin token in browser JS"). Request and
 * response bodies are streamed (uploads, downloads and SSE run events).
 */
import { getConfig, type WebConfig } from "@/server/config";
import { errorResponse, isSameOriginMutation, newRequestId, readCookie } from "@/server/http";
import { SESSION_COOKIE, clearSessionCookie, isPlausibleToken } from "@/server/session";

const MAX_SEGMENTS = 16;
const MAX_SEGMENT_LENGTH = 256;
const SAFE_METHODS = new Set(["GET", "HEAD", "OPTIONS"]);
const BODY_METHODS = new Set(["POST", "PUT", "PATCH", "DELETE"]);

/** Request headers the browser may pass through (everything else, notably Cookie, is dropped). */
const FORWARD_REQUEST_HEADERS = [
  "accept",
  "accept-language",
  "content-type",
  "content-length",
  "idempotency-key",
  "if-match",
  "if-none-match",
  "last-event-id",
  "x-request-id",
] as const;

/** Upstream response headers relayed to the browser (Set-Cookie and hop-by-hop headers are not). */
const FORWARD_RESPONSE_HEADERS = [
  "content-type",
  "content-length",
  "content-disposition",
  "cache-control",
  "etag",
  "last-modified",
  "location",
  "retry-after",
  "x-request-id",
] as const;

export interface ProxyDeps {
  fetch: typeof fetch;
  config: WebConfig;
}

export function isSafeSegment(segment: string): boolean {
  if (!segment || segment.length > MAX_SEGMENT_LENGTH) return false;
  if (segment === "." || segment === "..") return false;
  // Next decodes %2F etc. before routing; reject anything that could re-introduce structure.
  return !/[/\\?#%\u0000-\u001f\u007f]/.test(segment);
}

export function buildUpstreamUrl(apiBase: string, segments: readonly string[], search: string): string {
  const path = segments.map((s) => encodeURIComponent(s)).join("/");
  return `${apiBase}/${path}${search}`;
}

function relayResponseHeaders(upstream: Response): Headers {
  const headers = new Headers();
  for (const name of FORWARD_RESPONSE_HEADERS) {
    const value = upstream.headers.get(name);
    if (value !== null) headers.set(name, value);
  }
  const contentType = upstream.headers.get("content-type") ?? "";
  if (contentType.startsWith("text/event-stream")) {
    // Disable buffering / compression so run events arrive live.
    headers.set("cache-control", "no-cache, no-transform");
    headers.set("x-accel-buffering", "no");
    headers.delete("content-length");
  } else if (!headers.has("cache-control")) {
    headers.set("cache-control", "no-store");
  }
  return headers;
}

export async function proxyRequest(
  request: Request,
  segments: readonly string[],
  deps: Partial<ProxyDeps> = {},
): Promise<Response> {
  let config: WebConfig;
  try {
    config = deps.config ?? getConfig();
  } catch {
    return errorResponse(503, "BACKEND_UNAVAILABLE", "The web UI is misconfigured (BUGCLONE_API_URL).");
  }
  const doFetch = deps.fetch ?? fetch;
  const method = request.method.toUpperCase();

  if (segments.length === 0 || segments.length > MAX_SEGMENTS || !segments.every(isSafeSegment)) {
    return errorResponse(400, "INVALID_REQUEST", "Invalid API path.");
  }
  if (!SAFE_METHODS.has(method) && !BODY_METHODS.has(method)) {
    return errorResponse(400, "INVALID_REQUEST", "Unsupported method.");
  }
  if (!SAFE_METHODS.has(method) && !isSameOriginMutation(request)) {
    return errorResponse(403, "FORBIDDEN", "Cross-site request rejected.");
  }

  const token = readCookie(request.headers.get("cookie"), SESSION_COOKIE);
  if (!isPlausibleToken(token)) {
    return errorResponse(401, "UNAUTHENTICATED", "Sign in to continue.");
  }

  const headers = new Headers();
  for (const name of FORWARD_REQUEST_HEADERS) {
    const value = request.headers.get(name);
    if (value !== null) headers.set(name, value);
  }
  if (!headers.has("x-request-id")) headers.set("x-request-id", newRequestId());
  headers.set("authorization", `Bearer ${token}`);

  const search = new URL(request.url).search;
  const init: RequestInit & { duplex?: "half" } = {
    method,
    headers,
    redirect: "manual",
    signal: request.signal,
    cache: "no-store",
  };
  if (BODY_METHODS.has(method) && request.body !== null) {
    init.body = request.body;
    init.duplex = "half";
  }

  let upstream: Response;
  try {
    upstream = await doFetch(buildUpstreamUrl(config.apiBase, segments, search), init);
  } catch {
    if (request.signal.aborted) {
      return new Response(null, { status: 499 });
    }
    return errorResponse(503, "BACKEND_UNAVAILABLE", "The BugClone API is unreachable.", {
      requestId: headers.get("x-request-id") ?? undefined,
    });
  }

  const responseHeaders = relayResponseHeaders(upstream);
  if (upstream.status === 401) {
    // Revoked or expired token: drop the session so the UI returns to the sign-in page.
    responseHeaders.append("set-cookie", clearSessionCookie(request, config));
  }
  const body = method === "HEAD" || upstream.status === 204 || upstream.status === 304 ? null : upstream.body;
  return new Response(body, { status: upstream.status, statusText: upstream.statusText, headers: responseHeaders });
}
