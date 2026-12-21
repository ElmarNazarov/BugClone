# SPDX-License-Identifier: Apache-2.0
from __future__ import annotations

import hashlib
import json
import stat
import warnings
import zipfile
from pathlib import Path

import pytest

from bugclone_capsule import CapsuleLimits, inspect_capsule, verify_capsule
from bugclone_capsule._serialize import json_bytes, render_checksums


def _entries(bcz: Path) -> dict[str, bytes]:
    with zipfile.ZipFile(bcz) as zf:
        return {i.filename: zf.read(i) for i in zf.infolist()}


def _write_zip(dst: Path, entries: dict[str, bytes] | list[tuple[str, bytes]]) -> Path:
    items = entries.items() if isinstance(entries, dict) else entries
    with zipfile.ZipFile(dst, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        for name, data in items:
            zf.writestr(name, data)
    return dst


def _codes(report) -> set[str]:  # type: ignore[no-untyped-def]
    return {i.code for i in report.issues if i.severity == "error"}


def _rehash(entries: dict[str, bytes]) -> dict[str, bytes]:
    """Recompute manifest file hashes and checksums (a 'consistent' tamper without signature)."""
    manifest = json.loads(entries["manifest.json"])
    for f in manifest["files"]:
        data = entries[f["path"]]
        f["sha256"] = hashlib.sha256(data).hexdigest()
        f["bytes"] = len(data)
    entries["manifest.json"] = json_bytes(manifest)
    sums = {f["path"]: f["sha256"] for f in manifest["files"]}
    sums["manifest.json"] = hashlib.sha256(entries["manifest.json"]).hexdigest()
    entries["checksums.sha256"] = render_checksums(sums)
    return entries


@pytest.mark.req("T-16", "FR-36")
def test_inspect_valid_bcz_summary(capsule_bcz: Path) -> None:
    report = inspect_capsule(capsule_bcz)
    assert report.valid, report.issues
    assert report.format == "bcz"
    assert report.capsule_id == "cap-0001" and report.verdict == "VERIFIED_REPRODUCTION"
    assert report.archive_sha256 == hashlib.sha256(capsule_bcz.read_bytes()).hexdigest()
    assert report.manifest_hash and report.manifest_hash.startswith("sha256:")
    assert "tests/test_api.py" in report.executable_files
    assert all(f.status == "ok" for f in report.files)
    summary = report.summary()
    json.dumps(summary)
    assert summary["verification"] == {"matched_replays": 3, "negative_control": "PASS", "total_replays": 3}
    assert summary["entrypoints"]["replay"].startswith("bugclone replay")


@pytest.mark.req("T-16")
def test_inspect_directory_capsule(capsule_dir: Path) -> None:
    report = inspect_capsule(capsule_dir)
    assert report.valid, report.issues
    assert report.format == "directory" and report.archive_sha256 is None


@pytest.mark.req("T-16", "TH-12")
def test_tampered_file_content_detected(tmp_path: Path, capsule_bcz: Path) -> None:
    entries = _entries(capsule_bcz)
    entries["fixtures/synthetic-data.sql"] = b"DROP TABLE orders;\n"
    report = inspect_capsule(_write_zip(tmp_path / "t.bcz", entries))
    assert not report.valid
    assert {"SIZE_MISMATCH", "CHECKSUM_MISMATCH"} <= _codes(report) or "HASH_MISMATCH" in _codes(report)


@pytest.mark.req("T-16", "TH-12")
def test_tampered_manifest_detected_by_checksums(tmp_path: Path, capsule_bcz: Path) -> None:
    entries = _entries(capsule_bcz)
    manifest = json.loads(entries["manifest.json"])
    manifest["verdict"] = "FLAKY"
    entries["manifest.json"] = json_bytes(manifest)
    report = inspect_capsule(_write_zip(tmp_path / "t.bcz", entries))
    assert "CHECKSUM_MISMATCH" in _codes(report)


@pytest.mark.req("T-16", "TH-12")
def test_consistent_retamper_changes_manifest_hash(tmp_path: Path, capsule_bcz: Path) -> None:
    original = inspect_capsule(capsule_bcz).manifest_hash
    entries = _entries(capsule_bcz)
    entries["fixtures/synthetic-data.sql"] = b"INSERT INTO orders VALUES (1, 15, 999);\n"
    forged = _write_zip(tmp_path / "forged.bcz", _rehash(entries))
    report = inspect_capsule(forged)
    assert report.valid  # internally consistent ...
    assert report.manifest_hash != original  # ... but the manifest hash no longer matches the recorded one
    pinned = verify_capsule(forged, expected_manifest_hash=original)
    assert not pinned.valid and "MANIFEST_HASH_MISMATCH" in _codes(pinned)
    assert verify_capsule(capsule_bcz, expected_manifest_hash=original.removeprefix("sha256:")).valid


@pytest.mark.req("T-16")
def test_unlisted_and_missing_files_detected(tmp_path: Path, capsule_bcz: Path) -> None:
    entries = _entries(capsule_bcz)
    entries["tests/extra.py"] = b"import os\n"
    report = inspect_capsule(_write_zip(tmp_path / "extra.bcz", entries))
    assert "UNLISTED_FILE" in _codes(report)

    entries = _entries(capsule_bcz)
    del entries["fixtures/schema.sql"]
    report = inspect_capsule(_write_zip(tmp_path / "missing.bcz", entries))
    assert {"MISSING_FILE", "CHECKSUM_MISMATCH"} & _codes(report)
    assert "MISSING_FILE" in _codes(report)


@pytest.mark.req("T-02", "T-16", "TH-06")
@pytest.mark.parametrize(
    "name",
    ["../evil.sh", "tests/../../evil", "/etc/passwd", "C:/Windows/evil", "tests\\..\\evil", "tests/NUL", "bin/run.sh"],
)
def test_unsafe_entry_names_rejected(tmp_path: Path, capsule_bcz: Path, name: str) -> None:
    entries = [*list(_entries(capsule_bcz).items()), (name, b"x")]
    report = inspect_capsule(_write_zip(tmp_path / "bad.bcz", entries))
    assert not report.valid
    assert "UNSAFE_PATH" in _codes(report)


@pytest.mark.req("T-16", "TH-06")
def test_symlink_entry_rejected(tmp_path: Path, capsule_bcz: Path) -> None:
    dst = tmp_path / "link.bcz"
    with zipfile.ZipFile(dst, "w") as zf:
        for name, data in _entries(capsule_bcz).items():
            zf.writestr(name, data)
        info = zipfile.ZipInfo("tests/link")
        info.create_system = 3
        info.external_attr = (stat.S_IFLNK | 0o777) << 16
        zf.writestr(info, "/etc/passwd")
    report = inspect_capsule(dst)
    assert "SPECIAL_ENTRY" in _codes(report)


@pytest.mark.req("T-16", "TH-06")
def test_duplicate_entries_rejected(tmp_path: Path, capsule_bcz: Path) -> None:
    entries = list(_entries(capsule_bcz).items())
    report = inspect_capsule(_write_zip(tmp_path / "case.bcz", [*entries, ("tests/TEST_API.py", b"x")]))
    assert "DUPLICATE_ENTRY" in _codes(report)
    with warnings.catch_warnings():
        warnings.simplefilter("ignore")
        report = inspect_capsule(_write_zip(tmp_path / "dup.bcz", [*entries, ("tests/test_api.py", b"evil")]))
    assert "DUPLICATE_ENTRY" in _codes(report)


@pytest.mark.req("T-02", "TH-06", "NFR-08")
def test_zip_bomb_ratio_and_size_limits(tmp_path: Path, capsule_bcz: Path) -> None:
    entries = _entries(capsule_bcz)
    entries["evidence/zeros.json"] = b"0" * (2 * 1024 * 1024)
    bomb = _write_zip(tmp_path / "bomb.bcz", entries)
    report = inspect_capsule(bomb, limits=CapsuleLimits(max_ratio=50.0, ratio_min_bytes=1024))
    assert "SUSPICIOUS_RATIO" in _codes(report)
    report = inspect_capsule(bomb, limits=CapsuleLimits(max_file_bytes=1024 * 1024))
    assert "ENTRY_TOO_LARGE" in _codes(report)
    report = inspect_capsule(bomb, limits=CapsuleLimits(max_total_bytes=1024 * 1024, max_ratio=1e9))
    assert "ARCHIVE_TOO_LARGE" in _codes(report)
    report = inspect_capsule(bomb, limits=CapsuleLimits(max_entries=3))
    assert "TOO_MANY_ENTRIES" in _codes(report)


@pytest.mark.req("TH-06")
def test_encrypted_entry_rejected(tmp_path: Path, capsule_bcz: Path) -> None:
    dst = tmp_path / "enc.bcz"
    with zipfile.ZipFile(dst, "w") as zf:
        for name, data in _entries(capsule_bcz).items():
            zf.writestr(name, data)
        zf.writestr("evidence/secret.json", b"{}")
        zf.filelist[-1].flag_bits |= 0x1  # central directory marks the entry as encrypted
    report = inspect_capsule(dst)
    assert "ENCRYPTED_ENTRY" in _codes(report)


@pytest.mark.req("T-16")
def test_not_a_zip_and_missing_file(tmp_path: Path) -> None:
    junk = tmp_path / "junk.bcz"
    junk.write_bytes(b"definitely not a zip")
    assert "NOT_A_CAPSULE" in _codes(inspect_capsule(junk))
    assert "NOT_FOUND" in _codes(inspect_capsule(tmp_path / "absent.bcz"))
    empty = _write_zip(tmp_path / "empty.bcz", {"README.md": b"hi"})
    assert "MISSING_MANIFEST" in _codes(inspect_capsule(empty))


@pytest.mark.req("T-16", "NFR-21")
def test_unsupported_schema_version(tmp_path: Path, capsule_bcz: Path) -> None:
    entries = _entries(capsule_bcz)
    manifest = json.loads(entries["manifest.json"])
    manifest["schema_version"] = "bugclone.capsule.v9"
    entries["manifest.json"] = json_bytes(manifest)
    report = inspect_capsule(_write_zip(tmp_path / "v9.bcz", entries))
    assert "UNSUPPORTED_SCHEMA_VERSION" in _codes(report)


@pytest.mark.req("T-16", "TH-17")
def test_inconsistent_verdict_claims_flagged(tmp_path: Path, capsule_bcz: Path) -> None:
    entries = _entries(capsule_bcz)
    manifest = json.loads(entries["manifest.json"])
    manifest["verification"]["negative_control"] = "FAIL"
    entries["manifest.json"] = json_bytes(manifest)
    report = inspect_capsule(_write_zip(tmp_path / "claims.bcz", _rehash(entries)))
    assert "INCONSISTENT_CLAIMS" in _codes(report)


@pytest.mark.req("T-16", "FR-11")
def test_dangerous_launch_template_flagged(tmp_path: Path, capsule_bcz: Path) -> None:
    entries = _entries(capsule_bcz)
    entries["app/launch-template.yaml"] = b"services:\n  - name: api\n    privileged: true\n    network_mode: host\n"
    report = inspect_capsule(_write_zip(tmp_path / "priv.bcz", _rehash(entries)))
    assert "UNSAFE_LAUNCH_TEMPLATE" in _codes(report)
    locations = " ".join(i.message for i in report.issues)
    assert "/services/0/privileged" in locations and "/services/0/network_mode" in locations


@pytest.mark.req("T-16", "FR-21")
def test_oracle_swap_detected_even_with_consistent_hashes(tmp_path: Path, capsule_bcz: Path) -> None:
    entries = _entries(capsule_bcz)
    entries["tests/oracle.yaml"] = entries["tests/oracle.yaml"].replace(b"shipped > ordered", b"shipped < ordered")
    report = inspect_capsule(_write_zip(tmp_path / "oracle.bcz", _rehash(entries)))
    assert "ORACLE_HASH_MISMATCH" in _codes(report)


@pytest.mark.req("TH-06")
def test_yaml_alias_bombs_rejected(tmp_path: Path, capsule_bcz: Path) -> None:
    entries = _entries(capsule_bcz)
    entries["tests/oracle.yaml"] = b"a: &a [x, x]\nb: &b [*a, *a]\nc: [*b, *b]\n"
    report = inspect_capsule(_write_zip(tmp_path / "alias.bcz", _rehash(entries)))
    assert "ORACLE_INVALID" in _codes(report)


@pytest.mark.req("T-24", "T-29", "FR-17")
def test_source_lock_mismatch_detected(tmp_path: Path, capsule_bcz: Path) -> None:
    entries = _entries(capsule_bcz)
    lock = json.loads(entries["app/source.lock.json"])
    lock["commit"] = "f" * 40
    entries["app/source.lock.json"] = json_bytes(lock)
    report = inspect_capsule(_write_zip(tmp_path / "lock.bcz", _rehash(entries)))
    assert "SOURCE_LOCK_MISMATCH" in _codes(report)


@pytest.mark.req("T-32")
def test_variant_contradiction_flagged(tmp_path: Path, capsule_bcz: Path) -> None:
    entries = _entries(capsule_bcz)
    manifest = json.loads(entries["manifest.json"])
    manifest["capsule_variant"] = "SOURCE_INCLUDED"
    entries["manifest.json"] = json_bytes(manifest)
    report = inspect_capsule(_write_zip(tmp_path / "variant.bcz", _rehash(entries)))
    assert {"VARIANT_MISMATCH", "MISSING_SOURCE_ARCHIVE"} <= _codes(report)


@pytest.mark.req("NFR-10")
def test_payload_cap_flagged_on_inspection(capsule_bcz: Path) -> None:
    report = inspect_capsule(capsule_bcz, limits=CapsuleLimits(max_payload_bytes=100))
    assert "PAYLOAD_TOO_LARGE" in _codes(report)


@pytest.mark.req("T-16")
def test_directory_symlink_rejected(tmp_path: Path, capsule_dir: Path) -> None:
    target = tmp_path / "outside.txt"
    target.write_text("secret")
    link = capsule_dir / "evidence" / "link.json"
    try:
        link.symlink_to(target)
    except OSError:
        pytest.skip("symlink creation not permitted on this host")
    report = inspect_capsule(capsule_dir)
    assert "SPECIAL_ENTRY" in _codes(report)


@pytest.mark.req("T-16")
def test_issue_messages_never_contain_file_contents(tmp_path: Path, capsule_bcz: Path) -> None:
    secret = b"bcx_canary_0123456789abcdef"
    entries = _entries(capsule_bcz)
    entries["fixtures/synthetic-data.sql"] = secret
    report = inspect_capsule(_write_zip(tmp_path / "secret.bcz", entries))
    assert secret.decode() not in report.model_dump_json()
