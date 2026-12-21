# SPDX-License-Identifier: Apache-2.0
from __future__ import annotations

import io
import stat
import sys
import tarfile
import zipfile
from pathlib import Path

import pytest
from hypothesis import given, settings
from hypothesis import strategies as st

from bugclone_domain.models.policy import UploadLimits
from bugclone_media import UnsafeArchiveError, inspect_tar, inspect_zip, safe_extract_zip
from bugclone_media.archive import normalize_member_name

LIMITS = UploadLimits()


def make_zip(path: Path, entries: dict[str, bytes], *, method: int = zipfile.ZIP_DEFLATED) -> Path:
    with zipfile.ZipFile(path, "w", method) as zf:
        for name, data in entries.items():
            zf.writestr(name, data)
    return path


@pytest.mark.req("T-02", "TH-06")
def test_extracts_regular_archive(tmp_path: Path) -> None:
    archive = make_zip(tmp_path / "ok.zip", {"a.txt": b"alpha", "dir/b.json": b"{}", "dir/sub/": b""})
    files = safe_extract_zip(archive, tmp_path / "out", limits=LIMITS)
    assert files == ["a.txt", "dir/b.json"]
    assert (tmp_path / "out" / "dir" / "b.json").read_bytes() == b"{}"
    assert (tmp_path / "out" / "dir" / "sub").is_dir()


@pytest.mark.req("T-02", "TH-06")
@pytest.mark.skipif(sys.platform == "win32", reason="POSIX permission bits are not modelled by Windows ACLs")
def test_extracted_files_are_private_to_the_owner(tmp_path: Path) -> None:
    archive = make_zip(tmp_path / "ok.zip", {"a.txt": b"alpha", "dir/b.json": b"{}"})
    safe_extract_zip(archive, tmp_path / "out", limits=LIMITS)
    for rel in ("a.txt", "dir/b.json"):
        assert stat.S_IMODE((tmp_path / "out" / rel).stat().st_mode) == 0o600, rel


@pytest.mark.req("T-02", "TH-06")
@pytest.mark.parametrize(
    ("name", "code"),
    [
        ("../evil.txt", "path_traversal"),
        ("ok/../../evil.txt", "path_traversal"),
        ("..\\evil.txt", "path_traversal"),
        ("/etc/passwd", "absolute_path"),
        ("C:/Windows/evil.dll", "absolute_path"),
        ("\\\\server\\share\\x", "absolute_path"),
        ("dir/CON.txt", "invalid_name"),
        ("file.txt:ads", "invalid_name"),
        ("trailing. ", "invalid_name"),
    ],
)
def test_rejects_dangerous_names_without_writing(tmp_path: Path, name: str, code: str) -> None:
    archive = make_zip(tmp_path / "bad.zip", {"fine.txt": b"x", name: b"payload"})
    with pytest.raises(UnsafeArchiveError) as info:
        safe_extract_zip(archive, tmp_path / "out", limits=LIMITS)
    assert info.value.reason_code == code
    assert not (tmp_path / "out").exists()
    assert not (tmp_path / "evil.txt").exists()


@pytest.mark.req("T-02", "TH-06")
def test_rejects_symlinks_and_special_entries(tmp_path: Path) -> None:
    for mode, code in ((stat.S_IFLNK | 0o777, "symlink_entry"), (stat.S_IFCHR | 0o600, "special_entry")):
        path = tmp_path / f"{code}.zip"
        with zipfile.ZipFile(path, "w") as zf:
            info = zipfile.ZipInfo("link")
            info.create_system = 3
            info.external_attr = mode << 16
            zf.writestr(info, "/etc/passwd")
        with pytest.raises(UnsafeArchiveError) as raised:
            safe_extract_zip(path, tmp_path / f"out-{code}", limits=LIMITS)
        assert raised.value.reason_code == code


@pytest.mark.req("TH-06", "NFR-08")
def test_ratio_bomb_and_entry_limits(tmp_path: Path) -> None:
    bomb = make_zip(tmp_path / "bomb.zip", {"zeros.bin": b"\x00" * (8 * 1024 * 1024)})
    with pytest.raises(UnsafeArchiveError) as info:
        safe_extract_zip(bomb, tmp_path / "out", limits=LIMITS)
    assert info.value.reason_code == "compression_ratio_exceeded"
    many = make_zip(tmp_path / "many.zip", {f"f{i}.txt": b"x" for i in range(11)})
    with pytest.raises(UnsafeArchiveError) as info:
        safe_extract_zip(many, tmp_path / "out2", limits=UploadLimits(max_archive_entries=10))
    assert info.value.reason_code == "too_many_entries"
    big = make_zip(tmp_path / "big.zip", {"a.bin": bytes(range(256)) * 4096 * 2}, method=zipfile.ZIP_STORED)
    with pytest.raises(UnsafeArchiveError) as info:
        safe_extract_zip(big, tmp_path / "out3", limits=UploadLimits(max_archive_expanded_mib=1))
    assert info.value.reason_code == "expanded_size_exceeded"


@pytest.mark.req("TH-06", "T-02")
def test_lying_size_header_detected_while_streaming(tmp_path: Path) -> None:
    archive = make_zip(tmp_path / "lie.zip", {"data.txt": b"A" * 5000}, method=zipfile.ZIP_STORED)
    raw = bytearray(archive.read_bytes())
    # Shrink the declared uncompressed size in both the local header (offset 22) and central directory.
    raw[22:26] = (100).to_bytes(4, "little")
    central = raw.rfind(b"PK\x01\x02")
    raw[central + 24 : central + 28] = (100).to_bytes(4, "little")
    archive.write_bytes(bytes(raw))
    with pytest.raises(UnsafeArchiveError) as info:
        safe_extract_zip(archive, tmp_path / "out", limits=LIMITS)
    assert info.value.reason_code in ("size_mismatch", "corrupt_archive")
    assert not (tmp_path / "out").exists()


@pytest.mark.req("T-02", "TH-06")
def test_truncated_and_corrupt_zip(tmp_path: Path) -> None:
    archive = make_zip(tmp_path / "ok.zip", {"a.txt": b"hello" * 100})
    truncated = tmp_path / "cut.zip"
    truncated.write_bytes(archive.read_bytes()[:40])
    with pytest.raises(UnsafeArchiveError) as info:
        safe_extract_zip(truncated, tmp_path / "out", limits=LIMITS)
    assert info.value.reason_code == "corrupt_archive"
    raw = bytearray(archive.read_bytes())
    raw[40] ^= 0xFF  # flip a byte of the deflate stream -> CRC/decompression failure
    corrupt = tmp_path / "corrupt.zip"
    corrupt.write_bytes(bytes(raw))
    with pytest.raises(UnsafeArchiveError) as info:
        safe_extract_zip(corrupt, tmp_path / "out2", limits=LIMITS)
    assert info.value.reason_code == "corrupt_archive"
    assert not (tmp_path / "out2").exists()


@pytest.mark.req("TH-06", "TH-05")
def test_nested_archives_and_duplicates(tmp_path: Path) -> None:
    inner = io.BytesIO()
    with zipfile.ZipFile(inner, "w") as zf:
        zf.writestr("x.txt", "x")
    by_name = make_zip(tmp_path / "nested.zip", {"inner.zip": inner.getvalue()})
    with pytest.raises(UnsafeArchiveError) as info:
        safe_extract_zip(by_name, tmp_path / "o1", limits=LIMITS)
    assert info.value.reason_code == "nested_archive"
    by_content = make_zip(tmp_path / "nested2.zip", {"data.bin": inner.getvalue()})
    with pytest.raises(UnsafeArchiveError) as info:
        safe_extract_zip(by_content, tmp_path / "o2", limits=LIMITS)
    assert info.value.reason_code == "nested_archive"
    assert safe_extract_zip(by_name, tmp_path / "o3", limits=LIMITS, allow_nested=True) == ["inner.zip"]
    dupes = make_zip(tmp_path / "dupes.zip", {"Readme.txt": b"a", "README.TXT": b"b"})
    with pytest.raises(UnsafeArchiveError) as info:
        safe_extract_zip(dupes, tmp_path / "o4", limits=LIMITS)
    assert info.value.reason_code == "duplicate_entry"


@pytest.mark.req("TH-06")
def test_encrypted_entries_and_destination_rules(tmp_path: Path) -> None:
    archive = make_zip(tmp_path / "enc.zip", {"a.txt": b"secret"})
    raw = bytearray(archive.read_bytes())
    raw[6] |= 0x1
    central = raw.rfind(b"PK\x01\x02")
    raw[central + 8] |= 0x1
    archive.write_bytes(bytes(raw))
    with pytest.raises(UnsafeArchiveError) as info:
        inspect_zip(archive, limits=LIMITS)
    assert info.value.reason_code == "encrypted_entry"
    ok = make_zip(tmp_path / "ok.zip", {"a.txt": b"x"})
    occupied = tmp_path / "occupied"
    occupied.mkdir()
    (occupied / "keep.txt").write_text("mine", encoding="utf-8")
    with pytest.raises(UnsafeArchiveError) as info:
        safe_extract_zip(ok, occupied, limits=LIMITS)
    assert info.value.reason_code == "destination_conflict"
    assert (occupied / "keep.txt").read_text(encoding="utf-8") == "mine"


@pytest.mark.req("TH-06", "T-02")
def test_tar_inspection(tmp_path: Path) -> None:
    good = tmp_path / "src.tar.gz"
    with tarfile.open(good, "w:gz") as tf:
        data = b"print('hi')\n"
        info = tarfile.TarInfo("./project/app.py")
        info.size = len(data)
        tf.addfile(info, io.BytesIO(data))
    inventory = inspect_tar(good, limits=LIMITS)
    assert inventory.names() == ["project/app.py"]
    linked = tmp_path / "link.tar"
    with tarfile.open(linked, "w") as tf:
        info = tarfile.TarInfo("evil")
        info.type = tarfile.SYMTYPE
        info.linkname = "/etc/passwd"
        tf.addfile(info)
    with pytest.raises(UnsafeArchiveError) as raised:
        inspect_tar(linked, limits=LIMITS)
    assert raised.value.reason_code == "symlink_entry"
    traversal = tmp_path / "trav.tar"
    with tarfile.open(traversal, "w") as tf:
        info = tarfile.TarInfo("../../x")
        info.size = 1
        tf.addfile(info, io.BytesIO(b"x"))
    with pytest.raises(UnsafeArchiveError) as raised:
        inspect_tar(traversal, limits=LIMITS)
    assert raised.value.reason_code == "path_traversal"
    cut = tmp_path / "cut.tar.gz"
    cut.write_bytes(good.read_bytes()[:-20])
    with pytest.raises(UnsafeArchiveError) as raised:
        inspect_tar(cut, limits=LIMITS)
    assert raised.value.reason_code == "corrupt_archive"


@settings(max_examples=300, deadline=None, database=None)
@given(st.text(alphabet=st.sampled_from(list("ab./\\:C .~$")) | st.characters(), min_size=1, max_size=40))
@pytest.mark.req("TH-06")
def test_normalized_names_never_escape(name: str) -> None:
    try:
        normalized = normalize_member_name(name)
    except UnsafeArchiveError:
        return
    parts = normalized.split("/")
    assert ".." not in parts and "" not in parts
    assert not normalized.startswith("/") and ":" not in normalized and "\\" not in normalized
