# SPDX-License-Identifier: Apache-2.0
"""Canary credentials (T-10, FR-05).

A canary is a synthetic, recognisable secret planted into test material. Every canary contains the
core ``bcx_canary_<hex>`` so the scanner detects it even when the caller forgot to pass it in
``canaries=`` (the pattern is always active).
"""

from __future__ import annotations

import re
import secrets

CANARY_PREFIX = "bcx_canary_"
CANARY_PATTERN = re.compile(r"bcx_canary_[0-9a-f]{8,64}")

_CANARY_KINDS = ("token", "password", "email", "url", "api_key")


def make_canary(kind: str = "token") -> str:
    """Return a fresh canary value.

    ``kind`` shapes the value so it can be planted where that kind of secret normally lives:

    * ``token`` / ``password`` / ``api_key`` -> ``bcx_canary_<32 hex>``
    * ``email`` -> ``bcx_canary_<32 hex>@canary.invalid``
    * ``url``   -> ``https://canary.invalid/callback?token=bcx_canary_<32 hex>``
    """
    if kind not in _CANARY_KINDS:
        raise ValueError(f"unknown canary kind {kind!r}; expected one of {', '.join(_CANARY_KINDS)}")
    core = CANARY_PREFIX + secrets.token_hex(16)
    if kind == "email":
        return f"{core}@canary.invalid"
    if kind == "url":
        return f"https://canary.invalid/callback?token={core}"
    return core


def contains_canary(text: str) -> bool:
    return CANARY_PATTERN.search(text) is not None
