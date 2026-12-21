# SPDX-License-Identifier: Apache-2.0
"""Typed store errors. Messages never contain payload bytes, credentials or tokens."""

from __future__ import annotations

from typing import Any

from bugclone_domain.enums import ErrorCode
from bugclone_domain.errors import (
    BackendUnavailableError,
    BugCloneError,
    ForbiddenError,
    NotFoundError,
    ValidationFailedError,
)


class PayloadTooLargeError(BugCloneError):
    """Upload exceeded ``max_bytes`` while streaming (HTTP 413)."""

    code = ErrorCode.PAYLOAD_TOO_LARGE

    def __init__(self, max_bytes: int, *, received_at_least: int) -> None:
        super().__init__(
            f"upload exceeds the limit of {max_bytes} bytes",
            details={"max_bytes": max_bytes, "received_at_least": received_at_least},
        )


class ArtifactNotFoundError(NotFoundError):
    """Artifact does not exist or is not visible to the caller (never reveals cross-project existence)."""

    def __init__(self, message: str = "artifact not found", *, details: dict[str, Any] | None = None) -> None:
        super().__init__(message, details=details)


class ArtifactAccessDeniedError(ForbiddenError):
    """Caller is a project member but lacks the scope needed for this classification."""


class InvalidIdentifierError(ValidationFailedError):
    """An id, media type or digest failed validation (path-traversal and Windows-safe checks)."""


class DownloadTokenError(ForbiddenError):
    """Base class of signed-download token failures."""


class DownloadTokenInvalidError(DownloadTokenError):
    def __init__(self, message: str = "download token is invalid") -> None:
        super().__init__(message, details={"reason": "invalid"})


class DownloadTokenExpiredError(DownloadTokenError):
    def __init__(self, message: str = "download token has expired") -> None:
        super().__init__(message, details={"reason": "expired"})


class StoragePathTooLongError(BackendUnavailableError):
    """The host refused a store path as too long (Windows ``MAX_PATH`` without long-path support, or a
    POSIX ``ENAMETOOLONG``). Reported as ``BACKEND_UNAVAILABLE`` (503) with remediation, never as a 500."""

    def __init__(self, length: int) -> None:
        super().__init__(
            "artifact store path is too long for this host",
            details={
                "path_length": length,
                "remediation": "use a shorter BUGCLONE_HOME / BUGCLONE_CAS_ROOT, or enable Win32 long paths "
                "(LongPathsEnabled) on Windows",
            },
        )
