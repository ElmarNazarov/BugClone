# SPDX-License-Identifier: Apache-2.0
"""Local sanitizer for recorded dependency traffic (TH-05, TH-08, FP-10 record mode).

This is a conservative, dependency-free subset of the platform privacy detectors: recorded stub
rules must never carry credentials, cookies, tokens, keys, e-mail addresses, card numbers or canaries.
Anything that looks sensitive is replaced by a typed placeholder; binary bodies are dropped and only
their digest is kept. When ``bugclone_privacy`` is available the orchestrator should additionally run
its ``scan_json`` over the exported rules (see README "Contract gaps").
"""

from __future__ import annotations

import hashlib
import re
from collections.abc import Iterable, Mapping
from dataclasses import dataclass, field
from typing import Any

REDACTED = "[REDACTED]"

SENSITIVE_KEY_RE = re.compile(
    r"(pass(word|wd|phrase)?|secret|token|api[_\-]?key|apikey|auth|credential|session|cookie|signature|"
    r"private[_\-]?key|ssn|card[_\-]?(number|no)|cvv|cvc|iban|account[_\-]?number|otp|pin)",
    re.IGNORECASE,
)

# Header allowlist for recorded responses / requests. Everything else is dropped.
SAFE_HEADERS = frozenset(
    {
        "content-type",
        "cache-control",
        "content-language",
        "etag",
        "expires",
        "last-modified",
        "location",
        "retry-after",
        "vary",
        "x-request-id",
        "x-correlation-id",
    }
)

_VALUE_PATTERNS: list[tuple[str, re.Pattern[str]]] = [
    ("private_key", re.compile(r"-----BEGIN [A-Z ]*PRIVATE KEY-----[\s\S]*?-----END [A-Z ]*PRIVATE KEY-----")),
    ("jwt", re.compile(r"\beyJ[A-Za-z0-9_\-]{5,}\.eyJ[A-Za-z0-9_\-]{5,}\.[A-Za-z0-9_\-]{5,}")),
    ("bearer", re.compile(r"\b[Bb]earer\s+[A-Za-z0-9._~+/=\-]{8,}")),
    ("canary", re.compile(r"\bbcx_canary_[A-Za-z0-9]+")),
    ("aws_key", re.compile(r"\b(AKIA|ASIA)[0-9A-Z]{16}\b")),
    ("github_token", re.compile(r"\bgh[pousr]_[A-Za-z0-9]{30,}\b")),
    ("api_key", re.compile(r"\b(sk|pk|rk)_(live|test)_[A-Za-z0-9]{10,}\b")),
    ("api_key", re.compile(r"\bsk-[A-Za-z0-9_\-]{20,}\b")),
    ("connection_string", re.compile(r"\b[a-z][a-z0-9+.\-]*://[^\s:/@]+:[^\s@/]+@[^\s]+", re.IGNORECASE)),
    ("email", re.compile(r"\b[A-Za-z0-9._%+\-]+@[A-Za-z0-9.\-]+\.[A-Za-z]{2,}\b")),
    ("card_number", re.compile(r"\b(?:\d[ \-]?){13,19}\b")),
]


@dataclass
class SanitizeReport:
    """Counts only — never the redacted values."""

    redactions: dict[str, int] = field(default_factory=dict)
    dropped_headers: int = 0
    dropped_binary_bodies: int = 0

    def add(self, kind: str, n: int = 1) -> None:
        self.redactions[kind] = self.redactions.get(kind, 0) + n

    @property
    def total(self) -> int:
        return sum(self.redactions.values()) + self.dropped_headers + self.dropped_binary_bodies

    def merge(self, other: SanitizeReport) -> None:
        for k, v in other.redactions.items():
            self.add(k, v)
        self.dropped_headers += other.dropped_headers
        self.dropped_binary_bodies += other.dropped_binary_bodies


def _luhn_ok(digits: str) -> bool:
    total = 0
    for i, ch in enumerate(reversed(digits)):
        d = int(ch)
        if i % 2 == 1:
            d *= 2
            if d > 9:
                d -= 9
        total += d
    return total % 10 == 0


def sanitize_text(text: str, report: SanitizeReport | None = None) -> str:
    rep = report if report is not None else SanitizeReport()
    out = text
    for kind, pattern in _VALUE_PATTERNS:

        def _sub(m: re.Match[str], kind: str = kind) -> str:
            if kind == "card_number":
                digits = re.sub(r"\D", "", m.group(0))
                if not (13 <= len(digits) <= 19 and _luhn_ok(digits)):
                    return m.group(0)
            rep.add(kind)
            return f"[REDACTED:{kind}]"

        out = pattern.sub(_sub, out)
    return out


def is_sensitive_key(key: str) -> bool:
    return bool(SENSITIVE_KEY_RE.search(key))


def sanitize_json(value: Any, report: SanitizeReport | None = None) -> Any:
    rep = report if report is not None else SanitizeReport()
    if isinstance(value, dict):
        out: dict[str, Any] = {}
        for k, v in value.items():
            key = str(k)
            if is_sensitive_key(key) and v is not None and not isinstance(v, dict | list | bool):
                rep.add("sensitive_key")
                out[key] = REDACTED
            else:
                out[key] = sanitize_json(v, rep)
        return out
    if isinstance(value, list):
        return [sanitize_json(v, rep) for v in value]
    if isinstance(value, str):
        return sanitize_text(value, rep)
    return value


def sanitize_headers(
    headers: Iterable[tuple[str, str]] | Mapping[str, str], report: SanitizeReport | None = None
) -> dict[str, str]:
    rep = report if report is not None else SanitizeReport()
    items = headers.items() if isinstance(headers, Mapping) else headers
    out: dict[str, str] = {}
    for name, value in items:
        lname = name.lower()
        if lname not in SAFE_HEADERS:
            rep.dropped_headers += 1
            continue
        out[lname] = sanitize_text(value, rep)
    return out


def sanitize_query(pairs: Iterable[tuple[str, str]], report: SanitizeReport | None = None) -> dict[str, str]:
    rep = report if report is not None else SanitizeReport()
    out: dict[str, str] = {}
    for key, value in pairs:
        if is_sensitive_key(key):
            rep.add("sensitive_query_param")
            out[key] = REDACTED
        else:
            out[key] = sanitize_text(value, rep)
    return out


def contains_redaction(value: Any) -> bool:
    if isinstance(value, str):
        return value == REDACTED or "[REDACTED:" in value
    if isinstance(value, dict):
        return any(contains_redaction(v) for v in value.values())
    if isinstance(value, list):
        return any(contains_redaction(v) for v in value)
    return False


def strip_redacted(value: Any) -> Any:
    """Remove redacted members so a recorded body can be used as a subset matcher on replay.

    Objects are recursed; a scalar or list member that contains any redaction is dropped entirely
    (positional list matching would otherwise compare against a placeholder).
    """
    if isinstance(value, dict):
        out: dict[str, Any] = {}
        for k, v in value.items():
            if isinstance(v, dict):
                out[k] = strip_redacted(v)
            elif not contains_redaction(v):
                out[k] = v
        return out
    return value


def digest(data: bytes) -> str:
    return "sha256:" + hashlib.sha256(data).hexdigest()
