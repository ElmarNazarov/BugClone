# SPDX-License-Identifier: Apache-2.0
"""Capsule signing key of this BugClone home (Ed25519, PKCS#8 PEM, mode 0600).

``{BUGCLONE_HOME}/keys/capsule-ed25519.pem`` (override: ``BUGCLONE_CAPSULE_SIGNING_KEY_FILE``) is
created on first use; the public half is written next to it as ``*.pub.pem`` so replays on this
host can require a valid signature. The private key is never logged or copied into capsules.
"""

from __future__ import annotations

import os
from pathlib import Path

from cryptography.hazmat.primitives import serialization

from bugclone_capsule import CapsuleSigningKey, generate_signing_keypair, public_key_fingerprint
from bugclone_capsule.signing import load_private_key

ENV_KEY_FILE = "BUGCLONE_CAPSULE_SIGNING_KEY_FILE"


def key_path(home: Path) -> Path:
    explicit = os.environ.get(ENV_KEY_FILE)
    return Path(explicit) if explicit else home / "keys" / "capsule-ed25519.pem"


def public_key_path(home: Path) -> Path:
    path = key_path(home)
    return path.with_name(path.stem + ".pub.pem")


def _write_private(path: Path, data: bytes) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".tmp")
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "wb") as handle:
        handle.write(data)
    os.replace(tmp, path)
    try:
        os.chmod(path, 0o600)
    except OSError:  # pragma: no cover - best effort on platforms without POSIX modes
        pass


def signing_key(home: Path) -> CapsuleSigningKey:
    path = key_path(home)
    if not path.is_file():
        private_pem, public_pem = generate_signing_keypair()
        _write_private(path, private_pem)
        public_key_path(home).write_bytes(public_pem)
    private_pem = path.read_bytes()
    public_pem = (
        load_private_key(private_pem)
        .public_key()
        .public_bytes(encoding=serialization.Encoding.PEM, format=serialization.PublicFormat.SubjectPublicKeyInfo)
    )
    pub_path = public_key_path(home)
    if not pub_path.is_file():
        pub_path.write_bytes(public_pem)
    return CapsuleSigningKey(private_key_pem=private_pem, key_id=public_key_fingerprint(public_pem))


def public_key(home: Path) -> bytes | None:
    path = public_key_path(home)
    return path.read_bytes() if path.is_file() else None
