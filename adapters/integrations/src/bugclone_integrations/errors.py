# SPDX-License-Identifier: Apache-2.0
"""Typed integration errors.

Every error derives from :class:`bugclone_domain.errors.BugCloneError`, so the API maps it onto the
standard error envelope. Messages and details only ever contain the provider name, the logical
operation, the HTTP status, a provider request id and remediation text: never tokens, request or
response bodies, issue text or webhook payloads.
"""

from __future__ import annotations

from typing import Any

from bugclone_domain.enums import ErrorCode
from bugclone_domain.errors import BugCloneError


class IntegrationError(BugCloneError):
    """Base class for integration failures."""

    code = ErrorCode.BACKEND_UNAVAILABLE

    def __init__(
        self,
        message: str,
        *,
        provider: str,
        operation: str | None = None,
        status_code: int | None = None,
        remediation: str | None = None,
        code: ErrorCode | None = None,
        details: dict[str, Any] | None = None,
    ) -> None:
        merged: dict[str, Any] = {"provider": provider}
        if operation is not None:
            merged["operation"] = operation
        if status_code is not None:
            merged["status_code"] = status_code
        if remediation is not None:
            merged["remediation"] = remediation
        merged.update(details or {})
        super().__init__(message, code=code, details=merged)
        self.provider = provider
        self.operation = operation
        self.status_code = status_code
        self.remediation = remediation


class IntegrationAuthError(IntegrationError):
    """The provider rejected the credentials (missing, invalid, revoked or expired token)."""

    code = ErrorCode.UNAUTHENTICATED


class IntegrationScopeError(IntegrationError):
    """The credentials are valid but lack the scope / repository / channel permission."""

    code = ErrorCode.FORBIDDEN


class IntegrationPolicyError(IntegrationError):
    """A BugClone policy forbids the operation (allowlist, opt-in, unsafe path, ...)."""

    code = ErrorCode.POLICY_DENIED


class IntegrationNotFoundError(IntegrationError):
    """The resource does not exist or is not visible with the configured credentials."""

    code = ErrorCode.NOT_FOUND


class IntegrationValidationError(IntegrationError):
    """The provider rejected the request payload (HTTP 400/422 or a GraphQL input error)."""

    code = ErrorCode.VALIDATION_FAILED


class IntegrationConflictError(IntegrationError):
    """The provider reported a conflict (existing branch, existing pull request, version clash)."""

    code = ErrorCode.CONFLICT


class RateLimitedError(IntegrationError):
    """The provider rate limit is exhausted and the wait exceeds the configured budget."""

    code = ErrorCode.QUOTA_EXCEEDED

    def __init__(self, message: str, *, provider: str, retry_after_s: float | None = None, **kwargs: Any) -> None:
        details = dict(kwargs.pop("details", None) or {})
        if retry_after_s is not None:
            details["retry_after_s"] = round(retry_after_s, 3)
        super().__init__(message, provider=provider, details=details, **kwargs)
        self.retry_after_s = retry_after_s


class IntegrationUnavailableError(IntegrationError):
    """Transport failure, timeout or provider-side 5xx after retries."""

    code = ErrorCode.BACKEND_UNAVAILABLE


class IntegrationResponseError(IntegrationError):
    """The provider answered with an unexpected or oversized response shape."""

    code = ErrorCode.SCHEMA_MISMATCH


class UnsupportedOperationError(IntegrationError):
    """The provider (or the configured mode) does not support the requested capability."""

    code = ErrorCode.UNSUPPORTED_PROFILE


class SecretResolutionError(IntegrationError):
    """A secret reference cannot be resolved (env var unset, file missing, backend absent)."""

    code = ErrorCode.BACKEND_UNAVAILABLE


class PayloadTooLargeError(IntegrationError):
    code = ErrorCode.PAYLOAD_TOO_LARGE


class PublishBlockedError(IntegrationError):
    """Outbound content was blocked by the redaction gate (canary, private key, sensitive value)."""

    code = ErrorCode.POLICY_DENIED


class PublishApprovalError(IntegrationError):
    """Approval missing, not granted, expired, consumed or bound to a different scope.

    ``code`` is one of APPROVAL_REQUIRED, APPROVAL_EXPIRED or APPROVAL_SCOPE_MISMATCH.
    """

    code = ErrorCode.APPROVAL_REQUIRED


class WebhookVerificationError(IntegrationError):
    """Signature / token / timestamp verification failed. Nothing of the payload was processed."""

    code = ErrorCode.UNAUTHENTICATED


class WebhookPayloadError(IntegrationError):
    """The (verified) webhook payload is malformed or lacks the fields needed for deduplication."""

    code = ErrorCode.INVALID_REQUEST


__all__ = [
    "IntegrationAuthError",
    "IntegrationConflictError",
    "IntegrationError",
    "IntegrationNotFoundError",
    "IntegrationPolicyError",
    "IntegrationResponseError",
    "IntegrationScopeError",
    "IntegrationUnavailableError",
    "IntegrationValidationError",
    "PayloadTooLargeError",
    "PublishApprovalError",
    "PublishBlockedError",
    "RateLimitedError",
    "SecretResolutionError",
    "UnsupportedOperationError",
    "WebhookPayloadError",
    "WebhookVerificationError",
]
