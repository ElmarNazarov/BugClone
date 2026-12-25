// SPDX-License-Identifier: Apache-2.0
/** HTTP transport: auth headers, request ids, idempotency keys, bounded retries with backoff. */
import { BudgetExhaustedError, BugCloneApiError, ConnectionFailedError, errorFromResponse } from "./errors.js";
import { isBrowserRuntime } from "./config.js";

export const SDK_VERSION = "1.0.0";
export const USER_AGENT = `bugclone-sdk-typescript/${SDK_VERSION}`;
const SAFE_METHODS = new Set(["GET", "HEAD", "OPTIONS"]);
const IDEMPOTENT_METHODS = new Set([...SAFE_METHODS, "PUT", "DELETE"]);
const MUTATING_METHODS = new Set(["POST", "PUT", "PATCH", "DELETE"]);
/** Error codes meaning the request certainly never reached the server: always safe to retry. */
const NOT_SENT_CODES = new Set([
  "ECONNREFUSED",
  "ENOTFOUND",
  "EAI_AGAIN",
  "EHOSTUNREACH",
  "ENETUNREACH",
  "UND_ERR_CONNECT_TIMEOUT",
  "UND_ERR_CONNECT",
]);

/** Exponential backoff with jitter. Non-idempotent requests are never retried silently (§10.3). */
export interface RetryPolicy {
  maxRetries: number;
  backoffBaseMs: number;
  backoffMaxMs: number;
  jitter: boolean;
  retryStatuses: ReadonlySet<number>;
  /** Statuses meaning the server declined *before* processing: retried even for non-idempotent calls. */
  declinedStatuses: ReadonlySet<number>;
}

export const DEFAULT_RETRY: RetryPolicy = Object.freeze({
  maxRetries: 3,
  backoffBaseMs: 250,
  backoffMaxMs: 8000,
  jitter: true,
  retryStatuses: new Set([429, 502, 503, 504]),
  declinedStatuses: new Set([429, 503]),
});

export const NO_RETRY: RetryPolicy = Object.freeze({ ...DEFAULT_RETRY, maxRetries: 0 });

export function retryDelayMs(policy: RetryPolicy, attempt: number, retryAfterSeconds?: number): number {
  if (retryAfterSeconds !== undefined) return Math.min(retryAfterSeconds * 1000, policy.backoffMaxMs);
  const cap = Math.min(policy.backoffMaxMs, policy.backoffBaseMs * 2 ** attempt);
  return policy.jitter ? cap / 2 + Math.random() * (cap / 2) : cap;
}

export type Sleep = (ms: number, signal?: AbortSignal) => Promise<void>;

export const defaultSleep: Sleep = (ms, signal) =>
  new Promise((resolve, reject) => {
    if (signal?.aborted) {
      reject(signal.reason);
      return;
    }
    const timer = setTimeout(() => {
      signal?.removeEventListener("abort", onAbort);
      resolve();
    }, ms);
    const onAbort = (): void => {
      clearTimeout(timer);
      reject(signal?.reason);
    };
    signal?.addEventListener("abort", onAbort, { once: true });
  });

/** A query parameter; an array is sent as a repeated parameter (`?mask=a&mask=b`). */
export type QueryValue = string | number | boolean | null | undefined | readonly (string | number)[];

export interface RequestOptions {
  query?: Record<string, QueryValue> | undefined;
  json?: unknown;
  /** Called once per attempt so a retried request gets a fresh body (multipart, raw bytes). */
  body?: (() => BodyInit) | undefined;
  headers?: Record<string, string> | undefined;
  idempotencyKey?: string | undefined;
  /** Override the retry classification (`false` = never retry after the request may have been sent). */
  retryable?: boolean | undefined;
  okStatuses?: ReadonlySet<number> | undefined;
  absoluteUrl?: string | undefined;
  signal?: AbortSignal | undefined;
}

export interface StreamOptions {
  query?: Record<string, QueryValue> | undefined;
  headers?: Record<string, string> | undefined;
  absoluteUrl?: string | undefined;
  signal?: AbortSignal | undefined;
  /** Time allowed until response headers arrive. */
  connectTimeoutMs?: number | undefined;
}

export interface TransportOptions {
  baseUrl: string;
  token: Promise<string | undefined>;
  fetch: typeof globalThis.fetch;
  retry: RetryPolicy;
  timeoutMs: number;
  sleep: Sleep;
  userAgent?: string | undefined;
}

export function newKey(): string {
  return globalThis.crypto.randomUUID();
}

function errorCode(error: unknown): string | undefined {
  let current: unknown = error;
  for (let depth = 0; depth < 4 && current; depth++) {
    const code = (current as { code?: unknown }).code;
    if (typeof code === "string") return code;
    current = (current as { cause?: unknown }).cause;
  }
  return undefined;
}

export function isAbortError(error: unknown): boolean {
  return (error as { name?: unknown } | null)?.name === "AbortError";
}

function describe(error: unknown): string {
  const code = errorCode(error);
  if (code) return code;
  if ((error as { name?: unknown } | null)?.name === "TimeoutError") return "timeout";
  return (error as { name?: string } | null)?.name ?? "error";
}

export class Transport {
  readonly baseUrl: string;
  readonly retry: RetryPolicy;
  readonly sleep: Sleep;
  private readonly token: Promise<string | undefined>;
  private readonly fetchImpl: typeof globalThis.fetch;
  private readonly timeoutMs: number;
  private readonly userAgent: string;

  constructor(options: TransportOptions) {
    this.baseUrl = options.baseUrl;
    this.token = options.token;
    this.fetchImpl = options.fetch;
    this.retry = options.retry;
    this.timeoutMs = options.timeoutMs;
    this.sleep = options.sleep;
    this.userAgent = options.userAgent ?? USER_AGENT;
  }

  url(path: string, query?: Record<string, QueryValue>, absoluteUrl?: string): string {
    const url = new URL(absoluteUrl ?? this.baseUrl + path);
    for (const [key, value] of Object.entries(query ?? {})) {
      if (value === undefined || value === null) continue;
      if (Array.isArray(value)) {
        url.searchParams.delete(key);
        for (const item of value as readonly (string | number)[]) url.searchParams.append(key, String(item));
        continue;
      }
      url.searchParams.set(key, typeof value === "boolean" ? (value ? "true" : "false") : String(value));
    }
    return url.toString();
  }

  private async headers(
    method: string,
    extra: Record<string, string> | undefined,
    idempotencyKey: string | undefined,
    requestId: string,
  ): Promise<Headers> {
    const headers = new Headers({ Accept: "application/json", "X-Request-ID": requestId });
    if (!isBrowserRuntime()) headers.set("User-Agent", this.userAgent);
    const token = await this.token;
    if (token) headers.set("Authorization", `Bearer ${token}`);
    if (idempotencyKey !== undefined && MUTATING_METHODS.has(method)) headers.set("Idempotency-Key", idempotencyKey);
    for (const [key, value] of Object.entries(extra ?? {})) headers.set(key, value);
    return headers;
  }

  private shouldRetry(status: number, idempotent: boolean): boolean {
    if (!this.retry.retryStatuses.has(status)) return false;
    return idempotent || this.retry.declinedStatuses.has(status);
  }

  /** Send a request; resolve with the response for 2xx (or `okStatuses`), else throw a typed error. */
  async request(method: string, path: string, options: RequestOptions = {}): Promise<Response> {
    const verb = method.toUpperCase();
    let idempotencyKey = options.idempotencyKey;
    if (MUTATING_METHODS.has(verb) && idempotencyKey === undefined) idempotencyKey = newKey();
    const idempotent = options.retryable ?? (IDEMPOTENT_METHODS.has(verb) || idempotencyKey !== undefined);
    const requestId = newKey();
    const url = this.url(path, options.query, options.absoluteUrl);
    for (let attempt = 0; ; attempt++) {
      const headers = await this.headers(verb, options.headers, idempotencyKey, requestId);
      let body: BodyInit | undefined;
      if (options.body) body = options.body();
      else if (options.json !== undefined) {
        body = JSON.stringify(options.json);
        if (!headers.has("Content-Type")) headers.set("Content-Type", "application/json");
      }
      const signals = [AbortSignal.timeout(this.timeoutMs)];
      if (options.signal) signals.push(options.signal);
      let response: Response;
      try {
        response = await this.fetchImpl(url, {
          method: verb,
          headers,
          body: body ?? null,
          signal: AbortSignal.any(signals),
          redirect: "manual",
        });
      } catch (error) {
        if (options.signal?.aborted) throw options.signal.reason ?? error;
        const notSent = NOT_SENT_CODES.has(errorCode(error) ?? "");
        if ((notSent || idempotent) && attempt < this.retry.maxRetries) {
          await this.sleep(retryDelayMs(this.retry, attempt), options.signal);
          continue;
        }
        throw new ConnectionFailedError(
          notSent
            ? `cannot reach the BugClone API (${describe(error)})`
            : `connection to the BugClone API failed (${describe(error)})`,
          { requestId, cause: error },
        );
      }
      if (response.ok || options.okStatuses?.has(response.status)) return response;
      const error = await errorFromResponse(response);
      error.requestId ??= requestId;
      // An exhausted budget does not recover by waiting.
      const transient = !(error instanceof BudgetExhaustedError);
      if (transient && this.shouldRetry(response.status, idempotent) && attempt < this.retry.maxRetries) {
        await this.sleep(retryDelayMs(this.retry, attempt, error.retryAfter), options.signal);
        continue;
      }
      throw error;
    }
  }

  /** Open a streaming response (no automatic retries; callers handle resume). */
  async stream(method: string, path: string, options: StreamOptions = {}): Promise<Response> {
    const verb = method.toUpperCase();
    const requestId = newKey();
    const headers = await this.headers(verb, options.headers, undefined, requestId);
    const connect = new AbortController();
    const timer = setTimeout(
      () => connect.abort(new DOMException("connect timeout", "TimeoutError")),
      options.connectTimeoutMs ?? this.timeoutMs,
    );
    const signals = [connect.signal];
    if (options.signal) signals.push(options.signal);
    let response: Response;
    try {
      response = await this.fetchImpl(this.url(path, options.query, options.absoluteUrl), {
        method: verb,
        headers,
        signal: AbortSignal.any(signals),
        redirect: "manual",
      });
    } catch (error) {
      if (options.signal?.aborted) throw options.signal.reason ?? error;
      throw new ConnectionFailedError(`cannot reach the BugClone API (${describe(error)})`, {
        requestId,
        cause: error,
      });
    } finally {
      clearTimeout(timer);
    }
    if (!response.ok) {
      const error = await errorFromResponse(response);
      error.requestId ??= requestId;
      throw error;
    }
    return response;
  }
}

export { BugCloneApiError };
