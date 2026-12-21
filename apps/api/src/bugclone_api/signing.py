# SPDX-License-Identifier: Apache-2.0
"""Short-lived signed download tokens (NFR-25: default TTL <= 5 minutes) and the signing key file.

Tokens are issued and verified by :mod:`bugclone_artifacts.tokens` (format ``bcd1.<payload>.<mac>``,
HMAC-SHA256, constant-time comparison, expiry and issued-at checks), so every component that holds the
key (API, workers, CLI) speaks the same format. The API additionally binds the token to the credential
that requested it: the ``sub`` claim is ``"<principal_id>#<credential_id>"`` (or the bare principal id
for credential-less sessions). The download route re-checks access at use time, so a revoked
membership, a revoked token or a deleted/revoked artifact invalidates outstanding links.
"""

from __future__ import annotations

import os
import re
import secrets
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path

from bugclone_artifacts import DownloadTokenInvalidError, load_or_create_signing_key
from bugclone_artifacts import sign_download as _sign
from bugclone_artifacts import verify_download as _verify
from bugclone_domain.errors import BackendUnavailableError

KEY_BYTES = 32
_SUBJECT_SEPARATOR = "#"
_ID_RE = re.compile(r"^[A-Za-z0-9_.:\-]{1,120}$")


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
    """The shared download-signing key (``bugclone_artifacts.load_or_create_signing_key``).

    A missing file is created with 32 random bytes (hex, owner-only). An existing key shorter than
    32 bytes is refused rather than silently replaced, because other components may share it.
    """
    try:
        return load_or_create_signing_key(path)
    except ValueError as exc:
        raise BackendUnavailableError(
            "download signing key is invalid (it must hold at least 32 bytes)",
            details={
                "remediation": (
                    "replace the key file (BUGCLONE_SIGNING_KEY_FILE or {home}/signing.key) with 64 hex characters, "
                    "or delete it to let the API generate a new one (outstanding download links become invalid)"
                )
            },
        ) from exc


@dataclass(frozen=True)
class DownloadClaims:
    artifact_id: str
    project_id: str
    principal_id: str
    credential_id: str | None
    expires_at: datetime
    nonce: str


def _subject(principal_id: str, credential_id: str | None) -> str:
    if not _ID_RE.match(principal_id) or (credential_id is not None and not _ID_RE.match(credential_id)):
        raise ValueError("principal and credential ids must be plain identifiers")
    return principal_id if credential_id is None else f"{principal_id}{_SUBJECT_SEPARATOR}{credential_id}"


def sign_download(
    key: bytes,
    *,
    artifact_id: str,
    project_id: str,
    principal_id: str,
    credential_id: str | None,
    ttl_s: int = 300,
    now: float | None = None,
) -> tuple[str, datetime]:
    """Issue a token bound to artifact, project, principal and credential. Returns ``(token, expires_at)``."""
    token = _sign(
        key,
        artifact_id=artifact_id,
        project_id=project_id,
        principal_id=_subject(principal_id, credential_id),
        ttl_s=ttl_s,
        now=now,
    )
    claims = _verify(key, token, now=now)
    return token, claims.expires_at_datetime


def verify_download(key: bytes, token: str, *, now: float | None = None) -> DownloadClaims:
    """Raise a ``ForbiddenError`` subclass on malformed, tampered or expired tokens (no detail leaks)."""
    claims = _verify(key, token, now=now)
    principal_id, separator, credential_id = claims.principal_id.partition(_SUBJECT_SEPARATOR)
    if not _ID_RE.match(principal_id) or (separator and not _ID_RE.match(credential_id)):
        raise DownloadTokenInvalidError()
    return DownloadClaims(
        artifact_id=claims.artifact_id,
        project_id=claims.project_id,
        principal_id=principal_id,
        credential_id=credential_id if separator else None,
        expires_at=datetime.fromtimestamp(claims.expires_at, UTC),
        nonce=claims.token_id,
    )
