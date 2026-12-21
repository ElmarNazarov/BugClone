# SPDX-License-Identifier: Apache-2.0
"""Typed adapter lifecycle errors (FP-01).

Every failure an adapter reports is one of the closed :class:`LifecycleError` codes from
``bugclone_domain.models.platform``. :class:`AdapterLifecycleError` is the raisable form; it maps the
lifecycle code onto the shared :class:`~bugclone_domain.enums.ErrorCode` so API layers can render the
standard error envelope. Messages must never contain secrets or raw user payloads.
"""

from __future__ import annotations

from typing import Any, Final, Literal, cast, get_args

from bugclone_domain.enums import ErrorCode
from bugclone_domain.errors import BugCloneError
from bugclone_domain.models.platform import LifecycleError

LifecycleErrorCode = Literal[
    "permission_denied",
    "timeout",
    "cancelled",
    "schema_mismatch",
    "partial_prepare",
    "missing_dependency",
    "corrupt_artifact",
    "unsupported",
    "incompatible_version",
]

LIFECYCLE_ERROR_CODES: Final[tuple[str, ...]] = tuple(get_args(LifecycleError.model_fields["code"].annotation))

_ERROR_CODE_MAP: Final[dict[str, ErrorCode]] = {
    "permission_denied": ErrorCode.POLICY_DENIED,
    "timeout": ErrorCode.BACKEND_UNAVAILABLE,
    "cancelled": ErrorCode.CONFLICT,
    "schema_mismatch": ErrorCode.SCHEMA_MISMATCH,
    "partial_prepare": ErrorCode.INTERNAL,
    "missing_dependency": ErrorCode.DEPENDENCY_MISMATCH,
    "corrupt_artifact": ErrorCode.INTEGRITY_ERROR,
    "unsupported": ErrorCode.UNSUPPORTED_PROFILE,
    "incompatible_version": ErrorCode.DEPENDENCY_MISMATCH,
}

#: Lifecycle codes a driver may retry (with a reset in between). Everything else is final.
RETRYABLE_CODES: Final[frozenset[str]] = frozenset({"timeout"})


class AdapterLifecycleError(BugCloneError):
    """Raisable typed lifecycle error. ``error`` returns the wire model."""

    def __init__(
        self,
        code: LifecycleErrorCode | str,
        message: str,
        *,
        remediation: str | None = None,
        stage: str | None = None,
        adapter: str | None = None,
        details: dict[str, Any] | None = None,
    ) -> None:
        if code not in LIFECYCLE_ERROR_CODES:
            raise ValueError(f"unknown lifecycle error code {code!r}")
        merged: dict[str, Any] = {"lifecycle_code": code}
        if stage:
            merged["stage"] = stage
        if adapter:
            merged["adapter"] = adapter
        if remediation:
            merged["remediation"] = remediation
        merged.update(details or {})
        super().__init__(message, code=_ERROR_CODE_MAP[code], details=merged)
        self.lifecycle_code: LifecycleErrorCode = cast(LifecycleErrorCode, code)
        self.remediation = remediation
        self.stage = stage
        self.adapter = adapter

    @property
    def error(self) -> LifecycleError:
        return LifecycleError(code=self.lifecycle_code, message=self.message, remediation=self.remediation)

    @property
    def retryable(self) -> bool:
        return self.lifecycle_code in RETRYABLE_CODES

    @classmethod
    def from_error(
        cls, error: LifecycleError, *, stage: str | None = None, adapter: str | None = None
    ) -> AdapterLifecycleError:
        return cls(error.code, error.message, remediation=error.remediation, stage=stage, adapter=adapter)

    def __repr__(self) -> str:
        return f"AdapterLifecycleError(code={self.lifecycle_code!r}, message={self.message!r})"


def lifecycle_error(code: LifecycleErrorCode, message: str, *, remediation: str | None = None) -> LifecycleError:
    """Build the wire model directly (for reports that are returned rather than raised)."""
    return LifecycleError(code=code, message=message, remediation=remediation)
