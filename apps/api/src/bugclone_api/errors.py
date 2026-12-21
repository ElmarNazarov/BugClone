# SPDX-License-Identifier: Apache-2.0
"""Typed error helpers on top of ``bugclone_domain.errors`` (codes the domain hierarchy has no class for)."""

from __future__ import annotations

from typing import Any

from bugclone_domain.enums import ErrorCode
from bugclone_domain.errors import BugCloneError, ConflictError, ValidationFailedError


class InvalidRequestError(BugCloneError):
    code = ErrorCode.INVALID_REQUEST


class VersionConflictError(ConflictError):
    code = ErrorCode.VERSION_CONFLICT


class IdempotencyConflictError(ConflictError):
    code = ErrorCode.IDEMPOTENCY_CONFLICT


class PayloadTooLargeError(BugCloneError):
    code = ErrorCode.PAYLOAD_TOO_LARGE


class UnsupportedMediaError(BugCloneError):
    code = ErrorCode.UNSUPPORTED_MEDIA


class QuotaExceededError(BugCloneError):
    code = ErrorCode.QUOTA_EXCEEDED

    def __init__(self, message: str, *, retry_after_seconds: float, details: dict[str, Any] | None = None):
        super().__init__(message, details={"retry_after_seconds": round(retry_after_seconds, 3), **(details or {})})
        self.retry_after_seconds = retry_after_seconds


class ApprovalExpiredError(BugCloneError):
    code = ErrorCode.APPROVAL_EXPIRED


class ApprovalScopeMismatchError(BugCloneError):
    code = ErrorCode.APPROVAL_SCOPE_MISMATCH


def validation_failed(message: str, **details: Any) -> ValidationFailedError:
    return ValidationFailedError(message, details=details)
