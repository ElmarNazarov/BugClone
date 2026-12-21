# SPDX-License-Identifier: Apache-2.0
"""Conservative secret classification for environment variables and evidence (TH-13).

Adapters never copy a value that *might* be a credential into an AppSpec, a report or a log. When in
doubt the value is dropped and only the key name is kept (``env_keys``: injected at runtime by the
trusted launcher from a synthetic provider). This module is intentionally simple and dependency-free;
the full detector suite lives in ``bugclone_privacy``.
"""

from __future__ import annotations

import re
from collections.abc import Mapping
from typing import Any, Final

REDACTED: Final = "[REDACTED]"

_SECRET_NAME_RE: Final = re.compile(
    r"(PASS(WORD|WD|PHRASE)?|SECRET|TOKEN|API_?KEY|ACCESS_?KEY|PRIVATE_?KEY|CREDENTIAL|SESSION|COOKIE"
    r"|AUTH|DSN|CONN(ECTION)?_?STR(ING)?|DATABASE_URL|_URI$|SIGNING|SALT|CERT|JWT|BEARER)",
    re.IGNORECASE,
)

_SECRET_VALUE_RES: Final = (
    re.compile(r"[a-z][a-z0-9+.\-]*://[^/\s:@]+:[^/\s@]+@", re.IGNORECASE),  # URL with user:password@
    re.compile(r"-----BEGIN [A-Z ]*PRIVATE KEY-----"),
    re.compile(r"\b(ghp|gho|ghu|ghs|ghr|github_pat)_[A-Za-z0-9_]{20,}"),
    re.compile(r"\bsk-[A-Za-z0-9\-_]{16,}"),
    re.compile(r"\bxox[abpors]-[A-Za-z0-9\-]{10,}"),
    re.compile(r"\bAKIA[0-9A-Z]{16}\b"),
    re.compile(r"\beyJ[A-Za-z0-9_\-]{8,}\.[A-Za-z0-9_\-]{8,}\.[A-Za-z0-9_\-]{8,}"),  # JWT
    re.compile(r"^(Bearer|Basic)\s+\S{8,}$", re.IGNORECASE),
)

_INTERPOLATION_RE: Final = re.compile(r"\$\{?[A-Za-z_][A-Za-z0-9_]*")


def is_secret_name(name: str) -> bool:
    """True when an environment/config key name suggests a credential."""
    return bool(_SECRET_NAME_RE.search(name))


def is_secret_value(value: str) -> bool:
    """True when a literal value looks like a credential (URL userinfo, PEM key, known token formats)."""
    return any(pattern.search(value) for pattern in _SECRET_VALUE_RES)


def is_interpolated(value: str) -> bool:
    """True when a value references host environment interpolation (``${VAR}`` / ``$VAR``)."""
    return bool(_INTERPOLATION_RE.search(value))


def split_env(env: Mapping[str, Any]) -> tuple[dict[str, str], list[str], list[str]]:
    """Split an env mapping into (safe literals, runtime-injected key names, dropped key names).

    * secret-looking names or values -> key name only (``env_keys``), value dropped;
    * ``${VAR}`` interpolations -> key name only (the value would come from the host environment,
      which is never propagated into a sandbox);
    * ``None`` values (``KEY`` without ``=value`` in compose) -> key name only;
    * non-string scalars are rendered as strings; nested structures are dropped.
    """
    literals: dict[str, str] = {}
    keys: list[str] = []
    dropped: list[str] = []
    for raw_key, raw_value in env.items():
        key = str(raw_key)
        if raw_value is None:
            keys.append(key)
            continue
        if isinstance(raw_value, dict | list | tuple | set):
            dropped.append(key)
            continue
        value = str(raw_value).lower() if isinstance(raw_value, bool) else str(raw_value)
        if is_secret_name(key) or is_secret_value(value) or is_interpolated(value):
            keys.append(key)
            continue
        literals[key] = value
    return literals, sorted(set(keys)), sorted(set(dropped))


def redact(value: Any, *, max_string: int = 4096, _depth: int = 0) -> Any:
    """Recursively redact secret-looking keys/values and truncate long strings (sanitized evidence)."""
    if _depth > 32:
        return REDACTED
    if isinstance(value, Mapping):
        out: dict[str, Any] = {}
        for k, v in value.items():
            key = str(k)
            out[key] = REDACTED if is_secret_name(key) else redact(v, max_string=max_string, _depth=_depth + 1)
        return out
    if isinstance(value, list | tuple):
        return [redact(v, max_string=max_string, _depth=_depth + 1) for v in value]
    if isinstance(value, str):
        if is_secret_value(value):
            return REDACTED
        return value if len(value) <= max_string else value[:max_string] + "...[truncated]"
    if value is None or isinstance(value, bool | int | float):
        return value
    return redact(str(value), max_string=max_string, _depth=_depth + 1)
