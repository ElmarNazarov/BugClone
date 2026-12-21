# SPDX-License-Identifier: Apache-2.0
"""Log/telemetry redaction (TH-13): secrets, tokens, canaries and personal data never reach handlers."""

from __future__ import annotations

import logging
import traceback
from collections.abc import Iterable
from typing import Any

from bugclone_privacy.scanner import scan_text

# Attributes every LogRecord has; anything else was passed through ``extra=`` and is redacted too.
_STANDARD_ATTRS = frozenset(vars(logging.LogRecord("x", logging.INFO, "x", 0, "x", None, None))) | {
    "message",
    "asctime",
    "taskName",
}


class RedactingLogFilter(logging.Filter):
    """Rewrites each record in place: the formatted message, exception/stack text and string
    ``extra`` attributes are replaced by their redacted forms. The record is never dropped.

    Attach it to *handlers* (``install_log_redaction``) so records propagated from child loggers are
    covered as well; filters on a logger only see records logged directly to that logger.
    """

    def __init__(self, name: str = "", *, canaries: Iterable[str] = (), sensitive_values: Iterable[str] = ()) -> None:
        super().__init__(name)
        self._canaries = list(canaries)
        self._sensitive = list(sensitive_values)

    def add_sensitive_values(self, values: Iterable[str]) -> None:
        self._sensitive.extend(v for v in values if v)

    def add_canaries(self, values: Iterable[str]) -> None:
        self._canaries.extend(v for v in values if v)

    def _redact(self, text: str) -> str:
        return str(scan_text(text, canaries=self._canaries, sensitive_values=self._sensitive).redacted)

    def _redact_value(self, value: Any) -> Any:
        if isinstance(value, str):
            return self._redact(value)
        if isinstance(value, bool | int | float) or value is None:
            return value
        return self._redact(repr(value))

    def filter(self, record: logging.LogRecord) -> bool:
        try:
            message = record.getMessage()
        except Exception:  # malformed %-args: never let the raw args through
            message = f"{record.msg!s} (unformattable log arguments omitted)"
        record.msg = self._redact(message)
        record.args = ()
        if record.exc_info and record.exc_info[0] is not None:
            formatted = "".join(traceback.format_exception(*record.exc_info)).rstrip("\n")
            record.exc_text = self._redact(formatted)
            record.exc_info = None
        elif record.exc_text:
            record.exc_text = self._redact(record.exc_text)
        if record.stack_info:
            record.stack_info = self._redact(record.stack_info)
        for attr, value in list(vars(record).items()):
            if attr not in _STANDARD_ATTRS:
                setattr(record, attr, self._redact_value(value))
        return True


def install_log_redaction(
    logger: logging.Logger | None = None,
    *,
    canaries: Iterable[str] = (),
    sensitive_values: Iterable[str] = (),
) -> RedactingLogFilter:
    """Attach one shared :class:`RedactingLogFilter` to every handler of ``logger`` (root by default)."""
    target = logger or logging.getLogger()
    flt = RedactingLogFilter(canaries=canaries, sensitive_values=sensitive_values)
    for handler in target.handlers:
        if not any(isinstance(f, RedactingLogFilter) for f in handler.filters):
            handler.addFilter(flt)
    return flt
