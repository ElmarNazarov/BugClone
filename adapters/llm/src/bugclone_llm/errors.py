# SPDX-License-Identifier: Apache-2.0
"""Typed model-provider errors (§8.4 error classes).

Providers raise :class:`ModelError` internally; the public ``generate`` / ``call`` entry points turn it
into a failed :class:`~bugclone_domain.models.llm.StructuredModelResult`. Messages never contain
secrets, API keys, prompts or raw model output.
"""

from __future__ import annotations

from typing import Any

from bugclone_domain.enums import ErrorCode, ModelErrorClass
from bugclone_domain.errors import BugCloneError
from bugclone_domain.models.llm import StructuredModelResult

_CODE_BY_CLASS: dict[ModelErrorClass, ErrorCode] = {
    ModelErrorClass.UNAVAILABLE: ErrorCode.BACKEND_UNAVAILABLE,
    ModelErrorClass.TIMEOUT: ErrorCode.BACKEND_UNAVAILABLE,
    ModelErrorClass.QUOTA: ErrorCode.QUOTA_EXCEEDED,
    ModelErrorClass.UNSUPPORTED_MEDIA: ErrorCode.UNSUPPORTED_MEDIA,
    ModelErrorClass.INVALID_SCHEMA: ErrorCode.SCHEMA_MISMATCH,
    ModelErrorClass.DENIED_BY_POLICY: ErrorCode.POLICY_DENIED,
}

# Transient classes that may be retried by the transport layer (bounded, §T-27).
RETRYABLE_BY_DEFAULT: frozenset[ModelErrorClass] = frozenset({ModelErrorClass.UNAVAILABLE, ModelErrorClass.TIMEOUT})


class ModelError(BugCloneError):
    """A classified provider failure. ``retryable`` marks transient transport errors."""

    def __init__(
        self,
        error_class: ModelErrorClass,
        message: str,
        *,
        retryable: bool | None = None,
        retry_after_s: float | None = None,
        details: dict[str, Any] | None = None,
    ) -> None:
        super().__init__(message, code=_CODE_BY_CLASS[error_class], details=details)
        self.error_class = error_class
        self.retryable = error_class in RETRYABLE_BY_DEFAULT if retryable is None else retryable
        self.retry_after_s = retry_after_s


class StructuredCallError(BugCloneError):
    """Raised by :func:`raise_for_result` for callers that prefer exceptions over result objects."""

    def __init__(self, result: StructuredModelResult) -> None:
        error_class = result.error_class or ModelErrorClass.UNAVAILABLE
        super().__init__(
            result.error_message or f"model call failed ({error_class.value})",
            code=_CODE_BY_CLASS[error_class],
            details={
                "error_class": error_class.value,
                "provider": result.provider,
                "model": result.model,
                "prompt_version": result.prompt_version,
                "attempts": result.attempts,
            },
        )
        self.result = result
        self.error_class = error_class


def raise_for_result(result: StructuredModelResult) -> dict[str, Any]:
    """Return ``result.data`` for a successful result, raise :class:`StructuredCallError` otherwise."""
    if result.ok and result.data is not None:
        return result.data
    raise StructuredCallError(result)


def error_code_for(error_class: ModelErrorClass) -> ErrorCode:
    return _CODE_BY_CLASS[error_class]
