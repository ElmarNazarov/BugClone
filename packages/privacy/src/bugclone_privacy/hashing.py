# SPDX-License-Identifier: Apache-2.0
"""Keyed excerpt hashes.

A plain SHA-256 of a low-entropy value (an e-mail, a phone number, a short password) can be
brute-forced, so findings carry ``hmac-sha256:<32 hex>`` computed with a key that never leaves the
process. By default the key is random per process; services that persist findings and want stable
correlation across processes call :func:`set_excerpt_hash_key` with a locally stored secret.
"""

from __future__ import annotations

import hashlib
import hmac
import secrets
import threading

_lock = threading.Lock()
_key: bytes = secrets.token_bytes(32)

EXCERPT_HASH_PREFIX = "hmac-sha256:"


def set_excerpt_hash_key(key: bytes) -> None:
    """Install the HMAC key used for excerpt hashes (at least 16 bytes)."""
    if not isinstance(key, bytes | bytearray) or len(key) < 16:
        raise ValueError("excerpt hash key must be at least 16 bytes")
    global _key
    with _lock:
        _key = bytes(key)


def excerpt_hash(excerpt: str) -> str:
    """Return the keyed, truncated hash of ``excerpt`` (never the excerpt itself)."""
    with _lock:
        key = _key
    digest = hmac.new(key, excerpt.encode("utf-8", "surrogatepass"), hashlib.sha256).hexdigest()
    return EXCERPT_HASH_PREFIX + digest[:32]
