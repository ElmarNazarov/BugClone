# SPDX-License-Identifier: Apache-2.0
"""Stable error envelope (§10.1) and typed exception hierarchy shared by API, workers, CLI and SDK."""

from __future__ import annotations

from typing import Any

from pydantic import BaseModel, ConfigDict, Field

from bugclone_domain.enums import ErrorCode

HTTP_STATUS_BY_CODE: dict[ErrorCode, int] = {
    ErrorCode.INVALID_REQUEST: 400,
    ErrorCode.UNAUTHENTICATED: 401,
    ErrorCode.FORBIDDEN: 403,
    ErrorCode.POLICY_DENIED: 403,
    ErrorCode.APPROVAL_REQUIRED: 403,
    ErrorCode.APPROVAL_EXPIRED: 403,
    ErrorCode.APPROVAL_SCOPE_MISMATCH: 403,
    ErrorCode.NOT_FOUND: 404,
    ErrorCode.CONFLICT: 409,
    ErrorCode.IDEMPOTENCY_CONFLICT: 409,
    ErrorCode.VERSION_CONFLICT: 409,
    ErrorCode.PAYLOAD_TOO_LARGE: 413,
    ErrorCode.UNSUPPORTED_MEDIA: 415,
    ErrorCode.VALIDATION_FAILED: 422,
    ErrorCode.UNSUPPORTED_CONSTRAINT: 422,
    ErrorCode.UNSUPPORTED_PROFILE: 422,
    ErrorCode.SCHEMA_MISMATCH: 422,
    ErrorCode.DEPENDENCY_MISMATCH: 422,
    ErrorCode.INTEGRITY_ERROR: 422,
    ErrorCode.QUOTA_EXCEEDED: 429,
    ErrorCode.BUDGET_EXHAUSTED: 429,
    ErrorCode.BACKEND_UNAVAILABLE: 503,
    ErrorCode.ENGINE_ERROR: 500,
    ErrorCode.INTERNAL: 500,
}


class ErrorBody(BaseModel):
    model_config = ConfigDict(extra="forbid")

    code: ErrorCode
    message: str
    request_id: str | None = None
    details: dict[str, Any] = Field(default_factory=dict)


class ErrorEnvelope(BaseModel):
    model_config = ConfigDict(extra="forbid")

    error: ErrorBody


class BugCloneError(Exception):
    """Base typed error. ``message`` must never contain secrets or raw user payloads."""

    code: ErrorCode = ErrorCode.INTERNAL

    def __init__(self, message: str, *, code: ErrorCode | None = None, details: dict[str, Any] | None = None):
        super().__init__(message)
        if code is not None:
            self.code = code
        self.message = message
        self.details = details or {}

    @property
    def http_status(self) -> int:
        return HTTP_STATUS_BY_CODE.get(self.code, 500)

    def envelope(self, request_id: str | None = None) -> ErrorEnvelope:
        return ErrorEnvelope(
            error=ErrorBody(code=self.code, message=self.message, request_id=request_id, details=self.details)
        )


class NotFoundError(BugCloneError):
    code = ErrorCode.NOT_FOUND


class ForbiddenError(BugCloneError):
    code = ErrorCode.FORBIDDEN


class UnauthenticatedError(BugCloneError):
    code = ErrorCode.UNAUTHENTICATED


class PolicyDeniedError(BugCloneError):
    code = ErrorCode.POLICY_DENIED


class ConflictError(BugCloneError):
    code = ErrorCode.CONFLICT


class ValidationFailedError(BugCloneError):
    code = ErrorCode.VALIDATION_FAILED


class ApprovalRequiredError(BugCloneError):
    code = ErrorCode.APPROVAL_REQUIRED

    def __init__(self, message: str, *, approval_id: str, details: dict[str, Any] | None = None):
        merged = {"approval_id": approval_id, **(details or {})}
        super().__init__(message, details=merged)
        self.approval_id = approval_id


class BudgetExhaustedError(BugCloneError):
    code = ErrorCode.BUDGET_EXHAUSTED


class IntegrityError(BugCloneError):
    code = ErrorCode.INTEGRITY_ERROR


class UnsupportedError(BugCloneError):
    code = ErrorCode.UNSUPPORTED_PROFILE


class BackendUnavailableError(BugCloneError):
    code = ErrorCode.BACKEND_UNAVAILABLE


class UnsupportedConstraintError(BugCloneError):
    """A schema constraint cannot be honoured (FR-28, HTTP 422 ``UNSUPPORTED_CONSTRAINT``).

    Raised, for example, when no allowed load order satisfies a NOT NULL, non-deferrable foreign-key
    cycle, or when an opaque CHECK would have to be evaluated. The constraint is reported, never dropped.
    """

    code = ErrorCode.UNSUPPORTED_CONSTRAINT


class InvalidStateTransition(ConflictError):
    """Raised by state machines on a forbidden transition (e.g. mutation of a terminal run)."""
