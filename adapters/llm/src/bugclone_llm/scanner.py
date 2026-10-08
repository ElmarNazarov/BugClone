"""Pre-egress content scanner (FR-05, T-10, TH-05).

The structured caller scans every outgoing request before it reaches a provider. The scanner is
injectable so that the orchestrator can plug in ``bugclone_privacy.scan_text`` (see
:func:`scanner_from_privacy`); the built-in :class:`DefaultEgressScanner` is a conservative,
dependency-free fallback. Findings carry the rule and kind only, never the matched value.
"""

from __future__ import annotations

import re
from collections.abc import Callable, Iterable, Sequence
from dataclasses import dataclass
from typing import Any

# Kinds that must never leave the trusted boundary, not even to a local model.
SECRET_KINDS: frozenset[str] = frozenset(
    {
        "api_key",
        "password",
        "token",
        "private_key",
        "connection_string",
        "cookie",
        "authorization_header",
        "canary",
        "sensitive_overlap",
        "high_entropy",
        "card_number",
    }
)


@dataclass(frozen=True, slots=True)
class EgressFinding:
    """One detector hit. ``location`` is set by the caller (e.g. ``messages[1]``)."""

    kind: str
    rule: str
    location: str | None = None

    @property
    def secret(self) -> bool:
        return self.kind in SECRET_KINDS


EgressScanner = Callable[[str], Sequence[EgressFinding]]

_REDACTED = r"(?!\[redacted|<redacted|redacted|\*{3}|x{3,}|\[masked|<masked)"

_RULES: tuple[tuple[str, str, re.Pattern[str]], ...] = (
    ("canary", "bugclone-canary", re.compile(r"bcx_canary_[A-Za-z0-9]{6,}")),
    (
        "private_key",
        "pem-private-key",
        re.compile(r"-----BEGIN (?:RSA |EC |DSA |OPENSSH |PGP |ENCRYPTED )?PRIVATE KEY-----"),
    ),
    ("api_key", "aws-access-key-id", re.compile(r"\b(?:AKIA|ASIA)[0-9A-Z]{16}\b")),
    ("api_key", "github-token", re.compile(r"\b(?:gh[pousr]_[A-Za-z0-9]{30,}|github_pat_[A-Za-z0-9_]{22,})")),
    ("api_key", "slack-token", re.compile(r"\bxox[abprs]-[A-Za-z0-9-]{10,}")),
    ("api_key", "llm-provider-key", re.compile(r"\bsk-(?:ant-|proj-)?[A-Za-z0-9_\-]{20,}")),
    ("api_key", "google-api-key", re.compile(r"\bAIza[0-9A-Za-z_\-]{35}\b")),
    ("api_key", "stripe-key", re.compile(r"\b(?:sk|rk|pk)_(?:live|test)_[0-9A-Za-z]{16,}")),
    ("token", "jwt", re.compile(r"\beyJ[A-Za-z0-9_-]{8,}\.[A-Za-z0-9_-]{8,}\.[A-Za-z0-9_-]{8,}")),
    ("token", "bearer-token", re.compile(r"(?i)\bbearer\s+" + _REDACTED + r"[A-Za-z0-9._~+/=-]{16,}")),
    (
        "authorization_header",
        "authorization-header",
        re.compile(r"(?i)\b(?:proxy-)?authorization\s*[:=]\s*[\"']?" + _REDACTED + r"(?:basic|digest|token)\s+\S{8,}"),
    ),
    ("cookie", "cookie-header", re.compile(r"(?i)\b(?:set-)?cookie\s*[:=]\s*" + _REDACTED + r"[^\s;=]+=[^\s;]{8,}")),
    (
        "connection_string",
        "url-credentials",
        re.compile(r"(?i)\b[a-z][a-z0-9+.\-]{1,20}://[^\s:/@\"']+:" + _REDACTED + r"[^\s@/\"']+@"),
    ),
    (
        "password",
        "secret-assignment",
        re.compile(
            r"(?i)\b(?:password|passwd|pwd|secret|api[_-]?key|access[_-]?token|refresh[_-]?token|client[_-]?secret)"
            r"\b[\"']?\s*[:=]\s*[\"']?" + _REDACTED + r"[^\s\"',;}{]{4,}"
        ),
    ),
    ("email", "email-address", re.compile(r"\b[A-Za-z0-9._%+\-]+@[A-Za-z0-9.\-]+\.[A-Za-z]{2,}\b")),
)
_CARD_RE = re.compile(r"\b(?:\d[ -]?){12,18}\d\b")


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


class DefaultEgressScanner:
    """Conservative regex scanner plus exact-match canaries and sensitive values."""

    def __init__(self, *, canaries: Iterable[str] = (), sensitive_values: Iterable[str] = ()) -> None:
        self._canaries = tuple(c for c in canaries if c)
        # Very short values would match everywhere; exact-match scanning needs >= 4 characters.
        self._sensitive = tuple(v for v in sensitive_values if v and len(v) >= 4)

    def __call__(self, text: str) -> list[EgressFinding]:
        findings: list[EgressFinding] = []
        seen: set[tuple[str, str]] = set()

        def add(kind: str, rule: str) -> None:
            if (kind, rule) not in seen:
                seen.add((kind, rule))
                findings.append(EgressFinding(kind=kind, rule=rule))

        for canary in self._canaries:
            if canary in text:
                add("canary", "declared-canary")
        for value in self._sensitive:
            if value in text:
                add("sensitive_overlap", "declared-sensitive-value")
        for kind, rule, pattern in _RULES:
            if pattern.search(text):
                add(kind, rule)
        for match in _CARD_RE.finditer(text):
            digits = re.sub(r"[ -]", "", match.group(0))
            if 13 <= len(digits) <= 19 and _luhn_ok(digits):
                add("card_number", "luhn-card-number")
                break
        return findings


def default_scanner(text: str) -> list[EgressFinding]:
    """Module-level default scanner without declared canaries."""
    return DefaultEgressScanner()(text)


def scanner_from_privacy(
    scan_text: Callable[..., Any],
    *,
    canaries: Iterable[str] = (),
    sensitive_values: Iterable[str] = (),
) -> EgressScanner:
    """Adapt ``bugclone_privacy.scan_text`` (returns ``ScanResult(findings=[PrivacyFinding...])``)."""
    canary_list = tuple(canaries)
    sensitive_list = tuple(sensitive_values)

    def _scan(text: str) -> list[EgressFinding]:
        result = scan_text(text, canaries=canary_list, sensitive_values=sensitive_list)
        out: list[EgressFinding] = []
        for finding in getattr(result, "findings", []) or []:
            kind = getattr(finding, "kind", "unknown")
            kind_value = str(getattr(kind, "value", kind))
            out.append(EgressFinding(kind=kind_value, rule=str(getattr(finding, "rule", "privacy"))))
        if getattr(result, "blocked", False) and not out:
            out.append(EgressFinding(kind="sensitive_overlap", rule="privacy-blocked"))
        return out

    return _scan
