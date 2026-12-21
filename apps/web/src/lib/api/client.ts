// SPDX-License-Identifier: Apache-2.0
/**
 * Browser-side REST client. All calls go to the same-origin proxy (/api/proxy/...), which attaches
 * the bearer token from the httpOnly session cookie. Errors are normalised from the stable error
 * envelope into {@link ApiError}; APPROVAL_REQUIRED carries the approval id for the approval UI.
 */
import type { ErrorCode, ErrorEnvelope, Page } from "@/lib/api/types";

export const PROXY_PREFIX = "/api/proxy";
export const UNAUTHENTICATED_EVENT = "bugclone:unauthenticated";

export type ClientErrorCode = ErrorCode | "NETWORK_ERROR" | "UNEXPECTED_RESPONSE";

export class ApiError extends Error {
  override name = "ApiError";
  readonly status: number;
  readonly code: ClientErrorCode;
  readonly requestId: string | null;
  readonly details: Record<string, unknown>;

  constructor(
    status: number,
    code: ClientErrorCode,
    message: string,
    requestId: string | null = null,
    details: Record<string, unknown> = {},
  ) {
    super(message);
    this.status = status;
    this.code = code;
    this.requestId = requestId;
    this.details = details;
  }

  /** Approval to review when the server answered 403 APPROVAL_REQUIRED (§7 of the guide). */
  get approvalId(): string | null {
    const id = this.details.approval_id;
    return this.code === "APPROVAL_REQUIRED" && typeof id === "string" ? id : null;
  }

  get isApprovalRequired(): boolean {
    return this.code === "APPROVAL_REQUIRED";
  }

  get isNotFound(): boolean {
    return this.status === 404;
  }

  get isUnauthenticated(): boolean {
    return this.status === 401;
  }
}

export type QueryScalar = string | number | boolean | null | undefined;
/** Arrays become repeated parameters (`?mask=a&mask=b`), as FastAPI list queries expect. */
export type QueryValue = QueryScalar | readonly QueryScalar[];

export interface RequestOptions {
  method?: "GET" | "POST" | "PUT" | "PATCH" | "DELETE" | "HEAD";
  query?: Record<string, QueryValue>;
  json?: unknown;
  form?: FormData;
  headers?: Record<string, string>;
  idempotencyKey?: string;
  ifMatch?: string | number;
  signal?: AbortSignal;
  accept?: string;
}

function isEnvelope(value: unknown): value is ErrorEnvelope {
  if (!value || typeof value !== "object") return false;
  const error = (value as { error?: unknown }).error;
  return (
    !!error &&
    typeof error === "object" &&
    typeof (error as { code?: unknown }).code === "string" &&
    typeof (error as { message?: unknown }).message === "string"
  );
}

/** Origin used to build absolute URLs (the browser origin; overridable for tests / SSR). */
export function clientOrigin(): string {
  if (typeof window !== "undefined" && window.location?.origin && window.location.origin !== "null") {
    return window.location.origin;
  }
  return "http://localhost";
}

export function proxyUrl(path: string, query?: Record<string, QueryValue>): string {
  const clean = path.replace(/^\/+/, "");
  const url = new URL(`${PROXY_PREFIX}/${clean}`, clientOrigin());
  for (const [key, value] of Object.entries(query ?? {})) {
    const values: readonly QueryScalar[] = Array.isArray(value) ? value : [value as QueryScalar];
    for (const item of values) {
      if (item === undefined || item === null || item === "") continue;
      url.searchParams.append(key, String(item));
    }
  }
  return url.toString();
}

/** Encodes a single path segment (ids are opaque). */
export function seg(value: string): string {
  return encodeURIComponent(value);
}

export async function errorFromResponse(response: Response): Promise<ApiError> {
  const requestId = response.headers.get("x-request-id");
  let body: unknown = null;
  try {
    body = await response.json();
  } catch {
    body = null;
  }
  if (isEnvelope(body)) {
    return new ApiError(
      response.status,
      body.error.code,
      body.error.message,
      body.error.request_id ?? requestId,
      body.error.details ?? {},
    );
  }
  // FastAPI default validation errors ({"detail": [...]}) or proxies without the envelope.
  const detail = body && typeof body === "object" ? (body as { detail?: unknown }).detail : undefined;
  const message =
    typeof detail === "string" ? detail : `Request failed with HTTP ${response.status}${response.statusText ? ` ${response.statusText}` : ""}`;
  const code: ClientErrorCode =
    response.status === 401
      ? "UNAUTHENTICATED"
      : response.status === 404
        ? "NOT_FOUND"
        : response.status === 422
          ? "VALIDATION_FAILED"
          : response.status >= 500
            ? "INTERNAL"
            : "UNEXPECTED_RESPONSE";
  return new ApiError(response.status, code, message, requestId, Array.isArray(detail) ? { errors: detail } : {});
}

function notifyUnauthenticated(): void {
  if (typeof window !== "undefined") window.dispatchEvent(new Event(UNAUTHENTICATED_EVENT));
}

/** Low-level call returning the raw Response (throws {@link ApiError} on non-2xx). */
export async function apiFetch(path: string, options: RequestOptions = {}): Promise<Response> {
  const headers: Record<string, string> = {
    accept: options.accept ?? "application/json",
    ...options.headers,
  };
  let body: BodyInit | undefined;
  if (options.form) {
    body = options.form;
  } else if (options.json !== undefined) {
    body = JSON.stringify(options.json);
    headers["content-type"] = "application/json";
  }
  if (options.idempotencyKey) headers["idempotency-key"] = options.idempotencyKey;
  if (options.ifMatch !== undefined) headers["if-match"] = String(options.ifMatch);

  let response: Response;
  try {
    response = await fetch(proxyUrl(path, options.query), {
      method: options.method ?? "GET",
      headers,
      body,
      signal: options.signal,
      credentials: "same-origin",
      cache: "no-store",
    });
  } catch (error) {
    // Aborts are not failures (component unmounted / key changed); compare by name across realms.
    if (options.signal?.aborted || (error instanceof Error && error.name === "AbortError")) throw error;
    throw new ApiError(0, "NETWORK_ERROR", "The web server could not be reached.");
  }
  if (!response.ok) {
    const error = await errorFromResponse(response);
    if (error.isUnauthenticated) notifyUnauthenticated();
    throw error;
  }
  return response;
}

/** JSON call. 202/200 bodies are parsed; 204 resolves to `undefined`. */
export async function apiRequest<T>(path: string, options: RequestOptions = {}): Promise<T> {
  const response = await apiFetch(path, options);
  if (response.status === 204 || response.headers.get("content-length") === "0") {
    return undefined as T;
  }
  const text = await response.text();
  if (!text) return undefined as T;
  try {
    return JSON.parse(text) as T;
  } catch {
    throw new ApiError(response.status, "UNEXPECTED_RESPONSE", "The API returned a non-JSON response.");
  }
}

/** Accepts either `Page[T]` or a bare list (some list routes return arrays). */
export function asPage<T>(value: Page<T> | T[] | null | undefined): Page<T> {
  if (Array.isArray(value)) return { items: value, next_cursor: null };
  if (value && Array.isArray(value.items)) return { items: value.items, next_cursor: value.next_cursor ?? null };
  return { items: [], next_cursor: null };
}

export function newIdempotencyKey(): string {
  if (typeof crypto !== "undefined" && typeof crypto.randomUUID === "function") return crypto.randomUUID();
  return `${Date.now().toString(36)}-${Math.random().toString(36).slice(2)}`;
}
