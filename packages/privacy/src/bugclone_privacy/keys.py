# SPDX-License-Identifier: Apache-2.0
"""Classification of field / header / parameter names that carry secrets.

``classify_key`` returns the finding kind for *strong* names (whose values are always redacted,
whatever they look like, e.g. ``password``, ``api_key``, ``Authorization``). ``is_weak_secret_key``
marks names whose values are redacted only when they look like random secrets (high entropy), e.g.
``signing_key``, ``nonce``, ``hash``.
"""

from __future__ import annotations

import math
import re
from collections import Counter

from bugclone_domain.enums import FindingKind

_CAMEL = re.compile(r"(?<=[a-z0-9])(?=[A-Z])")
_SPLIT = re.compile(r"[^a-z0-9]+")

# Tokens that turn a secret-sounding name into metadata about the secret (``token_type``,
# ``max_tokens``, ``password_reset_url``...). Their values are not the secret itself.
_METADATA_TOKENS = frozenset(
    {
        "type",
        "types",
        "count",
        "counts",
        "limit",
        "limits",
        "max",
        "min",
        "total",
        "used",
        "usage",
        "budget",
        "length",
        "len",
        "size",
        "expiry",
        "expires",
        "expiresin",
        "expired",
        "ttl",
        "name",
        "names",
        "format",
        "hint",
        "policy",
        "url",
        "uri",
        "endpoint",
        "path",
        "file",
        "enabled",
        "required",
        "rotation",
        "changed",
        "reset",
        "updated",
        "created",
        "at",
        "strength",
        "rules",
        "label",
        "placeholder",
        "field",
        "table",
        "prompt",
        "tokens",
        "tokenizer",
        "estimate",
        "ref",
        "version",
        "algorithm",
        "alg",
        "scheme",
        "mode",
        "kind",
        "status",
        "valid",
        "visible",
        "id",
    }
)

# ``id`` is metadata for most names (``token_id``) but the session identifier IS the secret.
_ID_SECRET_JOINED = frozenset({"sessionid", "sessid", "sid", "phpsessid", "jsessionid", "aspnetsessionid"})

_URL_EXTRA_STRONG = frozenset(
    {
        "code",
        "key",
        "sig",
        "signature",
        "xamzsignature",
        "xamzcredential",
        "xamzsecuritytoken",
        "xgoogsignature",
        "xgoogcredential",
        "auth",
        "jwt",
        "otp",
        "pin",
        "session",
        "sid",
        "ticket",
        "apikey",
        "accesstoken",
        "idtoken",
        "refreshtoken",
    }
)


def key_tokens(name: str) -> list[str]:
    """Split ``apiKey`` / ``X-Api-Key`` / ``DB_PASSWORD`` / ``http.request.header.authorization``."""
    spaced = _CAMEL.sub("_", name.strip())
    return [t for t in _SPLIT.split(spaced.lower()) if t]


def _classify_tokens(tokens: list[str]) -> FindingKind | None:
    if not tokens:
        return None
    joined = "".join(tokens)
    tset = set(tokens)
    if joined in _ID_SECRET_JOINED or (tokens[-2:] == ["session", "id"]):
        return FindingKind.TOKEN
    if any(s in joined for s in ("connectionstring", "connstr", "databaseurl", "dburl")) or "dsn" in tset:
        return FindingKind.CONNECTION_STRING
    if tset & _METADATA_TOKENS:
        return None
    if "privatekey" in joined:
        return FindingKind.PRIVATE_KEY
    if (
        tset
        & {"password", "passwd", "pwd", "passphrase", "pass", "passcode", "otp", "pin", "credential", "credentials"}
        or "password" in joined
        or "passwd" in joined
    ):
        return FindingKind.PASSWORD
    if "authorization" in tset or "authorization" in joined or tokens[-1] == "auth" or joined in {"auth", "basicauth"}:
        return FindingKind.AUTH_HEADER
    if tset & {"cookie", "cookies", "setcookie"} or joined in {"setcookie"}:
        return FindingKind.COOKIE
    if any(s in joined for s in ("apikey", "accesskey", "secretkey", "clientsecret", "masterkey", "signingkey")) or (
        tset & {"secret", "secrets"}
    ):
        return FindingKind.API_KEY
    if tset & {"token", "jwt", "bearer", "csrf", "xsrf", "signature", "sig", "session"} or any(
        s in joined for s in ("accesstoken", "refreshtoken", "idtoken", "authtoken", "apitoken", "sessiontoken")
    ):
        return FindingKind.TOKEN
    return None


def classify_key(name: str) -> FindingKind | None:
    """Kind of secret carried by a field/header/parameter called ``name`` (strong names only)."""
    return _classify_tokens(key_tokens(name))


def classify_url_param(name: str) -> FindingKind | None:
    """Like :func:`classify_key`, plus names that are secrets in URLs (``code``, ``key``, ``sig``...)."""
    tokens = key_tokens(name)
    kind = _classify_tokens(tokens)
    if kind is not None:
        return kind
    joined = "".join(tokens)
    if joined in _URL_EXTRA_STRONG:
        if joined in {"otp", "pin"}:
            return FindingKind.PASSWORD
        if joined in {"key", "apikey"}:
            return FindingKind.API_KEY
        return FindingKind.TOKEN
    return None


_WEAK_TOKENS = frozenset(
    {"key", "keys", "hash", "salt", "nonce", "seed", "code", "sign", "hmac", "digest", "fingerprint", "cert", "secret"}
)


def is_weak_secret_key(name: str) -> bool:
    """Names whose values are secrets only when they look random (entropy-gated)."""
    tokens = key_tokens(name)
    if not tokens:
        return False
    return bool(set(tokens) & _WEAK_TOKENS) or "key" in tokens[-1]


def shannon_entropy(value: str) -> float:
    """Shannon entropy in bits per character."""
    if not value:
        return 0.0
    counts = Counter(value)
    n = len(value)
    return -sum((c / n) * math.log2(c / n) for c in counts.values())


_UUID = re.compile(r"^[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}$")
_SHA256_HEX = re.compile(r"^(?:sha256:)?[0-9a-f]{64}$")
#: Last name tokens that declare a field as a content digest (``manifest_hash``, ``snapshot_sha256``).
_DIGEST_TOKENS = frozenset({"hash", "sha256", "digest"})
#: Strong kinds whose digests stay findings: an unsalted SHA-256 of a password or PIN can be brute-forced.
_DIGEST_STILL_SECRET = frozenset({FindingKind.PASSWORD})


def is_digest_key(name: str) -> bool:
    """``*_hash``, ``*_sha256``, ``*digest``/``*sha256`` names: the field declares a content digest."""
    tokens = key_tokens(name)
    if not tokens:
        return False
    last = tokens[-1]
    return last in _DIGEST_TOKENS or last.endswith(("digest", "sha256"))


def is_typed_digest(name: str, value: str) -> bool:
    """True for a typed SHA-256 digest: 64 lowercase hex characters (optionally ``sha256:``-prefixed)
    as the value of a digest-named field. Such values are fingerprints, not secrets, and are not
    reported as high-entropy strings or as the secret named by the rest of the field name -- except
    password digests (see ``_DIGEST_STILL_SECRET``)."""
    return bool(_SHA256_HEX.match(value.strip())) and is_digest_key(name)


def digest_exempt(name: str, value: str, kind: FindingKind | None) -> bool:
    """Whether a finding of ``kind`` for ``name=value`` is suppressed because the value is a typed digest."""
    return kind not in _DIGEST_STILL_SECRET and is_typed_digest(name, value)


_SECRETISH_CHARS = re.compile(r"^[A-Za-z0-9+/=_\-.~:]+$")


def looks_random_secret(value: str, *, min_length: int = 16, min_entropy: float = 3.3) -> bool:
    """Heuristic for "generic high-entropy string": long, no spaces, mixed letters+digits, random-looking."""
    if len(value) < min_length or len(value) > 4096:
        return False
    if _UUID.match(value):
        return False
    if not _SECRETISH_CHARS.match(value):
        return False
    has_digit = any(c.isdigit() for c in value)
    has_alpha = any(c.isalpha() for c in value)
    if not (has_digit and has_alpha):
        return False
    return shannon_entropy(value) >= min_entropy
