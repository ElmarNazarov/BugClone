# SPDX-License-Identifier: Apache-2.0
"""Short-lived signed download tokens (NFR-25, T-25, TH-07).

Format: ``bcd1.<base64url(payload)>.<base64url(hmac_sha256(key, "bcd1." + payload_b64))>`` where the
payload is canonical JSON ``{"aid","exp","iat","jti","pid","sub"}``. Verification recomputes the MAC
with a constant-time comparison before parsing anything, then checks expiry. Tokens are bearer
credentials: never log them.
"""

from __future__ import annotations

import base64
import binascii
import hashlib
import hmac
import json
import os
import secrets
import time
from datetime import UTC, datetime
from pathlib import Path

from pydantic import BaseModel

from bugclone_artifacts.errors import DownloadTokenExpiredError, DownloadTokenInvalidError
from bugclone_artifacts.ids import safe_id

TOKEN_VERSION = "bcd1"
DEFAULT_TTL_S = 300
MAX_TTL_S = 3600
MIN_KEY_BYTES = 32
MAX_TOKEN_LENGTH = 2048
#: Tolerated clock skew for tokens issued "in the future" by another host.
ISSUED_AT_SKEW_S = 60


class DownloadClaims(BaseModel):
    artifact_id: str
    project_id: str
    principal_id: str
    issued_at: int
    expires_at: int
    token_id: str

    @property
    def expires_at_datetime(self) -> datetime:
        return datetime.fromtimestamp(self.expires_at, UTC)


def _b64encode(data: bytes) -> str:
    return base64.urlsafe_b64encode(data).rstrip(b"=").decode("ascii")


def _b64decode(text: str) -> bytes:
    if not text or any(c not in "ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789-_" for c in text):
        raise DownloadTokenInvalidError()
    try:
        return base64.urlsafe_b64decode(text + "=" * (-len(text) % 4))
    except (binascii.Error, ValueError) as exc:
        raise DownloadTokenInvalidError() from exc


def _check_key(key: bytes) -> bytes:
    if not isinstance(key, bytes | bytearray) or len(key) < MIN_KEY_BYTES:
        raise ValueError(f"signing key must be at least {MIN_KEY_BYTES} bytes")
    return bytes(key)


def _mac(key: bytes, signing_input: str) -> bytes:
    return hmac.new(key, signing_input.encode("ascii"), hashlib.sha256).digest()


def sign_download(
    key: bytes,
    *,
    artifact_id: str,
    project_id: str,
    principal_id: str,
    ttl_s: int = DEFAULT_TTL_S,
    now: float | None = None,
) -> str:
    """Issue a download token bound to artifact, project and principal, valid for ``ttl_s`` seconds
    (default 5 minutes, at most 1 hour)."""
    key = _check_key(key)
    if not isinstance(ttl_s, int) or not (1 <= ttl_s <= MAX_TTL_S):
        raise ValueError(f"ttl_s must be between 1 and {MAX_TTL_S} seconds")
    if not principal_id or len(principal_id) > 256:
        raise ValueError("principal_id must be a non-empty string of at most 256 characters")
    issued = int(time.time() if now is None else now)
    payload = {
        "aid": safe_id(artifact_id, field="artifact_id"),
        "exp": issued + ttl_s,
        "iat": issued,
        "jti": secrets.token_hex(12),
        "pid": safe_id(project_id, field="project_id"),
        "sub": principal_id,
    }
    body = _b64encode(json.dumps(payload, sort_keys=True, separators=(",", ":")).encode("utf-8"))
    signing_input = f"{TOKEN_VERSION}.{body}"
    return f"{signing_input}.{_b64encode(_mac(key, signing_input))}"


def verify_download(key: bytes, token: str, *, now: float | None = None) -> DownloadClaims:
    """Verify signature and expiry; raises ``DownloadTokenInvalidError`` (tampered/malformed) or
    ``DownloadTokenExpiredError``."""
    key = _check_key(key)
    if not isinstance(token, str) or not token or len(token) > MAX_TOKEN_LENGTH:
        raise DownloadTokenInvalidError()
    parts = token.split(".")
    if len(parts) != 3 or parts[0] != TOKEN_VERSION:
        raise DownloadTokenInvalidError()
    signing_input = f"{parts[0]}.{parts[1]}"
    expected = _mac(key, signing_input)
    provided = _b64decode(parts[2])
    if not hmac.compare_digest(expected, provided):
        raise DownloadTokenInvalidError()
    try:
        payload = json.loads(_b64decode(parts[1]).decode("utf-8"))
    except (UnicodeDecodeError, ValueError) as exc:
        raise DownloadTokenInvalidError() from exc
    if not isinstance(payload, dict):
        raise DownloadTokenInvalidError()
    try:
        claims = DownloadClaims(
            artifact_id=str(payload["aid"]),
            project_id=str(payload["pid"]),
            principal_id=str(payload["sub"]),
            issued_at=int(payload["iat"]),
            expires_at=int(payload["exp"]),
            token_id=str(payload["jti"]),
        )
    except (KeyError, TypeError, ValueError) as exc:
        raise DownloadTokenInvalidError() from exc
    current = time.time() if now is None else now
    if claims.issued_at > current + ISSUED_AT_SKEW_S or claims.expires_at <= claims.issued_at:
        raise DownloadTokenInvalidError()
    if current >= claims.expires_at:
        raise DownloadTokenExpiredError()
    return claims


def load_or_create_signing_key(path: Path) -> bytes:
    """Read the download signing key (64 hex chars or >= 32 raw bytes), creating a random one with
    owner-only permissions when the file does not exist."""
    path = Path(path).expanduser()
    try:
        raw = path.read_bytes()
    except FileNotFoundError:
        path.parent.mkdir(parents=True, exist_ok=True)
        key = secrets.token_bytes(32)
        try:
            fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_BINARY", 0), 0o600)
        except FileExistsError:
            return load_or_create_signing_key(path)
        with os.fdopen(fd, "wb") as fh:
            fh.write(key.hex().encode("ascii") + b"\n")
        return key
    text = raw.strip()
    try:
        decoded = bytes.fromhex(text.decode("ascii"))
    except (UnicodeDecodeError, ValueError):
        decoded = raw
    return _check_key(decoded)
