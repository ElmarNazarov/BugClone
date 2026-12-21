# SPDX-License-Identifier: Apache-2.0
"""Offline verification of capsule manifest signatures (Master §11.2, TH-12; contracts 0.11).

A deployment signs each capsule manifest with an Ed25519 key and publishes the public half at
``GET /capsules/signing-key`` (:class:`~bugclone_domain.models.api.SigningKeyOut`). The signed message is the
UTF-8 text of the manifest hash, ``sha256:<hex>`` over the canonical JSON (sorted keys, ``,``/``:``
separators, UTF-8, no NaN) of the manifest **without** its ``signature`` field. Everything here runs
offline once the key is known: fetch the key once, keep it, and verify ``.bcz`` files or API manifests later.

The hash is recomputed from the manifest as received (raw JSON), not from a re-serialized model, so a
manifest written by a newer BugClone with fields this client does not know still verifies.

A valid signature proves **who** signed the manifest, not that its claims are true: file integrity is
established separately by recomputing every file hash (``bugclone capsule verify``), and verdicts come
only from the deterministic oracle.

Ed25519 needs the ``cryptography`` package, which the SDK does not require; without it every check raises
:class:`SignatureVerificationUnavailable` (never a silent "valid").
"""

from __future__ import annotations

import base64
import binascii
import hashlib
import json
import os
import zipfile
from collections.abc import Mapping
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Any, Literal

from bugclone_domain.canonical import canonical_json
from bugclone_domain.errors import BugCloneError, ValidationFailedError
from bugclone_domain.models.api import CapsuleManifestOut, SigningKeyOut
from bugclone_domain.models.capsule import CapsuleManifest

#: ``manifest.json`` larger than this is refused (the capsule format keeps manifests far smaller).
MAX_MANIFEST_BYTES = 16 * 1024 * 1024
_MANIFEST_NAME = "manifest.json"

SignatureReason = Literal["verified", "unsigned", "key_mismatch", "bad_signature", "hash_mismatch"]
ManifestSource = CapsuleManifest | CapsuleManifestOut | Mapping[str, Any] | str | bytes | os.PathLike[str]
KeySource = SigningKeyOut | Mapping[str, Any] | str | bytes


class SignatureVerificationUnavailable(BugCloneError):
    """Ed25519 verification is not possible on this host (the ``cryptography`` package is missing)."""

    remediation = "install the 'cryptography' package (uv add cryptography / pip install cryptography)"


@dataclass(frozen=True)
class SignatureCheck:
    """Outcome of :func:`verify_capsule_signature`; ``valid`` is true only for ``reason == "verified"``."""

    valid: bool
    reason: SignatureReason
    signed: bool
    manifest_hash: str
    key_id: str | None
    expected_key_id: str
    message: str

    def as_dict(self) -> dict[str, Any]:
        return asdict(self)


# ------------------------------------------------------------------------------------------- keys
def _ed25519() -> Any:
    try:
        from cryptography.hazmat.primitives import serialization
        from cryptography.hazmat.primitives.asymmetric import ed25519
    except ImportError as exc:  # pragma: no cover - exercised only on hosts without cryptography
        raise SignatureVerificationUnavailable(
            "Ed25519 signature verification needs the 'cryptography' package",
            details={"remediation": SignatureVerificationUnavailable.remediation},
        ) from exc
    return serialization, ed25519


def _load_public_key(pem: str | bytes) -> Any:
    serialization, ed25519 = _ed25519()
    data = pem.encode("ascii") if isinstance(pem, str) else pem
    try:
        key = serialization.load_pem_public_key(data)
    except (ValueError, TypeError, UnicodeError) as exc:
        raise ValidationFailedError("signing key is not a PEM public key") from exc
    if not isinstance(key, ed25519.Ed25519PublicKey):
        raise ValidationFailedError("capsule signing key must be Ed25519")
    return key


def public_key_fingerprint(public_key_pem: str | bytes) -> str:
    """Lower-case hex sha256 of the raw 32-byte Ed25519 key (``SigningKeyOut.fingerprint_sha256``)."""
    serialization, _ = _ed25519()
    raw = _load_public_key(public_key_pem).public_bytes(
        encoding=serialization.Encoding.Raw, format=serialization.PublicFormat.Raw
    )
    return hashlib.sha256(raw).hexdigest()


def load_signing_key(source: KeySource) -> SigningKeyOut:
    """A :class:`SigningKeyOut` from the API model, its JSON (text/bytes/mapping) or a bare SPKI PEM.

    The key is checked: ``fingerprint_sha256`` must be the sha256 of the PEM's raw key and ``key_id`` must be
    ``"sha256:" + fingerprint_sha256``. A tampered or mismatched key raises ``ValidationFailedError``.
    """
    if isinstance(source, SigningKeyOut):
        key = source
    elif isinstance(source, Mapping):
        key = SigningKeyOut.model_validate(dict(source))
    else:
        text = source.decode("utf-8") if isinstance(source, bytes) else source
        stripped = text.strip()
        if stripped.startswith("{"):
            key = SigningKeyOut.model_validate_json(stripped)
        else:
            fingerprint = public_key_fingerprint(stripped)
            key = SigningKeyOut(
                key_id=f"sha256:{fingerprint}", public_key_pem=stripped + "\n", fingerprint_sha256=fingerprint
            )
    actual = public_key_fingerprint(key.public_key_pem)
    if actual != key.fingerprint_sha256:
        raise ValidationFailedError("signing key fingerprint does not match its public key")
    return key


# ------------------------------------------------------------------------------------------- manifests
def _read_manifest_file(path: Path) -> dict[str, Any]:
    if zipfile.is_zipfile(path):
        with zipfile.ZipFile(path) as archive:
            try:
                info = archive.getinfo(_MANIFEST_NAME)
            except KeyError as exc:
                raise ValidationFailedError(f"{path.name} has no {_MANIFEST_NAME}") from exc
            if info.file_size > MAX_MANIFEST_BYTES:
                raise ValidationFailedError(f"{_MANIFEST_NAME} exceeds {MAX_MANIFEST_BYTES} bytes")
            with archive.open(info) as handle:
                data = handle.read(MAX_MANIFEST_BYTES + 1)
    else:
        candidate = path / _MANIFEST_NAME if path.is_dir() else path
        if candidate.stat().st_size > MAX_MANIFEST_BYTES:
            raise ValidationFailedError(f"{candidate.name} exceeds {MAX_MANIFEST_BYTES} bytes")
        data = candidate.read_bytes()
    if len(data) > MAX_MANIFEST_BYTES:
        raise ValidationFailedError(f"{_MANIFEST_NAME} exceeds {MAX_MANIFEST_BYTES} bytes")
    return _parse_manifest_json(data)


def _parse_manifest_json(data: str | bytes) -> dict[str, Any]:
    try:
        value = json.loads(data)
    except (ValueError, UnicodeDecodeError) as exc:
        raise ValidationFailedError("manifest is not valid UTF-8 JSON") from exc
    if not isinstance(value, dict):
        raise ValidationFailedError("manifest must be a JSON object")
    return value


def raw_manifest(source: ManifestSource) -> dict[str, Any]:
    """The manifest as a JSON object from a model, an API envelope, JSON text, a ``.bcz`` or a capsule folder.

    A mapping with a ``manifest`` object (the ``GET /capsules/{id}/manifest`` envelope) is unwrapped.
    """
    if isinstance(source, CapsuleManifestOut):
        return source.manifest.model_dump(mode="json")
    if isinstance(source, CapsuleManifest):
        return source.model_dump(mode="json")
    if isinstance(source, Mapping):
        inner = source.get("manifest")
        return dict(inner) if isinstance(inner, Mapping) else dict(source)
    if isinstance(source, (str, bytes)) and source.lstrip()[:1] in ("{", b"{"):
        return raw_manifest(_parse_manifest_json(source))
    return _read_manifest_file(Path(os.fsdecode(source)))


def manifest_hash(source: ManifestSource) -> str:
    """``sha256:<hex>`` over the canonical JSON of the manifest without ``signature`` (what is signed)."""
    raw = raw_manifest(source)
    return (
        "sha256:"
        + hashlib.sha256(canonical_json({k: v for k, v in raw.items() if k != "signature"}).encode("utf-8")).hexdigest()
    )


def _expected_hash(source: ManifestSource) -> str | None:
    if isinstance(source, CapsuleManifestOut):
        return source.manifest_hash
    if isinstance(source, Mapping) and isinstance(source.get("manifest"), Mapping):
        value = source.get("manifest_hash")
        return str(value) if value else None
    return None


def verify_capsule_signature(
    manifest: ManifestSource, key: KeySource, *, expected_manifest_hash: str | None = None
) -> SignatureCheck:
    """Verify a capsule manifest's Ed25519 signature against the deployment's published key, offline.

    ``expected_manifest_hash`` (e.g. ``CapsuleOut.manifest_hash``) and the hash carried by an API envelope
    must equal the recomputed hash, otherwise the result is ``hash_mismatch``. Returns a
    :class:`SignatureCheck`; raises ``ValidationFailedError`` for an unusable key or manifest and
    :class:`SignatureVerificationUnavailable` when Ed25519 is not available.
    """
    signing_key = load_signing_key(key)
    raw = raw_manifest(manifest)
    computed = manifest_hash(raw)
    claimed = [h for h in (expected_manifest_hash, _expected_hash(manifest)) if h]

    def result(reason: SignatureReason, message: str, key_id: str | None, signed: bool) -> SignatureCheck:
        return SignatureCheck(
            valid=reason == "verified",
            reason=reason,
            signed=signed,
            manifest_hash=computed,
            key_id=key_id,
            expected_key_id=signing_key.key_id,
            message=message,
        )

    signature = raw.get("signature")
    signed = isinstance(signature, Mapping) and bool(signature.get("value"))
    key_id = str(signature.get("key_id") or "") if isinstance(signature, Mapping) else None
    if any(h != computed for h in claimed):
        return result("hash_mismatch", "the manifest does not hash to the expected manifest hash", key_id, signed)
    if not isinstance(signature, Mapping) or not signed:
        return result("unsigned", "the manifest carries no signature", None, False)
    if key_id != signing_key.key_id:
        message = f"signed with {key_id or 'an unnamed key'}, not with {signing_key.key_id}"
        return result("key_mismatch", message, key_id, True)
    try:
        raw_signature = base64.b64decode(str(signature["value"]), validate=True)
    except (binascii.Error, ValueError):
        return result("bad_signature", "the signature is not valid base64", key_id, True)
    public_key = _load_public_key(signing_key.public_key_pem)
    from cryptography.exceptions import InvalidSignature

    try:
        public_key.verify(raw_signature, computed.encode("utf-8"))
    except InvalidSignature:
        return result("bad_signature", "the signature does not verify under the signing key", key_id, True)
    return result("verified", f"signature by {key_id} verified", key_id, True)


__all__ = [
    "MAX_MANIFEST_BYTES",
    "SignatureCheck",
    "SignatureVerificationUnavailable",
    "load_signing_key",
    "manifest_hash",
    "public_key_fingerprint",
    "raw_manifest",
    "verify_capsule_signature",
]
