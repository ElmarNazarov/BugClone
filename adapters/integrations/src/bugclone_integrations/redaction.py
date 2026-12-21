# SPDX-License-Identifier: Apache-2.0
"""Redaction gate for everything that leaves BugClone or enters it from an external tracker.

``bugclone_privacy`` (the project-wide privacy package) is not a dependency of this library, so
the gate is an injectable :class:`Redactor`. The built-in :class:`DefaultRedactor` is conservative:
it removes provider tokens, credentials in URLs, authorization/cookie headers, key=value secrets,
query-string values, e-mail addresses, phone and card numbers, IPv4 addresses and high-entropy
strings, and it *blocks* content containing canaries, private keys or caller-supplied sensitive
values. Redaction is idempotent: ``redact(redact(x).text).text == redact(x).text``.

:class:`ScanFunctionRedactor` adapts any ``scan_text``-compatible callable (such as
``bugclone_privacy.scan_text``) and :class:`ChainedRedactor` combines several gates.
"""

from __future__ import annotations

import math
import re
from collections import Counter
from collections.abc import Callable, Iterable, Mapping
from dataclasses import dataclass
from typing import Any, Protocol, runtime_checkable
from urllib.parse import urlsplit, urlunsplit

from pydantic import Field

from bugclone_domain.models.common import StrictModel

PLACEHOLDER_PREFIX = "[REDACTED"

#: Finding kinds that indicate a real credential or a deliberate leak marker.
HARD_SECRET_KINDS: frozenset[str] = frozenset(
    {
        "private_key",
        "canary",
        "sensitive_value",
        "slack_webhook",
        "credentials_in_url",
        "jwt",
        "github_token",
        "gitlab_token",
        "slack_token",
        "aws_access_key",
        "linear_key",
        "sentry_token",
        "api_key",
        "authorization_header",
        "bearer_token",
    }
)

DEFAULT_BLOCK_KINDS: frozenset[str] = frozenset({"private_key", "canary", "sensitive_value"})

SENSITIVE_KEY_RE = re.compile(
    r"^(?:authorization|proxy-authorization|cookie|set-cookie|x-api-key|api[-_]?key|apikey|password|passwd|pwd|"
    r"secret|client[-_]?secret|token|access[-_]?token|refresh[-_]?token|id[-_]?token|auth[-_]?token|"
    r"private[-_]?key|session|session[-_]?id|sessionid|csrf|x-csrf-token|x-xsrf-token|signature|"
    r"x-hub-signature(?:-256)?|x-slack-signature|linear-signature|sentry-hook-signature|x-gitlab-token|dsn)$",
    re.IGNORECASE,
)


def placeholder(kind: str) -> str:
    return f"[REDACTED:{kind}]"


class RedactionFinding(StrictModel):
    kind: str
    count: int = Field(ge=1)


class RedactionResult(StrictModel):
    text: str
    findings: list[RedactionFinding] = Field(default_factory=list)
    blocked: bool = False
    block_reasons: list[str] = Field(default_factory=list)

    @property
    def kinds(self) -> set[str]:
        return {f.kind for f in self.findings}

    @property
    def changed(self) -> bool:
        return bool(self.findings)


@runtime_checkable
class Redactor(Protocol):
    def redact(self, text: str) -> RedactionResult: ...


def merge_findings(*groups: Iterable[RedactionFinding]) -> list[RedactionFinding]:
    counter: Counter[str] = Counter()
    for group in groups:
        for finding in group:
            counter[finding.kind] += finding.count
    return [RedactionFinding(kind=k, count=c) for k, c in sorted(counter.items())]


# ----------------------------------------------------------------------------- built-in rules
@dataclass(frozen=True)
class _Rule:
    kind: str
    pattern: re.Pattern[str]
    validator: Callable[[re.Match[str]], bool] | None = None
    replacement: Callable[[re.Match[str]], str] | None = None
    kind_of: Callable[[re.Match[str]], str] | None = None


def _luhn_ok(match: re.Match[str]) -> bool:
    digits = [int(c) for c in match.group(0) if c.isdigit()]
    if not 13 <= len(digits) <= 19 or len(set(digits)) == 1:
        return False
    total = 0
    for index, digit in enumerate(reversed(digits)):
        if index % 2 == 1:
            digit *= 2
            if digit > 9:
                digit -= 9
        total += digit
    return total % 10 == 0


def _phone_ok(match: re.Match[str]) -> bool:
    digits = sum(c.isdigit() for c in match.group(0))
    return 9 <= digits <= 15


def _ip_ok(match: re.Match[str]) -> bool:
    value = match.group(0)
    if value in {"127.0.0.1", "0.0.0.0"}:  # noqa: S104 - comparison only
        return False
    start = match.start()
    prefix = match.string[max(0, start - 1) : start]
    return prefix.lower() != "v"


def _entropy(value: str) -> float:
    counts = Counter(value)
    total = len(value)
    return -sum((n / total) * math.log2(n / total) for n in counts.values())


def _high_entropy_ok(match: re.Match[str]) -> bool:
    value = match.group(0).rstrip("=")
    if len(value) < 32:
        return False
    if re.fullmatch(r"[0-9a-fA-F\-]+", value):  # git SHAs, digests, UUIDs
        return False
    has_lower = any(c.islower() for c in value)
    has_upper = any(c.isupper() for c in value)
    has_digit = any(c.isdigit() for c in value)
    if not (has_lower and has_upper and has_digit):
        return False
    return _entropy(value) >= 4.2


def _not_placeholder(group: int) -> Callable[[re.Match[str]], bool]:
    def check(match: re.Match[str]) -> bool:
        value = (match.group(group) or "").lstrip("\\")  # tolerate Markdown-escaped placeholders
        return bool(value) and not value.startswith(PLACEHOLDER_PREFIX)

    return check


def _sanitize_url_match(match: re.Match[str]) -> str:
    return sanitize_url(match.group(0), redact_query_values=True)


def _url_needs_sanitizing(match: re.Match[str]) -> bool:
    return _sanitize_url_match(match) != match.group(0)


def _url_kind(match: re.Match[str]) -> str:
    authority = match.group(0).split("://", 1)[-1].split("/", 1)[0]
    return "credentials_in_url" if "@" in authority else "url_query"


_BASE_RULES: tuple[_Rule, ...] = (
    _Rule(
        "slack_webhook",
        re.compile(r"https://hooks\.slack(?:-gov)?\.com/(?:services|workflows|triggers)/[A-Za-z0-9_\-/]+"),
    ),
    # http(s) URLs first, as a whole: user-info and query values are redacted in one pass, before
    # a placeholder inside the authority would stop the URL pattern from seeing the query string.
    _Rule(
        "url_query",
        re.compile(r"\bhttps?://[^\s<>\"'()\[\]{}|\\^`]+"),
        validator=_url_needs_sanitizing,
        replacement=_sanitize_url_match,
        kind_of=_url_kind,
    ),
    _Rule(
        "credentials_in_url",
        re.compile(r"\b([a-zA-Z][a-zA-Z0-9+.\-]{1,20}://)([^\s/?#@:\[\]<>\"']+)(?::([^\s/?#@\[\]<>\"']*))?@"),
        replacement=lambda m: f"{m.group(1)}{placeholder('credentials_in_url')}@",
    ),
    _Rule("jwt", re.compile(r"\beyJ[A-Za-z0-9_\-]{8,}\.[A-Za-z0-9_\-]{8,}\.[A-Za-z0-9_\-]{8,}")),
    _Rule("github_token", re.compile(r"\b(?:gh[pousr]_[A-Za-z0-9]{36,255}|github_pat_[A-Za-z0-9_]{22,255})\b")),
    _Rule("gitlab_token", re.compile(r"\bgl(?:pat|dt|rt|ptt|ft|soat|cbt|imt|oas)-[A-Za-z0-9_\-]{20,}")),
    _Rule("slack_token", re.compile(r"\bxox[abposre]-[A-Za-z0-9\-]{10,}|\bxapp-\d-[A-Za-z0-9\-]{10,}")),
    _Rule("aws_access_key", re.compile(r"\b(?:AKIA|ASIA|AGPA|AIDA|AROA|ANPA)[0-9A-Z]{16}\b")),
    _Rule("linear_key", re.compile(r"\blin_(?:api|oauth)_[A-Za-z0-9]{32,}\b")),
    _Rule("sentry_token", re.compile(r"\bsntry[usa]_[A-Za-z0-9+/=_\-]{20,}")),
    _Rule(
        "api_key",
        re.compile(
            r"\bsk-(?:ant-|proj-|live-)?[A-Za-z0-9_\-]{20,}"
            r"|\b(?:sk|rk|pk)_(?:live|test)_[A-Za-z0-9]{16,}\b"
            r"|\bAIza[0-9A-Za-z_\-]{35}\b"
            r"|\bnpm_[A-Za-z0-9]{36}\b"
            r"|\bpypi-[A-Za-z0-9_\-]{50,}"
        ),
    ),
    _Rule(
        "authorization_header",
        re.compile(
            r"(?i)\b((?:proxy-)?authorization)(\s*[:=]\s*)(\"?)((?:bearer|basic|token|digest|bot)\s+)?([^\s\"',;]+)"
        ),
        validator=_not_placeholder(5),
        replacement=lambda m: (
            f"{m.group(1)}{m.group(2)}{m.group(3)}{m.group(4) or ''}{placeholder('authorization_header')}"
        ),
    ),
    _Rule(
        "bearer_token",
        re.compile(r"(?i)\b(bearer\s+)([A-Za-z0-9\-._~+/]{8,}=*)"),
        replacement=lambda m: f"{m.group(1)}{placeholder('bearer_token')}",
    ),
    _Rule(
        "cookie",
        re.compile(r"(?i)\b((?:set-)?cookie\s*:\s*)([^\r\n]+)"),
        validator=_not_placeholder(2),
        replacement=lambda m: f"{m.group(1)}{placeholder('cookie')}",
    ),
    _Rule(
        "secret_value",
        re.compile(
            r"(?i)(\b(?:password|passwd|pwd|secret|client[_-]?secret|api[_-]?key|apikey|access[_-]?key|"
            r"access[_-]?token|auth[_-]?token|refresh[_-]?token|private[_-]?key|session[_-]?id|sessionid|token)"
            r"\b[\"']?\s*[:=]\s*[\"']?)([^\s\"'&,;<>{}\[\]]{3,})"
        ),
        replacement=lambda m: f"{m.group(1)}{placeholder('secret_value')}",
    ),
    _Rule("card_number", re.compile(r"(?<![\w\-])(?:\d[ \-]?){12,18}\d(?![\w\-])"), validator=_luhn_ok),
)

_EMAIL_RULE = _Rule("email", re.compile(r"(?<![\w.+\-])[A-Za-z0-9._%+\-]+@[A-Za-z0-9.\-]+\.[A-Za-z]{2,}\b"))
_PHONE_RULE = _Rule(
    "phone",
    re.compile(
        r"(?<![\w+])\+\d{1,3}[\s.\-]?(?:\(?\d{1,4}\)?[\s.\-]?){2,5}\d{2,4}(?![\w])"
        r"|(?<![\w(])\(?\d{3}\)?[\s.\-]\d{3}[\s.\-]\d{4}(?![\w])"
    ),
    validator=_phone_ok,
)
_IP_RULE = _Rule(
    "ip_address",
    re.compile(r"(?<![\w.])(?:(?:25[0-5]|2[0-4]\d|1\d\d|[1-9]?\d)\.){3}(?:25[0-5]|2[0-4]\d|1\d\d|[1-9]?\d)(?![\w.])"),
    validator=_ip_ok,
)
_ENTROPY_RULE = _Rule(
    "high_entropy",
    re.compile(r"(?<![A-Za-z0-9+/=_\-])[A-Za-z0-9+/_\-]{32,}={0,2}(?![A-Za-z0-9+/=_\-])"),
    validator=_high_entropy_ok,
)
_PRIVATE_KEY_RULE = _Rule(
    "private_key",
    re.compile(
        r"-----BEGIN (?:[A-Z0-9]+ )*PRIVATE KEY(?: BLOCK)?-----[\s\S]*?"
        r"(?:-----END (?:[A-Z0-9]+ )*PRIVATE KEY(?: BLOCK)?-----|\Z)"
    ),
)
_CANARY_RULE_RE = re.compile(r"\bbcx_canary_[A-Za-z0-9]{6,}\b")


def sanitize_url(url: str, *, redact_query_values: bool = True, drop_query: bool = False) -> str:
    """Remove user-info, and redact (or drop) query values and key=value fragments of a URL."""
    try:
        parts = urlsplit(url)
    except ValueError:
        return placeholder("url")
    netloc = parts.netloc
    if "@" in netloc:
        netloc = f"{placeholder('credentials_in_url')}@{netloc.rsplit('@', 1)[1]}"
    query = parts.query
    if drop_query:
        query = ""
    elif redact_query_values and query:
        pairs = []
        for item in query.split("&"):
            key, sep, value = item.partition("=")
            if sep and value and not value.startswith(PLACEHOLDER_PREFIX):
                pairs.append(f"{key}=[REDACTED]")
            else:
                pairs.append(item)
        query = "&".join(pairs)
    fragment = parts.fragment
    if drop_query or ("=" in fragment and not fragment.startswith(PLACEHOLDER_PREFIX)):
        fragment = "" if drop_query else "[REDACTED]"
    return urlunsplit((parts.scheme, netloc, parts.path, query, fragment))


class DefaultRedactor:
    """Conservative built-in redaction gate (see module docstring)."""

    def __init__(
        self,
        *,
        canaries: Iterable[str] = (),
        sensitive_values: Iterable[str] = (),
        redact_emails: bool = True,
        redact_phone_numbers: bool = True,
        redact_ip_addresses: bool = True,
        redact_high_entropy: bool = True,
        block_kinds: frozenset[str] = DEFAULT_BLOCK_KINDS,
        max_text_chars: int = 2_000_000,
    ) -> None:
        self._exact: list[tuple[str, re.Pattern[str]]] = []
        canary_values = sorted({c for c in canaries if c and len(c) >= 4}, key=len, reverse=True)
        if canary_values:
            self._exact.append(("canary", re.compile("|".join(re.escape(c) for c in canary_values))))
        sensitive = sorted({v for v in sensitive_values if v and len(v) >= 4}, key=len, reverse=True)
        if sensitive:
            self._exact.append(("sensitive_value", re.compile("|".join(re.escape(v) for v in sensitive))))
        rules: list[_Rule] = [_PRIVATE_KEY_RULE, _Rule("canary", _CANARY_RULE_RE), *_BASE_RULES]
        if redact_emails:
            rules.append(_EMAIL_RULE)
        if redact_phone_numbers:
            rules.append(_PHONE_RULE)
        if redact_ip_addresses:
            rules.append(_IP_RULE)
        if redact_high_entropy:
            rules.append(_ENTROPY_RULE)
        self._rules = tuple(rules)
        self._block_kinds = block_kinds
        self._max_text_chars = max_text_chars

    def redact(self, text: str) -> RedactionResult:
        if len(text) > self._max_text_chars:
            return RedactionResult(
                text="",
                findings=[RedactionFinding(kind="oversized", count=1)],
                blocked=True,
                block_reasons=["content exceeds the redaction size limit and was not scanned"],
            )
        counter: Counter[str] = Counter()
        for kind, pattern in self._exact:

            def exact_sub(match: re.Match[str], kind: str = kind) -> str:
                counter[kind] += 1
                return placeholder(kind)

            text = pattern.sub(exact_sub, text)
        for rule in self._rules:
            text = self._apply(rule, text, counter)
        findings = [RedactionFinding(kind=k, count=c) for k, c in sorted(counter.items())]
        reasons = sorted(f"content contains {k}" for k in counter if k in self._block_kinds)
        return RedactionResult(text=text, findings=findings, blocked=bool(reasons), block_reasons=reasons)

    @staticmethod
    def _apply(rule: _Rule, text: str, counter: Counter[str]) -> str:
        def sub(match: re.Match[str]) -> str:
            if rule.validator is not None and not rule.validator(match):
                return match.group(0)
            counter[rule.kind_of(match) if rule.kind_of is not None else rule.kind] += 1
            if rule.replacement is not None:
                return rule.replacement(match)
            return placeholder(rule.kind)

        return rule.pattern.sub(sub, text)


class ScanFunctionRedactor:
    """Adapter for ``scan_text(text, **kwargs) -> ScanResult`` callables (``bugclone_privacy``).

    The scan result must expose ``redacted`` (str), ``blocked`` (bool) and ``findings`` (objects
    with a ``kind``). A result whose ``redacted`` is not a string is treated as blocked.
    """

    def __init__(self, scan_text: Callable[..., Any], **scan_kwargs: Any) -> None:
        self._scan = scan_text
        self._kwargs = scan_kwargs

    def redact(self, text: str) -> RedactionResult:
        result = self._scan(text, **self._kwargs)
        redacted = getattr(result, "redacted", None)
        counter: Counter[str] = Counter()
        for finding in getattr(result, "findings", None) or []:
            kind = getattr(finding, "kind", "unknown")
            counter[str(getattr(kind, "value", kind))] += 1
        findings = [RedactionFinding(kind=k, count=c) for k, c in sorted(counter.items())]
        if not isinstance(redacted, str):
            return RedactionResult(
                text="", findings=findings, blocked=True, block_reasons=["privacy scanner returned no text"]
            )
        blocked = bool(getattr(result, "blocked", False))
        reasons = ["privacy scanner blocked the content"] if blocked else []
        return RedactionResult(text=redacted, findings=findings, blocked=blocked, block_reasons=reasons)


class ChainedRedactor:
    """Apply several redactors in order; blocked if any of them blocks."""

    def __init__(self, *redactors: Redactor) -> None:
        if not redactors:
            raise ValueError("ChainedRedactor needs at least one redactor")
        self._redactors = redactors

    def redact(self, text: str) -> RedactionResult:
        findings: list[RedactionFinding] = []
        reasons: list[str] = []
        blocked = False
        for redactor in self._redactors:
            result = redactor.redact(text)
            text = result.text
            findings = merge_findings(findings, result.findings)
            reasons.extend(result.block_reasons)
            blocked = blocked or result.blocked
        return RedactionResult(text=text, findings=findings, blocked=blocked, block_reasons=sorted(set(reasons)))


def redact_structure(
    value: Any, redactor: Redactor, *, max_depth: int = 32
) -> tuple[Any, list[RedactionFinding], list[str]]:
    """Redact every string in a JSON-like structure; values under sensitive keys are replaced.

    Returns ``(redacted_value, findings, block_reasons)``.
    """
    counter: Counter[str] = Counter()
    reasons: list[str] = []

    def walk(node: Any, depth: int) -> Any:
        if depth > max_depth:
            counter["depth_limit"] += 1
            return placeholder("depth_limit")
        if isinstance(node, str):
            result = redactor.redact(node)
            for finding in result.findings:
                counter[finding.kind] += finding.count
            reasons.extend(result.block_reasons)
            return result.text
        if isinstance(node, Mapping):
            out: dict[str, Any] = {}
            for key, item in node.items():
                skey = str(key)
                if SENSITIVE_KEY_RE.match(skey) and item not in (None, "", [], {}):
                    counter["sensitive_field"] += 1
                    out[skey] = placeholder("sensitive_field")
                else:
                    out[skey] = walk(item, depth + 1)
            return out
        if isinstance(node, list | tuple):
            return [walk(item, depth + 1) for item in node]
        return node

    redacted = walk(value, 0)
    findings = [RedactionFinding(kind=k, count=c) for k, c in sorted(counter.items())]
    return redacted, findings, sorted(set(reasons))


__all__ = [
    "DEFAULT_BLOCK_KINDS",
    "HARD_SECRET_KINDS",
    "ChainedRedactor",
    "DefaultRedactor",
    "RedactionFinding",
    "RedactionResult",
    "Redactor",
    "ScanFunctionRedactor",
    "merge_findings",
    "placeholder",
    "redact_structure",
    "sanitize_url",
]
