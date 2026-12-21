// SPDX-License-Identifier: Apache-2.0
/** Token sign-in / sign-out handlers (local mode: paste an API token). */
import { getConfig, type WebConfig } from "@/server/config";
import { errorResponse, isSameOriginMutation } from "@/server/http";
import { clearSessionCookie, isPlausibleToken, sessionCookie } from "@/server/session";

export interface AuthDeps {
  fetch: typeof fetch;
  config: WebConfig;
}

export type VerifyResult =
  | { ok: true; principal: unknown }
  | { ok: false; status: number; code: "UNAUTHENTICATED" | "BACKEND_UNAVAILABLE"; message: string };

/** Asks the API who the token belongs to; the token is accepted only if GET /me succeeds. */
export async function verifyToken(token: string, deps: AuthDeps): Promise<VerifyResult> {
  let response: Response;
  try {
    response = await deps.fetch(`${deps.config.apiBase}/me`, {
      headers: { authorization: `Bearer ${token}`, accept: "application/json" },
      cache: "no-store",
      redirect: "manual",
    });
  } catch {
    return { ok: false, status: 503, code: "BACKEND_UNAVAILABLE", message: "The BugClone API is unreachable." };
  }
  if (response.status === 401 || response.status === 403) {
    return { ok: false, status: 401, code: "UNAUTHENTICATED", message: "The API rejected this token." };
  }
  if (!response.ok) {
    return {
      ok: false,
      status: 503,
      code: "BACKEND_UNAVAILABLE",
      message: `The API could not verify the token (HTTP ${response.status}).`,
    };
  }
  try {
    return { ok: true, principal: await response.json() };
  } catch {
    return { ok: false, status: 503, code: "BACKEND_UNAVAILABLE", message: "The API returned an invalid response." };
  }
}

export async function handleLogin(request: Request, deps: Partial<AuthDeps> = {}): Promise<Response> {
  const config = deps.config ?? getConfig();
  const doFetch = deps.fetch ?? fetch;
  if (!isSameOriginMutation(request)) {
    return errorResponse(403, "FORBIDDEN", "Cross-site request rejected.");
  }
  let token: unknown;
  try {
    const body = (await request.json()) as { token?: unknown };
    token = typeof body.token === "string" ? body.token.trim() : undefined;
  } catch {
    return errorResponse(400, "INVALID_REQUEST", "Expected a JSON body with a token.");
  }
  if (!isPlausibleToken(token)) {
    return errorResponse(400, "INVALID_REQUEST", "The token is empty or malformed.");
  }
  const result = await verifyToken(token, { config, fetch: doFetch });
  if (!result.ok) {
    return errorResponse(result.status, result.code, result.message);
  }
  return new Response(JSON.stringify({ principal: result.principal }), {
    status: 200,
    headers: {
      "content-type": "application/json",
      "cache-control": "no-store",
      "set-cookie": sessionCookie(request, config, token),
    },
  });
}

export function handleLogout(request: Request, deps: Partial<Pick<AuthDeps, "config">> = {}): Response {
  const config = deps.config ?? getConfig();
  if (!isSameOriginMutation(request)) {
    return errorResponse(403, "FORBIDDEN", "Cross-site request rejected.");
  }
  return new Response(null, {
    status: 204,
    headers: { "set-cookie": clearSessionCookie(request, config), "cache-control": "no-store" },
  });
}
