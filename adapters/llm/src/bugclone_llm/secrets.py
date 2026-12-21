# SPDX-License-Identifier: Apache-2.0
"""API key resolution from ``api_key_ref`` (``env:NAME``, bare ``NAME`` or ``file:PATH``).

The resolved key is returned as :class:`pydantic.SecretStr` so that accidental ``repr``/logging does
not reveal it. Error messages name the *reference* (which is not secret) but never the value.
"""

from __future__ import annotations

import os
from collections.abc import Mapping
from pathlib import Path

from pydantic import SecretStr

from bugclone_domain.enums import ModelErrorClass
from bugclone_llm.errors import ModelError

MAX_KEY_FILE_BYTES = 64 * 1024


def resolve_api_key(ref: str | None, *, environ: Mapping[str, str] | None = None) -> SecretStr | None:
    """Resolve a key reference. ``None`` ref -> ``None`` (provider without authentication)."""
    if ref is None:
        return None
    env = os.environ if environ is None else environ
    if ref.startswith("file:"):
        return _read_key_file(Path(ref[5:]).expanduser())
    name = ref[4:] if ref.startswith("env:") else ref
    value = env.get(name)
    if not value or not value.strip():
        raise ModelError(
            ModelErrorClass.UNAVAILABLE,
            f"API key reference env:{name} is not set",
            retryable=False,
            details={"remediation": f"export {name}=<key> in the worker environment"},
        )
    return SecretStr(value.strip())


def _read_key_file(path: Path) -> SecretStr:
    try:
        size = path.stat().st_size
        if size > MAX_KEY_FILE_BYTES:
            raise ModelError(ModelErrorClass.UNAVAILABLE, "API key file is unexpectedly large", retryable=False)
        value = path.read_text(encoding="utf-8").strip()
    except OSError:
        raise ModelError(
            ModelErrorClass.UNAVAILABLE,
            "API key file referenced by api_key_ref is not readable",
            retryable=False,
            details={"remediation": "check the file: reference in BUGCLONE_LLM_API_KEY_REF"},
        ) from None
    if not value:
        raise ModelError(
            ModelErrorClass.UNAVAILABLE, "API key file referenced by api_key_ref is empty", retryable=False
        )
    return SecretStr(value)
