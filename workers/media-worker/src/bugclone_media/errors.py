# SPDX-License-Identifier: Apache-2.0
"""Typed media errors. Messages never contain file contents."""

from __future__ import annotations

from typing import Any

from bugclone_domain.errors import ValidationFailedError


class UnsafeArchiveError(ValidationFailedError):
    """Archive rejected before or during extraction (T-02, TH-06). ``reason_code`` is stable:
    ``corrupt_archive``, ``path_traversal``, ``absolute_path``, ``invalid_name``, ``symlink_entry``,
    ``special_entry``, ``encrypted_entry``, ``unsupported_compression``, ``too_many_entries``,
    ``expanded_size_exceeded``, ``compression_ratio_exceeded``, ``size_mismatch``,
    ``duplicate_entry``, ``nested_archive``, ``destination_conflict``."""

    def __init__(self, reason_code: str, message: str, *, details: dict[str, Any] | None = None) -> None:
        super().__init__(message, details={"reason_code": reason_code, **(details or {})})
        self.reason_code = reason_code


class MediaRejectedError(ValidationFailedError):
    """Internal signal used by validators; converted into a ``ValidationReport``."""

    def __init__(self, code: str, message: str, *, metadata: dict[str, Any] | None = None) -> None:
        super().__init__(message, details={"code": code})
        self.reason_code = code
        self.metadata = metadata or {}
