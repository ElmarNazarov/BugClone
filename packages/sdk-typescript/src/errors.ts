// SPDX-License-Identifier: Apache-2.0
/**
 * Typed errors built from the stable error envelope (Master spec §10.1), mirroring the Python SDK.
 * Messages come from the server envelope, which is sanitized server-side; non-envelope bodies are
 * never copied into errors.
 */
import { ERROR_CODES, type ErrorCode } from "./types.js";

const MAX_MESSAGE = 2000;
const MAX_ERROR_BODY_BYTES = 64 * 1024;

export interface ErrorOptions {
  statusCode?: number | undefined;
  code?: string | undefined;
  requestId?: string | undefined;
  details?: Record<string, unknown> | undefined;
  retryAfter?: number | undefined;
  cause?: unknown;
}

/** Base class of every SDK error. */
export class BugCloneError extends Error {
  /** Canonical code (unknown server codes map to `INTERNAL`; see `rawCode`). */
  readonly code: ErrorCode;
  /** The code exactly as the server sent it. */
  readonly rawCode: string;
  readonly details: Record<string, unknown>;
  static readonly defaultCode: ErrorCode = "INTERNAL";

  constructor(message: string, options: ErrorOptions = {}) {
    super(message, options.cause === undefined ? undefined : { cause: options.cause });
    this.name = new.target.name;
    const fallback = (new.target as unknown as typeof BugCloneError).defaultCode;
    this.rawCode = options.code ?? fallback;
    this.code = isErrorCode(options.code) ? options.code : fallback;
    this.details = options.details ?? {};
  }
}

/** An error response (or transport failure) from the BugClone API. */
export class BugCloneApiError extends BugCloneError {
  readonly statusCode: number | undefined;
  requestId: string | undefined;
  readonly retryAfter: number | undefined;

  constructor(message: string, options: ErrorOptions = {}) {
    super(message, options);
    this.statusCode = options.statusCode;
    this.requestId = options.requestId;
    this.retryAfter = options.retryAfter;
  }

  override toString(): string {
    const parts = [`${this.name}: ${this.message}`];
    if (this.statusCode) parts.push(`(HTTP ${this.statusCode}, ${this.rawCode})`);
    if (this.requestId) parts.push(`[request ${this.requestId}]`);
    return parts.join(" ");
  }
}

export class BadRequestError extends BugCloneApiError {
  static override readonly defaultCode: ErrorCode = "INVALID_REQUEST";
}
export class UnauthenticatedError extends BugCloneApiError {
  static override readonly defaultCode: ErrorCode = "UNAUTHENTICATED";
}
export class ForbiddenError extends BugCloneApiError {
  static override readonly defaultCode: ErrorCode = "FORBIDDEN";
}
export class PolicyDeniedError extends ForbiddenError {
  static override readonly defaultCode: ErrorCode = "POLICY_DENIED";
}
/** HTTP 403 `APPROVAL_REQUIRED`: a human must review `approvalId` before retrying. */
export class ApprovalRequiredError extends ForbiddenError {
  static override readonly defaultCode: ErrorCode = "APPROVAL_REQUIRED";
  readonly approvalId: string | undefined;
  constructor(message: string, options: ErrorOptions = {}) {
    super(message, options);
    const id = this.details["approval_id"];
    this.approvalId = id === undefined || id === null ? undefined : String(id);
  }
}
/** The referenced approval expired or its scope no longer matches (T-21, T-29). */
export class ApprovalInvalidError extends ForbiddenError {
  static override readonly defaultCode: ErrorCode = "APPROVAL_EXPIRED";
}
export class NotFoundError extends BugCloneApiError {
  static override readonly defaultCode: ErrorCode = "NOT_FOUND";
}
export class ConflictError extends BugCloneApiError {
  static override readonly defaultCode: ErrorCode = "CONFLICT";
}
/** Same Idempotency-Key reused with a different request (NFR-15, T-20). */
export class IdempotencyConflictError extends ConflictError {
  static override readonly defaultCode: ErrorCode = "IDEMPOTENCY_CONFLICT";
}
/** Optimistic-concurrency mismatch (If-Match / expected_version). */
export class VersionConflictError extends ConflictError {
  static override readonly defaultCode: ErrorCode = "VERSION_CONFLICT";
}
/** HTTP 410: e.g. an SSE resume cursor outside the retention window. */
export class GoneError extends BugCloneApiError {
  static override readonly defaultCode: ErrorCode = "CONFLICT";
}
export class PayloadTooLargeError extends BugCloneApiError {
  static override readonly defaultCode: ErrorCode = "PAYLOAD_TOO_LARGE";
}
export class UnsupportedMediaError extends BugCloneApiError {
  static override readonly defaultCode: ErrorCode = "UNSUPPORTED_MEDIA";
}
/** Server-side validation failure, or a request the SDK refuses to send. */
export class ValidationFailedError extends BugCloneApiError {
  static override readonly defaultCode: ErrorCode = "VALIDATION_FAILED";
}
export class RateLimitedError extends BugCloneApiError {
  static override readonly defaultCode: ErrorCode = "QUOTA_EXCEEDED";
}
export class BudgetExhaustedError extends RateLimitedError {
  static override readonly defaultCode: ErrorCode = "BUDGET_EXHAUSTED";
}
export class ServerError extends BugCloneApiError {
  static override readonly defaultCode: ErrorCode = "INTERNAL";
}
export class ServerUnavailableError extends BugCloneApiError {
  static override readonly defaultCode: ErrorCode = "BACKEND_UNAVAILABLE";
}
/** The API could not be reached (connection refused, DNS, TLS, timeout). */
export class ConnectionFailedError extends ServerUnavailableError {}
/** The API answered with a body that does not match the documented contract. */
export class InvalidResponseError extends BugCloneApiError {
  static override readonly defaultCode: ErrorCode = "SCHEMA_MISMATCH";
}
export interface WaitTimeoutOptions extends ErrorOptions {
  /** What was waited on: `run`, `capsule`, `campaign`, `experiment` or `fix_proposal`. */
  resource?: string | undefined;
  resourceId?: string | undefined;
  timeoutMs?: number | undefined;
  /** The last polled object (undefined when no poll finished in time). */
  last?: unknown;
  lastStatus?: string | undefined;
}

/**
 * A polling helper (`waitForRun`, ...) ran past its deadline. Nothing on the server is cancelled:
 * the operation keeps running, and `last`/`lastStatus` show where it was.
 */
export class WaitTimeoutError extends BugCloneError {
  static override readonly defaultCode: ErrorCode = "BACKEND_UNAVAILABLE";
  readonly resource: string | undefined;
  readonly resourceId: string | undefined;
  readonly timeoutMs: number | undefined;
  readonly last: unknown;
  readonly lastStatus: string | undefined;

  constructor(message: string, options: WaitTimeoutOptions = {}) {
    super(message, options);
    this.resource = options.resource;
    this.resourceId = options.resourceId;
    this.timeoutMs = options.timeoutMs;
    this.last = options.last;
    this.lastStatus = options.lastStatus;
  }
}

type ApiErrorClass = new (message: string, options?: ErrorOptions) => BugCloneApiError;

const BY_CODE: Record<ErrorCode, ApiErrorClass> = {
  INVALID_REQUEST: BadRequestError,
  UNAUTHENTICATED: UnauthenticatedError,
  FORBIDDEN: ForbiddenError,
  POLICY_DENIED: PolicyDeniedError,
  APPROVAL_REQUIRED: ApprovalRequiredError,
  APPROVAL_EXPIRED: ApprovalInvalidError,
  APPROVAL_SCOPE_MISMATCH: ApprovalInvalidError,
  NOT_FOUND: NotFoundError,
  CONFLICT: ConflictError,
  IDEMPOTENCY_CONFLICT: IdempotencyConflictError,
  VERSION_CONFLICT: VersionConflictError,
  PAYLOAD_TOO_LARGE: PayloadTooLargeError,
  UNSUPPORTED_MEDIA: UnsupportedMediaError,
  VALIDATION_FAILED: ValidationFailedError,
  UNSUPPORTED_CONSTRAINT: ValidationFailedError,
  UNSUPPORTED_PROFILE: ValidationFailedError,
  SCHEMA_MISMATCH: ValidationFailedError,
  DEPENDENCY_MISMATCH: ValidationFailedError,
  INTEGRITY_ERROR: ValidationFailedError,
  QUOTA_EXCEEDED: RateLimitedError,
  BUDGET_EXHAUSTED: BudgetExhaustedError,
  BACKEND_UNAVAILABLE: ServerUnavailableError,
  ENGINE_ERROR: ServerError,
  INTERNAL: ServerError,
};

const BY_STATUS: Record<number, ApiErrorClass> = {
  400: BadRequestError,
  401: UnauthenticatedError,
  403: ForbiddenError,
  404: NotFoundError,
  409: ConflictError,
  410: GoneError,
  413: PayloadTooLargeError,
  415: UnsupportedMediaError,
  422: ValidationFailedError,
  429: RateLimitedError,
  500: ServerError,
  502: ServerUnavailableError,
  503: ServerUnavailableError,
  504: ServerUnavailableError,
};

export function isErrorCode(value: unknown): value is ErrorCode {
  return typeof value === "string" && (ERROR_CODES as readonly string[]).includes(value);
}

function byStatus(status: number): ApiErrorClass {
  return BY_STATUS[status] ?? (status >= 500 ? ServerError : BugCloneApiError);
}

function parseRetryAfter(value: string | null): number | undefined {
  if (value === null || value.trim() === "") return undefined;
  const seconds = Number(value);
  return Number.isFinite(seconds) && seconds >= 0 ? seconds : undefined;
}

async function readCapped(response: Response): Promise<string> {
  if (!response.body) return "";
  const reader = response.body.getReader();
  const chunks: Uint8Array[] = [];
  let total = 0;
  try {
    for (;;) {
      const { done, value } = await reader.read();
      if (done) break;
      total += value.byteLength;
      if (total > MAX_ERROR_BODY_BYTES) break;
      chunks.push(value);
    }
  } finally {
    void reader.cancel().catch(() => undefined);
  }
  return new TextDecoder().decode(concatBytes(chunks));
}

export function concatBytes(chunks: Uint8Array[]): Uint8Array {
  const size = chunks.reduce((sum, chunk) => sum + chunk.byteLength, 0);
  const out = new Uint8Array(size);
  let offset = 0;
  for (const chunk of chunks) {
    out.set(chunk, offset);
    offset += chunk.byteLength;
  }
  return out;
}

/** Map an HTTP error response to the most specific typed error (consumes the body). */
export async function errorFromResponse(response: Response): Promise<BugCloneApiError> {
  const status = response.status;
  let requestId = response.headers.get("X-Request-ID") ?? undefined;
  const retryAfter = parseRetryAfter(response.headers.get("Retry-After"));
  let body: unknown;
  try {
    body = JSON.parse(await readCapped(response));
  } catch {
    body = undefined;
  }
  const error = isRecord(body) && isRecord(body["error"]) ? body["error"] : undefined;
  if (error) {
    const rawCode = typeof error["code"] === "string" ? error["code"] : "";
    const message = (
      typeof error["message"] === "string" && error["message"] ? error["message"] : `HTTP ${status}`
    ).slice(0, MAX_MESSAGE);
    const details = isRecord(error["details"]) ? error["details"] : {};
    if (typeof error["request_id"] === "string" && error["request_id"]) requestId = error["request_id"];
    let cls = isErrorCode(rawCode) ? BY_CODE[rawCode] : byStatus(status);
    if (status === 410) cls = GoneError;
    return new cls(message, {
      statusCode: status,
      code: rawCode || undefined,
      requestId,
      details,
      retryAfter,
    });
  }
  const cls = byStatus(status);
  const reason = response.statusText || "error";
  return new cls(`HTTP ${status} ${reason}`, { statusCode: status, requestId, retryAfter });
}

export function isRecord(value: unknown): value is Record<string, unknown> {
  return value !== null && typeof value === "object" && !Array.isArray(value);
}
