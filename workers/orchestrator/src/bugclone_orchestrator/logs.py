# SPDX-License-Identifier: Apache-2.0
"""Structured JSON logging with privacy redaction (TH-13, NFR-16).

Log records carry identifiers (run, case, activity, event type) and outcome codes only. Every
handler installed here runs ``bugclone_privacy.RedactingLogFilter`` so that a value that slips into
a message (token, password, connection string, e-mail) is replaced by a typed placeholder before it
is written. Exceptions are rendered as type names plus their redacted message, never with locals.
"""

from __future__ import annotations

import json
import logging
import sys
from datetime import UTC, datetime
from typing import Any, TextIO

from bugclone_privacy import RedactingLogFilter

LOGGER_NAME = "bugclone_orchestrator"
_STANDARD = set(logging.LogRecord("x", 0, "x", 0, "x", None, None).__dict__) | {"message", "asctime"}
_ALLOWED_EXTRA_TYPES = (str, int, float, bool, type(None))


def get_logger(name: str | None = None) -> logging.Logger:
    return logging.getLogger(LOGGER_NAME if not name else f"{LOGGER_NAME}.{name}")


class JsonFormatter(logging.Formatter):
    """One JSON object per line: ``ts``, ``level``, ``logger``, ``msg`` and scalar ``extra`` fields."""

    def format(self, record: logging.LogRecord) -> str:
        payload: dict[str, Any] = {
            "ts": datetime.fromtimestamp(record.created, UTC).isoformat(timespec="milliseconds"),
            "level": record.levelname.lower(),
            "logger": record.name,
            "msg": record.getMessage(),
        }
        for key, value in record.__dict__.items():
            if key in _STANDARD or key.startswith("_"):
                continue
            payload[key] = value if isinstance(value, _ALLOWED_EXTRA_TYPES) else str(value)
        if record.exc_text:
            payload["error"] = record.exc_text.splitlines()[-1][:500]
        elif record.exc_info and record.exc_info[1] is not None:
            exc = record.exc_info[1]
            payload["error"] = f"{type(exc).__name__}: {str(exc)[:400]}"
        return json.dumps(payload, ensure_ascii=False, default=str)


def configure_logging(level: str | int = "INFO", *, stream: TextIO | None = None, json_output: bool = True) -> None:
    """Install one redacting handler on the orchestrator logger (idempotent)."""
    logger = get_logger()
    logger.setLevel(level if isinstance(level, int) else level.upper())
    for handler in list(logger.handlers):
        if getattr(handler, "_bugclone_orchestrator", False):
            logger.removeHandler(handler)
    handler = logging.StreamHandler(stream or sys.stderr)
    handler._bugclone_orchestrator = True  # type: ignore[attr-defined]
    handler.setFormatter(JsonFormatter() if json_output else logging.Formatter("%(levelname)s %(name)s %(message)s"))
    handler.addFilter(RedactingLogFilter())
    logger.addHandler(handler)
    logger.propagate = False
