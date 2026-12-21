# SPDX-License-Identifier: Apache-2.0
from __future__ import annotations

import hashlib
import json
import stat
import sys
import zipfile
from pathlib import Path
from typing import Any

import pytest
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import ec

from bugclone_capsule import (
    CapsuleSigningKey,
    build_capsule,
    extract_capsule,
    generate_signing_keypair,
    inspect_capsule,
    public_key_fingerprint,
    read_manifest_file,
    sign_capsule_dir,
    sign_manifest,
    verify_capsule,
    verify_signature,
    write_bcz,
)
from bugclone_capsule._serialize import json_bytes, render_checksums
from bugclone_domain.errors import ConflictError, IntegrityError, ValidationFailedError


def _codes(report: Any) -> set[str]:
    return {i.code for i in report.issues if i.severity == "error"}


@pytest.fixture(scope="module")
def keypair() -> tuple[bytes, bytes]:
    return generate_signing_keypair()


@pytest.mark.req("TH-12", "FR-36")
def test_signed_capsule_verifies_with_public_key(tmp_path: Path, make_capsule_inputs: Any, keypair: Any) -> None:
    private, public = keypair
    key_id = public_key_fingerprint(public)
    manifest = build_capsule(
        out_dir=tmp_path / "c",
        inputs=make_capsule_inputs(),
        signing=CapsuleSigningKey(private_key_pem=private, key_id=key_id),
    )
    assert manifest.signature is not None and manifest.signature.key_id == key_id
    assert verify_signature(manifest, public)
    bcz = tmp_path / "c.bcz"
    write_bcz(tmp_path / "c", bcz)
    report = verify_capsule(bcz, public_key_pem=public, require_signature=True)
    assert report.valid, report.issues
    assert report.signed and report.signature_verified is True


@pytest.mark.req("TH-12")
def test_signature_excluded_from_manifest_hash(capsule_dir: Path, keypair: Any) -> None:
    private, _ = keypair
    unsigned = read_manifest_file(capsule_dir)
    signed = sign_manifest(unsigned, private, "team-key")
    assert signed.manifest_hash() == unsigned.manifest_hash()


@pytest.mark.req("TH-12", "T-16")
def test_wrong_key_and_forged_manifest_fail_signature(tmp_path: Path, make_capsule_inputs: Any, keypair: Any) -> None:
    private, public = keypair
    build_capsule(
        out_dir=tmp_path / "c",
        inputs=make_capsule_inputs(),
        signing=CapsuleSigningKey(private_key_pem=private, key_id="k"),
    )
    bcz = tmp_path / "c.bcz"
    write_bcz(tmp_path / "c", bcz)
    _, other_public = generate_signing_keypair()
    report = verify_capsule(bcz, public_key_pem=other_public)
    assert not report.valid and "SIGNATURE_INVALID" in _codes(report)

    # Forge: change the verdict claim, then re-hash consistently; the signature must no longer verify.
    with zipfile.ZipFile(bcz) as zf:
        entries = {i.filename: zf.read(i) for i in zf.infolist()}
    manifest = json.loads(entries["manifest.json"])
    manifest["seed"] = 7
    entries["manifest.json"] = json_bytes(manifest)
    sums = {f["path"]: f["sha256"] for f in manifest["files"]}
    sums["manifest.json"] = hashlib.sha256(entries["manifest.json"]).hexdigest()
    entries["checksums.sha256"] = render_checksums(sums)
    forged = tmp_path / "forged.bcz"
    with zipfile.ZipFile(forged, "w") as zf:
        for name, data in entries.items():
            zf.writestr(name, data)
    assert inspect_capsule(forged).valid
    report = verify_capsule(forged, public_key_pem=public)
    assert not report.valid and "SIGNATURE_INVALID" in _codes(report)


@pytest.mark.req("TH-12")
def test_require_signature_on_unsigned_capsule(capsule_bcz: Path, keypair: Any) -> None:
    _, public = keypair
    assert "SIGNATURE_MISSING" in _codes(verify_capsule(capsule_bcz, require_signature=True))
    assert "SIGNATURE_MISSING" in _codes(verify_capsule(capsule_bcz, public_key_pem=public))
    plain = verify_capsule(capsule_bcz)
    assert plain.valid and plain.signature_verified is None


@pytest.mark.req("TH-12")
def test_sign_capsule_dir_in_place(capsule_dir: Path, keypair: Any) -> None:
    private, public = keypair
    before = inspect_capsule(capsule_dir).manifest_hash
    signed = sign_capsule_dir(capsule_dir, private, "team")
    after = verify_capsule(capsule_dir, public_key_pem=public)
    assert after.valid, after.issues
    assert after.manifest_hash == before == signed.manifest_hash()


@pytest.mark.req("TH-12")
def test_non_ed25519_keys_rejected(capsule_dir: Path) -> None:
    ec_key = ec.generate_private_key(ec.SECP256R1())
    pem = ec_key.private_bytes(
        serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8, serialization.NoEncryption()
    )
    with pytest.raises(ValidationFailedError):
        sign_manifest(read_manifest_file(capsule_dir), pem, "k")
    with pytest.raises(ValidationFailedError):
        sign_manifest(read_manifest_file(capsule_dir), b"not a key", "k")


@pytest.mark.req("TH-06", "FR-36")
def test_extract_valid_capsule(tmp_path: Path, capsule_bcz: Path, capsule_dir: Path) -> None:
    dest = extract_capsule(capsule_bcz, tmp_path / "out")
    for path in capsule_dir.rglob("*"):
        if path.is_file():
            rel = path.relative_to(capsule_dir)
            assert (dest / rel).read_bytes() == path.read_bytes()
    assert inspect_capsule(dest).valid


@pytest.mark.req("TH-06", "FR-36")
@pytest.mark.skipif(sys.platform == "win32", reason="POSIX permission bits are not modelled by Windows ACLs")
def test_extracted_capsule_files_are_private_to_the_owner(tmp_path: Path, capsule_bcz: Path) -> None:
    dest = extract_capsule(capsule_bcz, tmp_path / "out")
    files = [p for p in dest.rglob("*") if p.is_file()]
    assert files
    for path in files:
        assert stat.S_IMODE(path.stat().st_mode) == 0o600, path.relative_to(dest).as_posix()


@pytest.mark.req("T-16", "T-02", "TH-06")
def test_extract_refuses_tampered_or_traversing_archive(tmp_path: Path, capsule_bcz: Path) -> None:
    with zipfile.ZipFile(capsule_bcz) as zf:
        entries = {i.filename: zf.read(i) for i in zf.infolist()}
    evil = tmp_path / "evil.bcz"
    with zipfile.ZipFile(evil, "w") as zf:
        for name, data in entries.items():
            zf.writestr(name, data)
        zf.writestr("../../escaped.txt", b"pwned")
    dest = tmp_path / "out"
    with pytest.raises(IntegrityError) as exc:
        extract_capsule(evil, dest)
    assert "UNSAFE_PATH" in exc.value.details["issues"]
    assert not dest.exists()
    assert not (tmp_path / "escaped.txt").exists() and not (tmp_path.parent / "escaped.txt").exists()

    entries["fixtures/schema.sql"] = b"DROP SCHEMA public CASCADE;"
    tampered = tmp_path / "tampered.bcz"
    with zipfile.ZipFile(tampered, "w") as zf:
        for name, data in entries.items():
            zf.writestr(name, data)
    with pytest.raises(IntegrityError):
        extract_capsule(tampered, dest)
    assert not dest.exists()


@pytest.mark.req("TH-06")
def test_extract_destination_rules(tmp_path: Path, capsule_bcz: Path, capsule_dir: Path) -> None:
    busy = tmp_path / "busy"
    busy.mkdir()
    (busy / "keep.txt").write_text("x")
    with pytest.raises(ConflictError):
        extract_capsule(capsule_bcz, busy)
    assert (busy / "keep.txt").exists()
    with pytest.raises(ValidationFailedError):
        extract_capsule(capsule_dir, tmp_path / "x")
    empty = tmp_path / "empty"
    empty.mkdir()
    assert extract_capsule(capsule_bcz, empty) == empty.resolve()


@pytest.mark.req("TH-06")
def test_write_bcz_refuses_non_capsule_dirs(tmp_path: Path) -> None:
    (tmp_path / "plain").mkdir()
    (tmp_path / "plain" / "README.md").write_text("x")
    with pytest.raises(ValidationFailedError):
        write_bcz(tmp_path / "plain", tmp_path / "plain.bcz")
    assert not (tmp_path / "plain.bcz").exists()
