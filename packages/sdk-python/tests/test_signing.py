# SPDX-License-Identifier: Apache-2.0
"""Offline capsule signature verification with the deployment's published signing key (TH-12, §11.2)."""

from __future__ import annotations

import base64
import hashlib
import json
import zipfile
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import httpx
import pytest
import respx

from bugclone_domain.canonical import canonical_json
from bugclone_domain.errors import ValidationFailedError
from bugclone_domain.models.api import CapsuleManifestOut, SigningKeyOut
from bugclone_domain.models.capsule import CapsuleManifest
from bugclone_sdk import BugCloneClient, BugCloneSyncClient
from bugclone_sdk.signing import load_signing_key, manifest_hash, verify_capsule_signature

capsule_signing = pytest.importorskip("bugclone_capsule.signing", reason="bugclone-capsule (the signer) not installed")
serialization = pytest.importorskip("cryptography.hazmat.primitives.serialization")

BASE = "http://127.0.0.1:7460"
API = BASE + "/api/v1"


def _manifest() -> CapsuleManifest:
    return CapsuleManifest(
        capsule_id="cap1",
        case_id="c1",
        run_id="r1",
        created_at=datetime(2026, 12, 20, tzinfo=UTC),
        tool_version="0.11.0",
        capsule_variant="SOURCE_REFERENCE",
        verdict="VERIFIED_REPRODUCTION",
        source={"kind": "git_revision", "commit": "abc1234"},
        runtime={},
        oracle_sha256="sha256:00",
        verification={"matched_replays": 3, "total_replays": 3, "negative_control": "PASS"},
        privacy={"gate": "PASSED"},
        files=[],
    )


def _key(public_pem: bytes) -> SigningKeyOut:
    fingerprint = capsule_signing.public_key_fingerprint(public_pem).split(":", 1)[1]
    return SigningKeyOut(
        key_id=f"sha256:{fingerprint}", public_key_pem=public_pem.decode("ascii"), fingerprint_sha256=fingerprint
    )


@pytest.fixture(scope="module")
def keypair() -> tuple[bytes, bytes]:
    return capsule_signing.generate_signing_keypair()  # type: ignore[no-any-return]


@pytest.fixture
def signed(keypair: tuple[bytes, bytes]) -> tuple[CapsuleManifest, SigningKeyOut]:
    private_pem, public_pem = keypair
    key = _key(public_pem)
    return capsule_signing.sign_manifest(_manifest(), private_pem, key.key_id), key


@pytest.mark.req("TH-12", "FR-36")
def test_signature_by_the_capsule_signer_verifies_offline(signed: tuple[CapsuleManifest, SigningKeyOut]) -> None:
    manifest, key = signed
    check = verify_capsule_signature(manifest, key, expected_manifest_hash=manifest.manifest_hash())
    assert check.valid and check.reason == "verified" and check.signed
    assert check.manifest_hash == manifest.manifest_hash() == manifest_hash(manifest.model_dump(mode="json"))
    assert check.key_id == key.key_id == check.expected_key_id
    as_json = json.dumps(manifest.model_dump(mode="json"))
    assert verify_capsule_signature(as_json, key.model_dump_json()).valid
    assert verify_capsule_signature(as_json.encode(), key.public_key_pem).valid
    envelope = CapsuleManifestOut(manifest_hash=manifest.manifest_hash(), manifest=manifest)
    assert verify_capsule_signature(envelope, key).valid


@pytest.mark.req("TH-12", "FR-36")
def test_bcz_and_capsule_folder_manifests_verify(signed: tuple[CapsuleManifest, SigningKeyOut], tmp_path: Path) -> None:
    manifest, key = signed
    text = json.dumps(manifest.model_dump(mode="json"), indent=2)
    bcz = tmp_path / "capsule.bcz"
    with zipfile.ZipFile(bcz, "w") as archive:
        archive.writestr("manifest.json", text)
    folder = tmp_path / "unpacked"
    folder.mkdir()
    (folder / "manifest.json").write_text(text, encoding="utf-8")
    assert verify_capsule_signature(bcz, key).valid
    assert verify_capsule_signature(folder, key).valid
    empty = tmp_path / "empty.bcz"
    with zipfile.ZipFile(empty, "w") as archive:
        archive.writestr("other.txt", "x")
    with pytest.raises(ValidationFailedError, match=r"manifest\.json"):
        verify_capsule_signature(empty, key)


@pytest.mark.req("TH-12")
def test_tampering_unsigned_and_foreign_keys_are_reported(
    signed: tuple[CapsuleManifest, SigningKeyOut], keypair: tuple[bytes, bytes]
) -> None:
    manifest, key = signed
    raw = manifest.model_dump(mode="json")
    tampered = {**raw, "verdict": "NOT_REPRODUCED"}
    check = verify_capsule_signature(tampered, key)
    assert not check.valid and check.reason == "bad_signature"
    unsigned = {k: v for k, v in raw.items() if k != "signature"}
    check = verify_capsule_signature(unsigned, key)
    assert (check.valid, check.reason, check.signed, check.key_id) == (False, "unsigned", False, None)
    _, other_public = capsule_signing.generate_signing_keypair()
    check = verify_capsule_signature(raw, _key(other_public))
    assert not check.valid and check.reason == "key_mismatch" and check.key_id == key.key_id
    check = verify_capsule_signature(raw, key, expected_manifest_hash="sha256:" + "0" * 64)
    assert not check.valid and check.reason == "hash_mismatch"
    garbage = {**raw, "signature": {"key_id": key.key_id, "value": "not base64!"}}
    assert verify_capsule_signature(garbage, key).reason == "bad_signature"


@pytest.mark.req("TH-12")
def test_manifest_fields_unknown_to_this_client_are_hashed_as_received(keypair: tuple[bytes, bytes]) -> None:
    """A newer signer may add manifest fields; the raw JSON is hashed, so the signature still verifies."""
    private_pem, public_pem = keypair
    key = _key(public_pem)
    raw: dict[str, Any] = {**_manifest().model_dump(mode="json", exclude={"signature"}), "later_field": {"x": 1.5}}
    digest = "sha256:" + hashlib.sha256(canonical_json(raw).encode("utf-8")).hexdigest()
    private = serialization.load_pem_private_key(private_pem, password=None)
    raw["signature"] = {"key_id": key.key_id, "value": base64.b64encode(private.sign(digest.encode())).decode()}
    check = verify_capsule_signature(json.dumps(raw), key)
    assert check.valid and check.manifest_hash == digest


@pytest.mark.req("TH-12")
def test_signing_key_must_match_its_fingerprint(keypair: tuple[bytes, bytes]) -> None:
    _, public_pem = keypair
    key = _key(public_pem)
    assert load_signing_key(key.public_key_pem).key_id == key.key_id
    forged = {**key.model_dump(), "fingerprint_sha256": "0" * 64, "key_id": "sha256:" + "0" * 64}
    with pytest.raises(ValidationFailedError, match="fingerprint"):
        load_signing_key(forged)
    with pytest.raises(ValidationFailedError):
        load_signing_key("-----BEGIN PUBLIC KEY-----\nnot a key\n-----END PUBLIC KEY-----\n")


@pytest.mark.req("TH-12", "FR-40")
async def test_client_verifies_the_stored_manifest_with_the_published_key(
    client: BugCloneClient, payloads: Any, signed: tuple[CapsuleManifest, SigningKeyOut]
) -> None:
    manifest, key = signed
    digest = manifest.manifest_hash()
    envelope = {"manifest_hash": digest, "manifest": manifest.model_dump(mode="json")}
    with respx.mock:
        respx.get(f"{API}/capsules/cap1").mock(
            return_value=httpx.Response(200, json={**payloads.capsule, "manifest_hash": digest})
        )
        respx.get(f"{API}/capsules/cap1/manifest").mock(return_value=httpx.Response(200, json=envelope))
        key_route = respx.get(f"{API}/capsules/signing-key").mock(
            return_value=httpx.Response(200, json=key.model_dump(mode="json"))
        )
        check = await client.verify_capsule_signature("cap1")
        pinned = await client.verify_capsule_signature("cap1", key=key)
    assert check.valid and pinned.valid and key_route.call_count == 1
    with respx.mock:
        respx.get(f"{API}/capsules/cap1").mock(return_value=httpx.Response(200, json=payloads.capsule))
        respx.get(f"{API}/capsules/cap1/manifest").mock(return_value=httpx.Response(200, json=envelope))
        mismatch = await client.verify_capsule_signature("cap1", key=key)
    assert mismatch.reason == "hash_mismatch"


@pytest.mark.req("TH-12", "FR-40")
def test_sync_client_fetches_the_signing_key(payloads: Any) -> None:
    with respx.mock, BugCloneSyncClient(BASE, "t") as client:
        respx.get(f"{API}/capsules/signing-key").mock(return_value=httpx.Response(200, json=payloads.signing_key))
        key = client.get_signing_key()
    assert key.key_id == "sha256:" + "ab" * 32 and key.algorithm == "ed25519"
