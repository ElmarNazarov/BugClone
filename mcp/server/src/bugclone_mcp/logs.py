# SPDX-License-Identifier: Apache-2.0
"""stderr-only logging with credential redaction (stdout is reserved for the stdio protocol, §10.4)."""

from __future__ import annotations

import logging
import re
import sys

_PATTERNS = (
    re.compile(r"bct_[A-Za-z0-9_\-]{8,}"),
    re.compile(r"(?i)(bearer\s+)[A-Za-z0-9._~+/\-]+=*"),
    re.compile(r"eyJ[A-Za-z0-9_\-]{8,}\.[A-Za-z0-9_\-]+\.[A-Za-z0-9_\-]*"),
    re.compile(r"(?i)(token=)[^&\s\"']+"),
)


def redact(text: str) -> str:
    for pattern in _PATTERNS:
        text = pattern.sub(lambda m: (m.group(1) if m.groups() else "") + "[redacted]", text)
    return text


_FORMATTER = logging.Formatter()


class RedactingFilter(logging.Filter):
    """Rewrites every record so tokens never reach a log sink, whatever logger produced them."""

    def filter(self, record: logging.LogRecord) -> bool:
        try:
            message = record.getMessage()
        except Exception:
            message = str(record.msg)
        record.msg = redact(message)
        record.args = None
        if record.exc_info and not record.exc_text:
            record.exc_text = _FORMATTER.formatException(record.exc_info)
        record.exc_info = None
        if record.exc_text:
            record.exc_text = redact(record.exc_text)
        return True


def configure(level: str = "WARNING") -> None:
    """Route all logging to stderr with redaction. Safe to call more than once."""
    root = logging.getLogger()
    for handler in list(root.handlers):
        if getattr(handler, "_bugclone_mcp", False):
            root.removeHandler(handler)
    handler = logging.StreamHandler(sys.stderr)
    handler._bugclone_mcp = True  # type: ignore[attr-defined]
    handler.addFilter(RedactingFilter())
    handler.setFormatter(logging.Formatter("%(asctime)s %(levelname)s %(name)s: %(message)s"))
    root.addHandler(handler)
    root.setLevel(level.upper())
    for name in ("httpx", "httpcore"):
        logging.getLogger(name).setLevel(max(logging.WARNING, root.level))
