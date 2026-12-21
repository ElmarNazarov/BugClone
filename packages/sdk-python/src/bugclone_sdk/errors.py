# SPDX-License-Identifier: Apache-2.0
"""Typed SDK errors built from the stable error envelope (§10.1).

Every class derives from :class:`BugCloneAPIError` *and* from the matching
``bugclone_domain.errors`` class, so callers may catch either family (e.g. ``NotFound`` or
``bugclone_domain.errors.NotFoundError``). Messages come from the server envelope, which is
sanitized server-side; non-envelope bodies are never copied into exceptions.
"""

from __future__ import annotations

from typing import Any

import httpx

from bugclone_domain.enums import ErrorCode
from bugclone_domain.errors import (
    ApprovalRequiredError,
    BackendUnavailableError,
    BudgetExhaustedError,
    BugCloneError,
    ConflictError,
    ForbiddenError,
    NotFoundError,
    PolicyDeniedError,
    UnauthenticatedError,
    ValidationFailedError,
)


class BugCloneAPIError(BugCloneError):
    """An error response (or transport failure) from the BugClone API."""

    def __init__(
        self,
        message: str,
        *,
        status_code: int | None = None,
        code: ErrorCode | str | None = None,
        request_id: str | None = None,
        details: dict[str, Any] | None = None,
        retry_after: float | None = None,
    ) -> None:
        resolved = _coerce_code(code) if code is not None else type(self).code
        BugCloneError.__init__(self, message, code=resolved, details=details)
        self.status_code = status_code
        self.request_id = request_id
        self.retry_after = retry_after
        self.raw_code = str(code) if code is not None else str(resolved)

    def __str__(self) -> str:
        parts = [self.message]
        if self.status_code:
            parts.append(f"(HTTP {self.status_code}, {self.raw_code})")
        if self.request_id:
            parts.append(f"[request {self.request_id}]")
        return " ".join(parts)


def _coerce_code(code: ErrorCode | str) -> ErrorCode:
    if isinstance(code, ErrorCode):
        return code
    try:
        return ErrorCode(code)
    except ValueError:
        return ErrorCode.INTERNAL


class BadRequest(BugCloneAPIError):
    code = ErrorCode.INVALID_REQUEST


class Unauthenticated(BugCloneAPIError, UnauthenticatedError):
    code = ErrorCode.UNAUTHENTICATED


class Forbidden(BugCloneAPIError, ForbiddenError):
    code = ErrorCode.FORBIDDEN


class PolicyDenied(Forbidden, PolicyDeniedError):
    code = ErrorCode.POLICY_DENIED


class ApprovalRequired(Forbidden, ApprovalRequiredError):
    """HTTP 403 ``APPROVAL_REQUIRED``: a human must review ``approval_id`` before retrying."""

    code = ErrorCode.APPROVAL_REQUIRED

    def __init__(self, message: str, **kwargs: Any) -> None:
        super().__init__(message, **kwargs)
        approval_id = self.details.get("approval_id")
        #: The approval to review; ``""`` when the server did not name one (the domain type is ``str``).
        self.approval_id = str(approval_id) if approval_id is not None else ""


class ApprovalInvalid(Forbidden):
    """The referenced approval expired or its scope no longer matches (T-21, T-29)."""

    code = ErrorCode.APPROVAL_EXPIRED


class NotFound(BugCloneAPIError, NotFoundError):
    code = ErrorCode.NOT_FOUND


class Conflict(BugCloneAPIError, ConflictError):
    code = ErrorCode.CONFLICT


class IdempotencyConflict(Conflict):
    """Same Idempotency-Key reused with a different request (NFR-15, T-20)."""

    code = ErrorCode.IDEMPOTENCY_CONFLICT


class VersionConflict(Conflict):
    """Optimistic-concurrency mismatch (If-Match / expected_version)."""

    code = ErrorCode.VERSION_CONFLICT


class Gone(BugCloneAPIError):
    """HTTP 410: e.g. an SSE resume cursor outside the retention window."""

    code = ErrorCode.CONFLICT


class PayloadTooLarge(BugCloneAPIError):
    code = ErrorCode.PAYLOAD_TOO_LARGE


class UnsupportedMedia(BugCloneAPIError):
    code = ErrorCode.UNSUPPORTED_MEDIA


class ValidationFailed(BugCloneAPIError, ValidationFailedError):
    code = ErrorCode.VALIDATION_FAILED


class RateLimited(BugCloneAPIError):
    code = ErrorCode.QUOTA_EXCEEDED


class BudgetExhausted(RateLimited, BudgetExhaustedError):
    code = ErrorCode.BUDGET_EXHAUSTED


class ServerError(BugCloneAPIError):
    code = ErrorCode.INTERNAL


class ServerUnavailable(BugCloneAPIError, BackendUnavailableError):
    code = ErrorCode.BACKEND_UNAVAILABLE


class ConnectionFailed(ServerUnavailable):
    """The API could not be reached (connection refused, DNS, TLS, timeout)."""


class InvalidResponse(BugCloneAPIError):
    """The API answered with a body that does not match the documented contract."""

    code = ErrorCode.SCHEMA_MISMATCH


class WaitTimeout(TimeoutError):
    """A ``wait_for_*`` helper gave up before the object reached a stopping state.

    It is a ``TimeoutError`` (so ``except TimeoutError`` keeps working) and carries what was waited on:
    ``resource`` (``run``, ``capsule``, ``campaign``, ``experiment``, ``fix_proposal``), ``resource_id``,
    ``timeout`` in seconds, ``last_status`` and the last polled DTO in ``last`` (``None`` when no poll
    finished in time). Nothing on the server is cancelled: the operation keeps running.
    """

    def __init__(
        self, resource: str, resource_id: str, timeout: float, *, last: Any = None, last_status: str | None = None
    ) -> None:
        self.resource = resource
        self.resource_id = resource_id
        self.timeout = timeout
        self.last = last
        self.last_status = last_status
        state = f" (last status {last_status})" if last_status else ""
        super().__init__(f"timed out after {timeout:g}s waiting for {resource} {resource_id}{state}")


_BY_CODE: dict[ErrorCode, type[BugCloneAPIError]] = {
    ErrorCode.INVALID_REQUEST: BadRequest,
    ErrorCode.UNAUTHENTICATED: Unauthenticated,
    ErrorCode.FORBIDDEN: Forbidden,
    ErrorCode.POLICY_DENIED: PolicyDenied,
    ErrorCode.APPROVAL_REQUIRED: ApprovalRequired,
    ErrorCode.APPROVAL_EXPIRED: ApprovalInvalid,
    ErrorCode.APPROVAL_SCOPE_MISMATCH: ApprovalInvalid,
    ErrorCode.NOT_FOUND: NotFound,
    ErrorCode.CONFLICT: Conflict,
    ErrorCode.IDEMPOTENCY_CONFLICT: IdempotencyConflict,
    ErrorCode.VERSION_CONFLICT: VersionConflict,
    ErrorCode.PAYLOAD_TOO_LARGE: PayloadTooLarge,
    ErrorCode.UNSUPPORTED_MEDIA: UnsupportedMedia,
    ErrorCode.VALIDATION_FAILED: ValidationFailed,
    ErrorCode.UNSUPPORTED_CONSTRAINT: ValidationFailed,
    ErrorCode.UNSUPPORTED_PROFILE: ValidationFailed,
    ErrorCode.SCHEMA_MISMATCH: ValidationFailed,
    ErrorCode.DEPENDENCY_MISMATCH: ValidationFailed,
    ErrorCode.INTEGRITY_ERROR: ValidationFailed,
    ErrorCode.QUOTA_EXCEEDED: RateLimited,
    ErrorCode.BUDGET_EXHAUSTED: BudgetExhausted,
    ErrorCode.BACKEND_UNAVAILABLE: ServerUnavailable,
    ErrorCode.ENGINE_ERROR: ServerError,
    ErrorCode.INTERNAL: ServerError,
}

_BY_STATUS: dict[int, type[BugCloneAPIError]] = {
    400: BadRequest,
    401: Unauthenticated,
    403: Forbidden,
    404: NotFound,
    409: Conflict,
    410: Gone,
    413: PayloadTooLarge,
    415: UnsupportedMedia,
    422: ValidationFailed,
    429: RateLimited,
    500: ServerError,
    502: ServerUnavailable,
    503: ServerUnavailable,
    504: ServerUnavailable,
}


def _retry_after(response: httpx.Response) -> float | None:
    value = response.headers.get("Retry-After")
    if value is None:
        return None
    try:
        seconds = float(value)
    except ValueError:
        return None
    return seconds if seconds >= 0 else None


def error_from_response(response: httpx.Response) -> BugCloneAPIError:
    """Map an HTTP error response to the most specific typed error."""
    status = response.status_code
    request_id = response.headers.get("X-Request-ID")
    retry_after = _retry_after(response)
    body: Any = None
    try:
        body = response.json()
    except ValueError:
        body = None
    if isinstance(body, dict) and isinstance(body.get("error"), dict):
        err = body["error"]
        raw_code = str(err.get("code") or "")
        message = str(err.get("message") or f"HTTP {status}")[:2000]
        details = err.get("details") if isinstance(err.get("details"), dict) else {}
        request_id = err.get("request_id") or request_id
        try:
            cls = _BY_CODE[ErrorCode(raw_code)]
        except ValueError:
            cls = _BY_STATUS.get(status, ServerError if status >= 500 else BugCloneAPIError)
        if status == 410:
            cls = Gone
        return cls(
            message,
            status_code=status,
            code=raw_code or None,
            request_id=request_id,
            details=details,
            retry_after=retry_after,
        )
    cls = _BY_STATUS.get(status, ServerError if status >= 500 else BugCloneAPIError)
    reason = response.reason_phrase or "error"
    return cls(f"HTTP {status} {reason}", status_code=status, request_id=request_id, retry_after=retry_after)
