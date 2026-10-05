"""Short-lived signed download tokens (NFR-25: default TTL <= 5 minutes) and the signing key file.

Token = ``base64url(claims_json) + "." + base64url(HMAC-SHA256(key, claims_json))``. Claims bind the
artifact, project, principal and credential; the download route re-checks access at use time, so a
revoked membership, a revoked token or a deleted/revoked artifact invalidates outstanding links.
"""

from __future__ import annotations

import base64
import hashlib
import hmac
import json
import os
import secrets
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from pathlib import Path

from bugclone_domain.errors import ForbiddenError

KEY_BYTES = 32


def _b64(data: bytes) -> str:
    return base64.urlsafe_b64encode(data).rstrip(b"=").decode("ascii")


def _unb64(data: str) -> bytes:
    padding = "=" * (-len(data) % 4)
    return base64.urlsafe_b64decode(data + padding)


def write_private_file(path: Path, data: bytes) -> None:
    """Create/replace ``path`` with owner-only permissions where the OS supports POSIX modes.

    On Windows the file inherits the ACL of the user's home directory (owner + SYSTEM + Administrators).
    """
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(path.name + f".{secrets.token_hex(4)}.tmp")
    flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_BINARY", 0)
    fd = os.open(tmp, flags, 0o600)
    try:
        with os.fdopen(fd, "wb") as handle:
            handle.write(data)
        os.replace(tmp, path)
    except BaseException:
        tmp.unlink(missing_ok=True)
        raise
    try:
        os.chmod(path, 0o600)
    except OSError:  # pragma: no cover - best effort on platforms without POSIX modes
        pass


def load_or_create_key(path: Path) -> bytes:
    if path.is_file():
        data = path.read_bytes().strip()
        try:
            key = bytes.fromhex(data.decode("ascii"))
        except (UnicodeDecodeError, ValueError):
            key = data
        if len(key) >= 16:
            return key
    key = secrets.token_bytes(KEY_BYTES)
    write_private_file(path, key.hex().encode("ascii") + b"\n")
    return key


@dataclass(frozen=True)
class DownloadClaims:
    artifact_id: str
    project_id: str
    principal_id: str
    credential_id: str | None
    expires_at: datetime
    nonce: str


def sign_download(
    key: bytes,
    *,
    artifact_id: str,
    project_id: str,
    principal_id: str,
    credential_id: str | None,
    ttl_s: int = 300,
) -> tuple[str, datetime]:
    expires_at = datetime.now(UTC) + timedelta(seconds=ttl_s)
    claims = {
        "aid": artifact_id,
        "pid": project_id,
        "sub": principal_id,
        "cid": credential_id,
        "exp": int(expires_at.timestamp()),
        "n": secrets.token_hex(8),
    }
    body = json.dumps(claims, sort_keys=True, separators=(",", ":")).encode("utf-8")
    signature = hmac.new(key, body, hashlib.sha256).digest()
    return f"{_b64(body)}.{_b64(signature)}", expires_at


def verify_download(key: bytes, token: str) -> DownloadClaims:
    """Raise ``ForbiddenError`` on malformed, tampered or expired tokens (no detail leaks)."""
    try:
        body_b64, sig_b64 = token.split(".", 1)
        body = _unb64(body_b64)
        signature = _unb64(sig_b64)
    except (ValueError, TypeError) as exc:
        raise ForbiddenError("invalid download token") from exc
    expected = hmac.new(key, body, hashlib.sha256).digest()
    if not hmac.compare_digest(expected, signature):
        raise ForbiddenError("invalid download token")
    try:
        claims = json.loads(body)
        expires_at = datetime.fromtimestamp(int(claims["exp"]), UTC)
        parsed = DownloadClaims(
            artifact_id=str(claims["aid"]),
            project_id=str(claims["pid"]),
            principal_id=str(claims["sub"]),
            credential_id=None if claims.get("cid") is None else str(claims["cid"]),
            expires_at=expires_at,
            nonce=str(claims.get("n", "")),
        )
    except (ValueError, KeyError, TypeError) as exc:
        raise ForbiddenError("invalid download token") from exc
    if parsed.expires_at <= datetime.now(UTC):
        raise ForbiddenError("download link expired")
    return parsed
