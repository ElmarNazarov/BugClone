# SPDX-License-Identifier: Apache-2.0
"""Public half of the deployment's capsule signing key (``GET /capsules/signing-key``, contracts 0.11 §7).

The orchestrator owns the Ed25519 private key (``{home}/keys/capsule-ed25519.pem``, override
``BUGCLONE_CAPSULE_SIGNING_KEY_FILE``) and writes the public half next to it as ``*.pub.pem``. The API reads
only that public file. It never reads, derives or serves the private key; a missing, unreadable or invalid
public key is a typed ``BACKEND_UNAVAILABLE`` (503) with remediation, never a made-up key.
"""

from __future__ import annotations

import asyncio
import hashlib
from pathlib import Path

from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PublicKey

from bugclone_domain.errors import BackendUnavailableError
from bugclone_domain.models.api import SigningKeyOut

MAX_PEM_BYTES = 16 * 1024
_REMEDIATION = (
    "start the orchestrator worker once so it creates the capsule signing key and writes its public half "
    "(<key>.pub.pem), then make that file readable by the API: share BUGCLONE_HOME, set "
    "BUGCLONE_CAPSULE_SIGNING_KEY_FILE to the worker's key path, or set BUGCLONE_CAPSULE_SIGNING_PUBLIC_KEY_FILE"
)


def _unavailable(message: str, path: Path) -> BackendUnavailableError:
    # Only the file name: absolute deployment paths stay out of API responses.
    return BackendUnavailableError(message, details={"file": path.name, "remediation": _REMEDIATION})


def parse_public_key(pem: bytes, path: Path) -> SigningKeyOut:
    """Validate an Ed25519 SubjectPublicKeyInfo PEM and describe it; raises ``BackendUnavailableError``."""
    if b"PRIVATE KEY" in pem:
        raise _unavailable("the capsule public key file contains a private key; refusing to serve it", path)
    try:
        key = serialization.load_pem_public_key(pem)
    except (ValueError, TypeError) as exc:
        raise _unavailable("the capsule public key file is not a valid PEM public key", path) from exc
    if not isinstance(key, Ed25519PublicKey):
        raise _unavailable("the capsule public key is not an Ed25519 key", path)
    raw = key.public_bytes(encoding=serialization.Encoding.Raw, format=serialization.PublicFormat.Raw)
    canonical = key.public_bytes(
        encoding=serialization.Encoding.PEM, format=serialization.PublicFormat.SubjectPublicKeyInfo
    ).decode("ascii")
    fingerprint = hashlib.sha256(raw).hexdigest()
    return SigningKeyOut(key_id=f"sha256:{fingerprint}", public_key_pem=canonical, fingerprint_sha256=fingerprint)


def _read(path: Path) -> bytes:
    try:
        with path.open("rb") as handle:
            data = handle.read(MAX_PEM_BYTES + 1)
    except FileNotFoundError as exc:
        raise _unavailable("the capsule signing public key has not been created yet", path) from exc
    except OSError as exc:
        raise _unavailable("the capsule signing public key cannot be read by the API", path) from exc
    if len(data) > MAX_PEM_BYTES:
        raise _unavailable("the capsule public key file is too large to be a PEM public key", path)
    return data


async def load(path: Path) -> SigningKeyOut:
    data = await asyncio.to_thread(_read, path)
    return parse_public_key(data, path)
