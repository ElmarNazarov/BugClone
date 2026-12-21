# SPDX-License-Identifier: Apache-2.0
"""Typed errors raised by the datastore adapters.

Messages never contain raw dataset values; ``details`` carries table / column / row positions only.
"""

from __future__ import annotations

from typing import Any

from bugclone_domain.enums import ErrorCode
from bugclone_domain.errors import BugCloneError, ValidationFailedError


class UnsupportedConstraintError(BugCloneError):
    """A constraint cannot be honoured by an allowed load order (FR-28: ``UNSUPPORTED_CONSTRAINT``)."""

    code = ErrorCode.UNSUPPORTED_CONSTRAINT


class IntrospectionFormatError(BugCloneError):
    """Introspection rows do not have the shape produced by the adapter's own query."""

    code = ErrorCode.SCHEMA_MISMATCH


class FixtureValueError(ValidationFailedError):
    """A fixture value cannot be rendered for its column type (no value is ever echoed back)."""

    def __init__(
        self,
        message: str,
        *,
        table: str,
        column: str | None = None,
        row: int | None = None,
        kind: str = "type_mismatch",
        extra: dict[str, Any] | None = None,
    ) -> None:
        details: dict[str, Any] = {"table": table, "kind": kind}
        if column is not None:
            details["column"] = column
        if row is not None:
            details["row"] = row
        if extra:
            details.update(extra)
        super().__init__(message, details=details)
