# SPDX-License-Identifier: Apache-2.0
"""Optional Ed25519 manifest signatures (§11.2, TH-12).

The signed message is the UTF-8 encoding of ``manifest.manifest_hash()`` (``sha256:<hex>`` over the
canonical JSON of the manifest *without* its ``signature`` field), so any implementation that can
canonicalize JSON can verify it. A signature attests who signed the manifest, not that its claims
are true; file integrity is still established by recomputing every file hash.
"""

from __future__ import annotations

import base64
import binascii
import hashlib

from cryptography.exceptions import InvalidSignature
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey, Ed25519PublicKey

from bugclone_domain.errors import ValidationFailedError
from bugclone_domain.models.capsule import CapsuleManifest, CapsuleSignature


def _signed_message(manifest: CapsuleManifest) -> bytes:
    return manifest.manifest_hash().encode("utf-8")


def load_private_key(private_key_pem: bytes) -> Ed25519PrivateKey:
    try:
        key = serialization.load_pem_private_key(private_key_pem, password=None)
    except (ValueError, TypeError) as exc:
        raise ValidationFailedError("signing key is not an unencrypted PEM private key") from exc
    if not isinstance(key, Ed25519PrivateKey):
        raise ValidationFailedError("capsule signing key must be Ed25519")
    return key


def load_public_key(public_key_pem: bytes) -> Ed25519PublicKey:
    try:
        key = serialization.load_pem_public_key(public_key_pem)
    except (ValueError, TypeError) as exc:
        raise ValidationFailedError("verification key is not a PEM public key") from exc
    if not isinstance(key, Ed25519PublicKey):
        raise ValidationFailedError("capsule verification key must be Ed25519")
    return key


def sign_manifest(manifest: CapsuleManifest, private_key_pem: bytes, key_id: str) -> CapsuleManifest:
    """Return a copy of ``manifest`` carrying an Ed25519 signature over its manifest hash."""
    if not key_id:
        raise ValidationFailedError("key_id is required")
    key = load_private_key(private_key_pem)
    value = base64.b64encode(key.sign(_signed_message(manifest))).decode("ascii")
    return manifest.model_copy(update={"signature": CapsuleSignature(key_id=key_id, value=value)})


def verify_signature(manifest: CapsuleManifest, public_key_pem: bytes) -> bool:
    """``True`` only if the manifest carries a signature that verifies under ``public_key_pem``."""
    if manifest.signature is None:
        return False
    key = load_public_key(public_key_pem)
    try:
        raw = base64.b64decode(manifest.signature.value, validate=True)
    except (binascii.Error, ValueError):
        return False
    try:
        key.verify(raw, _signed_message(manifest))
    except InvalidSignature:
        return False
    return True


def generate_signing_keypair() -> tuple[bytes, bytes]:
    """Generate an Ed25519 key pair: ``(private_pem_pkcs8_unencrypted, public_pem_spki)``."""
    key = Ed25519PrivateKey.generate()
    private_pem = key.private_bytes(
        encoding=serialization.Encoding.PEM,
        format=serialization.PrivateFormat.PKCS8,
        encryption_algorithm=serialization.NoEncryption(),
    )
    public_pem = key.public_key().public_bytes(
        encoding=serialization.Encoding.PEM, format=serialization.PublicFormat.SubjectPublicKeyInfo
    )
    return private_pem, public_pem


def public_key_fingerprint(public_key_pem: bytes) -> str:
    """``sha256:<hex>`` of the raw 32-byte public key (handy as a ``key_id``)."""
    key = load_public_key(public_key_pem)
    raw = key.public_bytes(encoding=serialization.Encoding.Raw, format=serialization.PublicFormat.Raw)
    return "sha256:" + hashlib.sha256(raw).hexdigest()
