# SPDX-License-Identifier: Apache-2.0
"""Pattern detectors for secrets and personal data.

Every detector yields :class:`Match` spans over the scanned text. A span covers exactly the part that
must be redacted (for ``password=hunter2`` only ``hunter2``). Detectors are best effort (Master §9.3:
"regex/NER — best effort"); checksums (Luhn, IBAN mod-97), issuer prefixes and address scopes keep
false positives down.
"""

from __future__ import annotations

import base64
import binascii
import re
from collections.abc import Callable, Iterable, Iterator
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass, field
from urllib.parse import unquote, unquote_plus

from bugclone_domain.enums import FindingKind
from bugclone_privacy.canary import CANARY_PATTERN
from bugclone_privacy.keys import (
    classify_key,
    classify_url_param,
    digest_exempt,
    is_weak_secret_key,
    looks_random_secret,
)
from bugclone_privacy.models import Confidence
from bugclone_privacy.validators import iban_valid, is_public_ip, plausible_card_number

#: Placeholder written in place of redacted spans: ``[REDACTED:<label>]``.
PLACEHOLDER_RE = re.compile(r"\[REDACTED:[a-z0-9_]+\]")

MAX_BASE64_CANDIDATES = 20_000
MAX_NESTED_DEPTH = 3


@dataclass(frozen=True, slots=True)
class Match:
    start: int
    end: int
    kind: FindingKind
    rule: str
    label: str
    confidence: Confidence
    priority: int


@dataclass(slots=True)
class ScanContext:
    canary_pattern: re.Pattern[str] | None = None
    sensitive_pattern: re.Pattern[str] | None = None
    depth: int = 0
    notes: list[str] = field(default_factory=list)

    def nested(self) -> ScanContext:
        return ScanContext(self.canary_pattern, self.sensitive_pattern, self.depth + 1, self.notes)


def literal_pattern(values: Iterable[str]) -> re.Pattern[str] | None:
    uniq = sorted({v for v in values if v}, key=len, reverse=True)
    if not uniq:
        return None
    return re.compile("|".join(re.escape(v) for v in uniq), re.IGNORECASE)


def _label(kind: FindingKind) -> str:
    return kind.value


def _match(
    start: int, end: int, kind: FindingKind, rule: str, confidence: Confidence, priority: int, label: str | None = None
) -> Match:
    return Match(start, end, kind, rule, label or _label(kind), confidence, priority)


_PLACEHOLDER_VALUES = frozenset(
    {"", "null", "none", "nil", "undefined", "true", "false", "redacted", "[redacted]", "<redacted>", "***", "?", "-"}
)


def is_placeholder_value(value: str) -> bool:
    v = value.strip()
    if v.lower() in _PLACEHOLDER_VALUES:
        return True
    if PLACEHOLDER_RE.fullmatch(v) or v.startswith("[REDACTED"):
        return True
    if len(v) >= 3 and set(v) <= {"*", "x", "X", "•", "#", "."}:
        return True
    if v[:1] in "{[(<$%:" or v.startswith("{{"):
        return True
    return False


# --------------------------------------------------------------------------- literal values
def detect_literals(text: str, ctx: ScanContext) -> Iterator[Match]:
    if ctx.canary_pattern is not None:
        for m in ctx.canary_pattern.finditer(text):
            yield _match(m.start(), m.end(), FindingKind.CANARY, "canary:explicit", "high", 100)
    for m in CANARY_PATTERN.finditer(text):
        yield _match(m.start(), m.end(), FindingKind.CANARY, "canary:pattern", "high", 100)
    if ctx.sensitive_pattern is not None:
        for m in ctx.sensitive_pattern.finditer(text):
            yield _match(
                m.start(), m.end(), FindingKind.SENSITIVE_OVERLAP, "sensitive_value", "high", 95, "sensitive_value"
            )


# --------------------------------------------------------------------------- vendor secrets
_PEM = re.compile(
    r"-----BEGIN (?:[A-Z0-9]+ )*PRIVATE KEY(?: BLOCK)?-----.*?"
    r"(?:-----END (?:[A-Z0-9]+ )*PRIVATE KEY(?: BLOCK)?-----|\Z)",
    re.DOTALL,
)

_VENDOR_RULES: list[tuple[str, re.Pattern[str], FindingKind]] = [
    (
        "aws_access_key_id",
        re.compile(r"(?:AKIA|ASIA|ABIA|ACCA|AGPA|AIDA|AIPA|AKPA|ANPA|ANVA|AROA|APKA)[A-Z0-9]{16}"),
        FindingKind.API_KEY,
    ),
    ("github_token", re.compile(r"(?:ghp|gho|ghu|ghs|ghr)_[A-Za-z0-9]{36,255}"), FindingKind.TOKEN),
    ("github_fine_grained_pat", re.compile(r"github_pat_[A-Za-z0-9_]{22,255}"), FindingKind.TOKEN),
    (
        "gitlab_token",
        re.compile(r"(?:glpat|gloas|gldt|glrt|glptt|glft|glimt|glagent|glcbt|glsoat)-[A-Za-z0-9_\-]{20,255}"),
        FindingKind.TOKEN,
    ),
    ("gitlab_runner_registration", re.compile(r"GR1348941[A-Za-z0-9_\-]{20,255}"), FindingKind.TOKEN),
    ("slack_token", re.compile(r"xox[abposre]-[A-Za-z0-9\-]{10,255}"), FindingKind.TOKEN),
    ("slack_app_token", re.compile(r"xapp-\d-[A-Za-z0-9\-]{10,255}"), FindingKind.TOKEN),
    (
        "slack_webhook",
        re.compile(r"https://hooks\.slack\.com/(?:services|workflows|triggers)/[A-Za-z0-9/_\-]{10,}"),
        FindingKind.TOKEN,
    ),
    ("google_api_key", re.compile(r"AIza[0-9A-Za-z_\-]{35}"), FindingKind.API_KEY),
    ("stripe_secret_key", re.compile(r"(?:sk|rk)_(?:live|test)_[0-9A-Za-z]{10,99}"), FindingKind.API_KEY),
    ("llm_api_key", re.compile(r"(?<![A-Za-z0-9])sk-(?:ant-|proj-)?[A-Za-z0-9_\-]{20,255}"), FindingKind.API_KEY),
    ("npm_token", re.compile(r"npm_[A-Za-z0-9]{36}"), FindingKind.TOKEN),
    ("pypi_token", re.compile(r"pypi-AgEIcHlwaS5vcmc[A-Za-z0-9_\-]{50,}"), FindingKind.TOKEN),
    (
        "jwt",
        re.compile(r"eyJ[A-Za-z0-9_\-]{2,}\.[A-Za-z0-9_\-]{2,}\.[A-Za-z0-9_\-]*"),
        FindingKind.TOKEN,
    ),
]

_AWS_SECRET = re.compile(
    r"(?i)aws[A-Za-z0-9_\-. ]{0,24}?(?:secret|sk)[A-Za-z0-9_\-. ]{0,24}?['\"]?\s*[:=]\s*['\"]?"
    r"([A-Za-z0-9/+]{40})(?![A-Za-z0-9/+])"
)


def detect_vendor_secrets(text: str, ctx: ScanContext) -> Iterator[Match]:
    for m in _PEM.finditer(text):
        yield _match(m.start(), m.end(), FindingKind.PRIVATE_KEY, "pem_private_key", "high", 90)
    for rule, pattern, kind in _VENDOR_RULES:
        for m in pattern.finditer(text):
            yield _match(m.start(), m.end(), kind, rule, "high", 80)
    for m in _AWS_SECRET.finditer(text):
        yield _match(m.start(1), m.end(1), FindingKind.API_KEY, "aws_secret_access_key", "high", 80)


# --------------------------------------------------------------------------- credentials in context
_DB_SCHEMES = frozenset(
    {
        "postgres",
        "postgresql",
        "mysql",
        "mariadb",
        "mongodb",
        "mongodb+srv",
        "redis",
        "rediss",
        "amqp",
        "amqps",
        "mssql",
        "sqlserver",
        "oracle",
        "cockroachdb",
        "clickhouse",
        "couchdb",
        "neo4j",
        "cassandra",
        "memcached",
        "kafka",
        "nats",
        "ldap",
        "ldaps",
    }
)
_URL_USERINFO = re.compile(
    r"(?i)(?<![A-Za-z0-9+.\-])([a-z][a-z0-9+.\-]{1,30})://([^\s:/?#@'\"<>\[\]]{0,256}):([^\s/?#@'\"<>]{1,512})@"
)
_ADO = re.compile(
    r"(?i)(?:server|data source|host|address|addr)\s*=\s*[^;\r\n]{1,256};(?:[^;\r\n]{0,256};){0,12}?\s*"
    r"(?:password|pwd)\s*=\s*([^;\r\n'\"]{1,256})"
)
_AUTH_LINE = re.compile(r"(?im)^[ \t]*(?:proxy-)?authorization[ \t]*:[ \t]*([^\r\n]+)")
_COOKIE_LINE = re.compile(r"(?im)^[ \t]*(?:set-)?cookie[ \t]*:[ \t]*([^\r\n]+)")
_AUTH_SCHEME = re.compile(
    r"(?i)\b(?:bearer|basic|digest|negotiate|ntlm|token)[ \t]+([A-Za-z0-9\-._~+/]{8,}=*)(?![A-Za-z0-9\-._~+/=:])"
)
_AUTH_SCHEME_WORDS = frozenset({"bearer", "basic", "digest", "negotiate", "ntlm", "token", "aws4-hmac-sha256"})
_CLI_FLAG = re.compile(
    r"(?i)(?<![\w\-])--?(password|passwd|pass|token|api-key|apikey|secret|client-secret|access-token|auth-token)"
    r"(?:[ =])(?!-)([^\s'\"]+)"
)
_XML = re.compile(
    r"(?i)<((?:[a-z0-9_\-]*:)?(?:password|passwd|secret|token|api[_\-]?key|access[_\-]?token|client[_\-]?secret|"
    r"private[_\-]?key|session[_\-]?id))(?:\s[^>]*)?>([^<]{1,4096})</\1>"
)
_KV = re.compile(
    r"(?<![A-Za-z0-9_.\-])(?P<key>[A-Za-z_][A-Za-z0-9_.\-]{0,63})[\"']?[ \t]*(?:=>|=|:)[ \t]*"
    r"(?:\"(?P<dq>[^\"\r\n]{0,4096})\"|'(?P<sq>[^'\r\n]{0,4096})'|(?P<bare>[^\s,;&\"'<>}\]\)]{1,4096}))"
)
_NEAR_KEYWORD = re.compile(
    r"(?i)\b(?:api[ _\-]?key|secret|token|password|passwd|credential|private[ _\-]?key|access[ _\-]?key)s?\b"
    r"[^\r\n]{0,40}?(?<![A-Za-z0-9+/_\-])([A-Za-z0-9+/_\-]{20,}={0,2})"
)


def _credential_like(value: str) -> bool:
    return len(value) >= 20 or any(c.isdigit() for c in value) or any(c in "+/=._-~" for c in value)


#: How deep ``key=value`` pairs nested inside quoted values are followed (``"text": "a sessionid=..."``).
MAX_NESTED_KV_DEPTH = 3


def _key_value_matches(text: str, pos: int, endpos: int, depth: int) -> Iterator[Match]:
    """``key=value`` / ``"key": "value"`` pairs in ``text[pos:endpos]``.

    A value whose key is not secret-like is searched again for pairs nested inside it, so a secret in
    free text stored under an innocent JSON key (``{"text": "reading sessionid=..."}``) or chained
    behind another key (``note: password=...``) is found the same way as the pair alone."""
    for m in _KV.finditer(text, pos, endpos):
        key = m.group("key")
        group = "dq" if m.group("dq") is not None else "sq" if m.group("sq") is not None else "bare"
        value = m.group(group)
        start, end = m.start(group), m.end(group)
        if value is None or is_placeholder_value(value):
            continue
        kind = classify_key(key)
        if kind is not None and not digest_exempt(key, value, kind):
            if kind is FindingKind.AUTH_HEADER and group == "bare" and value.lower() in _AUTH_SCHEME_WORDS:
                tail = re.match(r"[ \t]+[^\s,;\"'<>}\]\)]+", text[end:])
                if tail:
                    end += tail.end()
            yield _match(start, end, kind, f"field:{kind.value}", "high", 60)
            continue
        if kind is None and is_weak_secret_key(key) and looks_random_secret(value):
            if not digest_exempt(key, value, None):
                yield _match(start, end, FindingKind.HIGH_ENTROPY, "high_entropy_field", "medium", 40, "secret")
            continue
        if depth < MAX_NESTED_KV_DEPTH and _NESTED_KV_HINT.search(value):
            yield from _key_value_matches(text, start, end, depth + 1)


_NESTED_KV_HINT = re.compile(r"[A-Za-z0-9_][\"']?[ \t]*(?:=>|=|:)")


_DIGEST_KEY_BEFORE = re.compile(
    r"(?P<key>[A-Za-z_][A-Za-z0-9_.\-]{0,63})[\"']?[ \t]*(?:=>|=|:)[ \t]*[\"']?(?:sha256:)?$"
)


def _declared_digest(text: str, start: int, value: str) -> bool:
    """The value at ``start`` is a typed digest declared by the field name just before it."""
    before = _DIGEST_KEY_BEFORE.search(text[max(0, start - 80) : start])
    return before is not None and digest_exempt(before.group("key"), value, None)


def detect_credentials(text: str, ctx: ScanContext) -> Iterator[Match]:
    for m in _URL_USERINFO.finditer(text):
        scheme = m.group(1).lower()
        if scheme in _DB_SCHEMES or scheme.startswith("jdbc"):
            yield _match(m.start(2), m.end(3), FindingKind.CONNECTION_STRING, "connection_string", "high", 85)
        else:
            yield _match(m.start(3), m.end(3), FindingKind.PASSWORD, "url_password", "high", 85)
    for m in _ADO.finditer(text):
        yield _match(m.start(1), m.end(1), FindingKind.CONNECTION_STRING, "connection_string_ado", "high", 84)
    for m in _AUTH_LINE.finditer(text):
        yield _match(m.start(1), m.end(1), FindingKind.AUTH_HEADER, "authorization_header", "high", 75)
    for m in _COOKIE_LINE.finditer(text):
        yield _match(m.start(1), m.end(1), FindingKind.COOKIE, "cookie_header", "high", 75)
    for m in _AUTH_SCHEME.finditer(text):
        if _credential_like(m.group(1)):
            yield _match(m.start(1), m.end(1), FindingKind.AUTH_HEADER, "auth_scheme_credential", "high", 70)
    for m in _CLI_FLAG.finditer(text):
        kind = classify_key(m.group(1)) or FindingKind.TOKEN
        if not is_placeholder_value(m.group(2)):
            yield _match(m.start(2), m.end(2), kind, "cli_flag", "high", 62)
    for m in _XML.finditer(text):
        kind = classify_key(m.group(1).split(":")[-1]) or FindingKind.TOKEN
        if not is_placeholder_value(m.group(2)):
            yield _match(m.start(2), m.end(2), kind, "xml_element", "high", 62)
    yield from _key_value_matches(text, 0, len(text), 0)
    for m in _NEAR_KEYWORD.finditer(text):
        if looks_random_secret(m.group(1), min_length=20) and not _declared_digest(text, m.start(1), m.group(1)):
            yield _match(
                m.start(1), m.end(1), FindingKind.HIGH_ENTROPY, "high_entropy_near_keyword", "medium", 40, "secret"
            )


# --------------------------------------------------------------------------- personal data
_EMAIL = re.compile(
    r"(?<![A-Za-z0-9._%+\-])[A-Za-z0-9._%+\-]{1,64}@"
    r"(?:[A-Za-z0-9](?:[A-Za-z0-9\-]{0,61}[A-Za-z0-9])?\.)+[A-Za-z]{2,24}(?![A-Za-z0-9\-])"
)
_URL_USERINFO_PREFIX = re.compile(r"[A-Za-z][A-Za-z0-9+.\-]*://(?:[^\s/@:?#]*:)?$")
_RESERVED_EMAIL_SUFFIXES = (
    "@example.com",
    "@example.net",
    "@example.org",
    ".example.com",
    ".example.net",
    ".example.org",
    ".example",
    ".test",
    ".invalid",
    ".localhost",
)
_FICTIONAL_EMAIL_SUFFIXES: ContextVar[tuple[str, ...]] = ContextVar(
    "bugclone_privacy_fictional_email_suffixes", default=_RESERVED_EMAIL_SUFFIXES
)


@contextmanager
def report_reserved_email_domains() -> Iterator[None]:
    """Within the block (current context, including tasks and ``asyncio.to_thread`` calls started in
    it), addresses at RFC 2606/6761 reserved domains are reported like any other address.

    By default such addresses are fictional and not reported, which keeps demo data quiet. Detector
    tests use this switch so that the synthetic addresses they plant can live on reserved domains
    (NFR-29) and still prove that real-looking addresses are found."""
    token = _FICTIONAL_EMAIL_SUFFIXES.set(())
    try:
        yield
    finally:
        _FICTIONAL_EMAIL_SUFFIXES.reset(token)


_PHONE = re.compile(
    r"(?<![\w+.\-/])(?:\+\d{1,3}[ .\-]?)?(?:\(\d{1,4}\)[ .\-]?)?\d{2,4}(?:[ .\-]\d{2,4}){1,4}(?![\w\-]|\.\d)"
)
_CARD = re.compile(r"(?<![\d\-.])\d(?:[ \-]?\d){12,47}(?!\d)")
_DIGIT_GROUP = re.compile(r"\d+")


def _card_spans(candidate: str) -> list[tuple[int, int]]:
    """Runs of whole separator-delimited digit groups (13-19 digits) that are plausible PANs.
    Unseparated long numbers are only accepted as a whole, so long numeric ids do not match."""
    groups = [(g.start(), g.end()) for g in _DIGIT_GROUP.finditer(candidate)]
    spans: list[tuple[int, int]] = []
    i = 0
    while i < len(groups):
        digits = ""
        best_j = -1
        for j in range(i, len(groups)):
            digits += candidate[groups[j][0] : groups[j][1]]
            if len(digits) > 19:
                break
            if len(digits) >= 13 and plausible_card_number(digits):
                best_j = j
        if best_j >= 0:
            spans.append((groups[i][0], groups[best_j][1]))
            i = best_j + 1
        else:
            i += 1
    return spans


_IBAN = re.compile(r"(?<![A-Za-z0-9])[A-Z]{2}\d{2}(?: ?[A-Z0-9]){11,30}(?![A-Za-z0-9])")
_SSN = re.compile(r"(?<![\d\-])(?!000|666|9\d\d)\d{3}-(?!00)\d{2}-(?!0000)\d{4}(?![\d\-])")
_NINO = re.compile(
    r"(?<![A-Za-z0-9])(?!BG|GB|NK|KN|TN|NT|ZZ)[A-CEGHJ-PR-TW-Z][A-CEGHJ-NPR-TW-Z] ?\d{2} ?\d{2} ?\d{2} ?[A-D]"
    r"(?![A-Za-z0-9])"
)
_ID_KEYWORD = re.compile(
    r"(?i)\b(?:ssn|social security(?: number)?|passport(?: no\.?| number)?|national id(?:entity)?(?: number)?|"
    r"tax id|taxpayer id|tin|inn|snils|driver'?s licen[cs]e(?: number)?)\b\s*(?:#|no\.?|number)?\s*[:=]?\s*"
    r"([A-Z0-9][A-Z0-9\- ]{4,20}[A-Z0-9])"
)
_IPV4 = re.compile(
    r"(?<![\w.])(?:(?:25[0-5]|2[0-4]\d|1\d\d|[1-9]?\d)\.){3}(?:25[0-5]|2[0-4]\d|1\d\d|[1-9]?\d)(?![\w]|\.\d)"
)
_IPV6 = re.compile(r"(?<![\w:.])(?:[0-9A-Fa-f]{0,4}:){2,7}[0-9A-Fa-f]{0,4}(?:%[A-Za-z0-9]+)?(?![\w:])")


def detect_pii(text: str, ctx: ScanContext) -> Iterator[Match]:
    for m in _EMAIL.finditer(text):
        address = m.group(0).lower()
        fictional = _FICTIONAL_EMAIL_SUFFIXES.get()
        if fictional and address.endswith(fictional):
            continue
        if _URL_USERINFO_PREFIX.search(text[max(0, m.start() - 300) : m.start()]):
            continue  # ``scheme://user[:password]@host``: userinfo + host, not an e-mail address
        yield _match(m.start(), m.end(), FindingKind.EMAIL, "email", "high", 50)
    for m in _CARD.finditer(text):
        for a, b in _card_spans(m.group(0)):
            yield _match(m.start() + a, m.start() + b, FindingKind.CARD_NUMBER, "payment_card", "high", 55)
    for m in _IBAN.finditer(text):
        candidate = m.group(0)
        while candidate:
            if iban_valid(candidate):
                end = m.start() + len(candidate)
                yield _match(m.start(), end, FindingKind.BANK_ACCOUNT, "iban", "high", 55, "iban")
                break
            if " " not in candidate:
                break
            candidate = candidate.rsplit(" ", 1)[0]
    for m in _SSN.finditer(text):
        yield _match(m.start(), m.end(), FindingKind.NATIONAL_ID, "national_id_us_ssn", "medium", 45)
    for m in _NINO.finditer(text):
        yield _match(m.start(), m.end(), FindingKind.NATIONAL_ID, "national_id_uk_nino", "medium", 45)
    for m in _ID_KEYWORD.finditer(text):
        value = m.group(1)
        if sum(c.isdigit() for c in value) >= 4:
            yield _match(m.start(1), m.end(1), FindingKind.NATIONAL_ID, "national_id_keyword", "medium", 45)
    for m in _PHONE.finditer(text):
        raw = m.group(0)
        digits = re.sub(r"\D", "", raw)
        if not (9 <= len(digits) <= 15):
            continue
        separators = re.findall(r"[ .\-]", raw)
        if not (raw.startswith("+") or "(" in raw or len(separators) >= 2):
            continue
        if separators and set(separators) == {"."} and raw.count(".") == 3:
            continue  # dotted quad: handled by the IP detector
        yield _match(m.start(), m.end(), FindingKind.PHONE, "phone_number", "medium", 30)
    for m in _IPV4.finditer(text):
        start = m.start()
        if start >= 2 and text[start - 1] == "/" and text[start - 2].isalpha():
            continue  # product/version tokens such as Chrome/120.0.0.0
        if is_public_ip(m.group(0)):
            yield _match(start, m.end(), FindingKind.IP_ADDRESS, "ipv4_address", "medium", 35)
    for m in _IPV6.finditer(text):
        candidate = m.group(0)
        if candidate.count(":") >= 2 and is_public_ip(candidate):
            yield _match(m.start(), m.end(), FindingKind.IP_ADDRESS, "ipv6_address", "medium", 35)


# --------------------------------------------------------------------------- URLs and encodings
_URL = re.compile(r"(?i)(?<![A-Za-z0-9+.\-])[a-z][a-z0-9+.\-]{1,30}://[^\s'\"<>`]{1,8192}")
_URL_PARTS = re.compile(
    r"^(?P<scheme>[A-Za-z][A-Za-z0-9+.\-]*)://(?:(?P<userinfo>[^@/?#]*)@)?(?P<host>[^/?#]*)"
    r"(?P<path>[^?#]*)(?:\?(?P<query>[^#]*))?(?:#(?P<fragment>.*))?$",
    re.DOTALL,
)
_PARAM_SPLIT = re.compile(r"[&;]")

Scanner = Callable[[str, ScanContext], list[Match]]


def _strip_trailing_punct(url: str) -> str:
    while url and url[-1] in ".,;:!?'\"":
        url = url[:-1]
    while url.endswith(")") and url.count("(") < url.count(")"):
        url = url[:-1]
    while url.endswith("]") and url.count("[") < url.count("]"):
        url = url[:-1]
    return url


def _top_match(matches: list[Match]) -> Match:
    return max(matches, key=lambda x: (x.priority, x.end - x.start))


def url_matches(url: str, base: int, ctx: ScanContext, inner: Scanner) -> Iterator[Match]:
    """Secrets in URL query/fragment parameters (by name or by percent-decoded content) and
    percent-encoded personal data in path segments."""
    parts = _URL_PARTS.match(url)
    if parts is None:
        return
    for group in ("query", "fragment"):
        segment = parts.group(group)
        if not segment or "=" not in segment:
            continue
        seg_start = parts.start(group)
        pos = 0
        for piece in _PARAM_SPLIT.split(segment):
            piece_start = seg_start + pos
            pos += len(piece) + 1
            if "=" not in piece:
                continue
            name, value = piece.split("=", 1)
            if not value:
                continue
            v_start = base + piece_start + len(name) + 1
            v_end = v_start + len(value)
            decoded = unquote_plus(value)
            kind = classify_url_param(unquote_plus(name))
            if kind is not None and not is_placeholder_value(decoded):
                yield _match(v_start, v_end, kind, f"url_param:{kind.value}", "high", 65)
                continue
            if (decoded != value or "://" in decoded) and ctx.depth < MAX_NESTED_DEPTH:
                found = inner(decoded, ctx.nested())
                if found:
                    top = _top_match(found)
                    yield Match(
                        v_start, v_end, top.kind, f"url_encoded:{top.rule}", top.label, top.confidence, top.priority
                    )
    path = parts.group("path")
    if path and "%" in path and ctx.depth < MAX_NESTED_DEPTH:
        p_start = parts.start("path")
        pos = 0
        for seg in path.split("/"):
            seg_start = p_start + pos
            pos += len(seg) + 1
            if "%" not in seg:
                continue
            decoded = unquote(seg)
            if decoded == seg:
                continue
            found = inner(decoded, ctx.nested())
            if found:
                top = _top_match(found)
                yield Match(
                    base + seg_start, base + seg_start + len(seg), top.kind, f"url_encoded:{top.rule}", top.label,
                    top.confidence, top.priority,
                )  # fmt: skip


def detect_urls(text: str, ctx: ScanContext, inner: Scanner) -> Iterator[Match]:
    for m in _URL.finditer(text):
        url = _strip_trailing_punct(m.group(0))
        yield from url_matches(url, m.start(), ctx, inner)


_B64 = re.compile(r"(?<![A-Za-z0-9+/_\-])[A-Za-z0-9+/_\-]{16,}={0,2}(?![A-Za-z0-9+/=_\-])")


def _decode_base64_text(candidate: str) -> str | None:
    body = candidate.rstrip("=")
    if len(body) % 4 == 1:
        return None
    normalized = body.replace("-", "+").replace("_", "/")
    normalized += "=" * (-len(normalized) % 4)
    try:
        raw = base64.b64decode(normalized, validate=True)
    except (binascii.Error, ValueError):
        return None
    if len(raw) < 6:
        return None
    try:
        decoded = raw.decode("utf-8")
    except UnicodeDecodeError:
        return None
    printable = sum(1 for c in decoded if c.isprintable() or c in "\r\n\t")
    if printable / len(decoded) < 0.9:
        return None
    return decoded


def detect_base64(text: str, ctx: ScanContext, inner: Scanner) -> Iterator[Match]:
    if ctx.depth >= MAX_NESTED_DEPTH:
        return
    for count, m in enumerate(_B64.finditer(text)):
        if count >= MAX_BASE64_CANDIDATES:
            ctx.notes.append(f"base64 scan stopped after {MAX_BASE64_CANDIDATES} candidates")
            break
        decoded = _decode_base64_text(m.group(0))
        if decoded is None:
            continue
        found = inner(decoded, ctx.nested())
        if found:
            top = _top_match(found)
            yield Match(m.start(), m.end(), top.kind, f"base64:{top.rule}", top.label, top.confidence, top.priority)


def all_matches(text: str, ctx: ScanContext) -> list[Match]:
    """Run every detector over ``text`` (including URL parameters and base64 blobs, recursively)."""
    found: list[Match] = []
    found.extend(detect_literals(text, ctx))
    found.extend(detect_vendor_secrets(text, ctx))
    found.extend(detect_credentials(text, ctx))
    found.extend(detect_pii(text, ctx))
    found.extend(detect_urls(text, ctx, all_matches))
    found.extend(detect_base64(text, ctx, all_matches))
    return [m for m in found if m.end > m.start]
