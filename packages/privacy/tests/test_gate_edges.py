# SPDX-License-Identifier: Apache-2.0
"""Export leak gate edge cases (T-10, NFR-24, TH-05, TH-06): media kinds, text decoding, archive budgets.

Content the gate cannot fully machine-check must never PASS: it BLOCKs (unknown binary, encrypted,
corrupt or over-budget archives) or needs a human preview (media). All data is synthetic.
"""

from __future__ import annotations

import gzip
import io
import json
import struct
import zipfile

import pytest

from bugclone_domain.enums import ExportGate, FindingKind
from bugclone_privacy import gate as gate_module
from bugclone_privacy import leak_gate, make_canary


def _zip(entries: dict[str, bytes], *, dirs: tuple[str, ...] = ()) -> bytes:
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as zf:
        for directory in dirs:
            zf.writestr(zipfile.ZipInfo(directory), b"")
        for name, data in entries.items():
            zf.writestr(name, data)
    return buf.getvalue()


def _notes(report: object) -> str:
    return "\n".join(report.notes)  # type: ignore[attr-defined]


@pytest.mark.req("TH-05", "NFR-24")
@pytest.mark.parametrize(
    ("data", "kind"),
    [
        (b"RIFF\x10\x00\x00\x00WEBPVP8 " + b"\x00" * 16, "image/webp"),
        (b"%PDF-1.7\n%\xe2\xe3\xcf\xd3\n" + b"\x00" * 16, "application/pdf"),
        (b"\x00\x00\x00\x18ftypmp42" + b"\x00" * 16, "video"),
        (b"\x1a\x45\xdf\xa3" + b"\x00" * 16, "video"),
        (b"RIFF\x10\x00\x00\x00AVI LIST" + b"\x00" * 16, "video"),
        (b"GIF89a" + b"\x00" * 16, "image/gif"),
    ],
    ids=["webp", "pdf", "mp4", "matroska", "avi", "gif"],
)
def test_media_kinds_need_human_preview(data: bytes, kind: str) -> None:
    report = leak_gate({"media.bin": data})
    assert report.gate is ExportGate.NEEDS_REVIEW
    assert report.findings == []
    assert f"media.bin: {kind} content" in _notes(report)


@pytest.mark.req("TH-05", "NFR-24", "T-10")
def test_canary_in_pdf_text_strings_blocks() -> None:
    canary = make_canary()
    report = leak_gate({"report.pdf": b"%PDF-1.4\n(" + canary.encode() + b")\n\x00\x01"}, canaries=[canary])
    assert report.gate is ExportGate.BLOCKED
    assert [f.kind for f in report.findings] == [FindingKind.CANARY]
    assert canary not in report.model_dump_json()


@pytest.mark.req("T-10", "NFR-24")
def test_utf16_text_with_bom_is_decoded_and_scanned() -> None:
    canary = make_canary()
    for encoding in ("utf-16-le", "utf-16-be"):
        bom = b"\xff\xfe" if encoding.endswith("le") else b"\xfe\xff"
        data = bom + f"log line\nkey={canary}\n".encode(encoding)
        report = leak_gate({"app.log": data}, canaries=[canary])
        assert report.gate is ExportGate.BLOCKED
        assert report.counts_by_kind == {"canary": 1}
        assert "unrecognised binary" not in _notes(report)
    clean = leak_gate({"app.log": "plain synthetic text".encode("utf-16")})
    assert clean.gate is ExportGate.PASSED


@pytest.mark.req("TH-05", "TH-06")
def test_undecodable_utf16_and_control_heavy_text_block() -> None:
    broken = leak_gate({"odd.txt": b"\xff\xfe\x00\xd8A"})  # lone surrogate: not valid UTF-16
    assert broken.gate is ExportGate.BLOCKED
    assert "odd.txt: unrecognised binary format" in _notes(broken)

    control = leak_gate({"ctl.txt": b"header\x01\x02\x03\x04 data line"})
    assert control.gate is ExportGate.BLOCKED
    assert "ctl.txt: unrecognised binary format" in _notes(control)

    tolerated = leak_gate({"ok.txt": b"x" * 200 + b"\x01" + b"\tform\x0cfeed\x08\r\n"})
    assert tolerated.gate is ExportGate.PASSED


@pytest.mark.req("T-10", "NFR-24")
def test_bom_only_and_empty_files_pass_and_are_listed() -> None:
    report = leak_gate({"bom.txt": b"\xef\xbb\xbf", "empty.txt": b"", "utf8.txt": b"\xef\xbb\xbfhello synthetic"})
    assert report.gate is ExportGate.PASSED
    assert report.files_scanned == ["bom.txt", "empty.txt", "utf8.txt"]


@pytest.mark.req("TH-06", "T-10")
def test_archive_nesting_depth_limit_blocks() -> None:
    blob = _zip({"deep.txt": b"synthetic"})
    for level in range(gate_module.MAX_ARCHIVE_DEPTH):
        blob = _zip({f"level{level}.zip": blob})
    report = leak_gate({"outer.zip": blob})
    assert report.gate is ExportGate.BLOCKED
    assert f"archive nesting deeper than {gate_module.MAX_ARCHIVE_DEPTH}" in _notes(report)
    assert not any(name.endswith("deep.txt") for name in report.files_scanned)

    shallow = leak_gate({"outer.zip": _zip({"a.zip": _zip({"ok.txt": b"fine"})}, dirs=("folder/",))})
    assert shallow.gate is ExportGate.PASSED
    assert shallow.files_scanned == ["outer.zip", "outer.zip!/a.zip", "outer.zip!/a.zip!/ok.txt"]


@pytest.mark.req("TH-06", "T-10")
def test_gzip_nesting_corruption_and_budget() -> None:
    blob = b"synthetic"
    for _ in range(gate_module.MAX_ARCHIVE_DEPTH + 1):
        blob = gzip.compress(blob)
    nested = leak_gate({"x.gz": blob})
    assert nested.gate is ExportGate.BLOCKED
    assert "compression nesting deeper than" in _notes(nested)

    corrupt = leak_gate({"bad.gz": b"\x1f\x8b\x08\x00garbage-not-deflate"})
    assert corrupt.gate is ExportGate.BLOCKED
    assert "bad.gz: corrupt gzip stream" in _notes(corrupt)

    ok = leak_gate({"ok.gz": gzip.compress(b"hello synthetic")})
    assert ok.gate is ExportGate.PASSED
    assert ok.files_scanned == ["ok.gz", "ok.gz!gunzip"]


@pytest.mark.req("TH-06", "NFR-08")
def test_gzip_expanding_beyond_budget_blocks(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(gate_module, "MAX_ENTRY_BYTES", 64)
    report = leak_gate({"bomb.gz": gzip.compress(b"0" * 10_000)})
    assert report.gate is ExportGate.BLOCKED
    assert "gzip expands beyond the scan size budget" in _notes(report)


@pytest.mark.req("TH-06", "NFR-08")
def test_archive_entry_count_limit(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(gate_module, "MAX_ARCHIVE_ENTRIES", 2)
    report = leak_gate({"many.zip": _zip({"a.txt": b"a", "b.txt": b"b", "c.txt": b"c"}, dirs=("d/",))})
    assert report.gate is ExportGate.BLOCKED
    assert "many.zip: more than 2 archive entries; scan incomplete" in _notes(report)
    assert "many.zip!/c.txt" not in report.files_scanned


@pytest.mark.req("TH-06", "NFR-08")
def test_archive_entry_and_total_size_budgets(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(gate_module, "MAX_ENTRY_BYTES", 100)
    big = leak_gate({"big.zip": _zip({"huge.txt": b"y" * 500, "small.txt": b"fine"})})
    assert big.gate is ExportGate.BLOCKED
    assert "big.zip!/huge.txt: archive entry exceeds the scan size budget" in _notes(big)
    assert "big.zip!/small.txt" in big.files_scanned

    monkeypatch.setattr(gate_module, "MAX_ENTRY_BYTES", 1000)
    monkeypatch.setattr(gate_module, "MAX_TOTAL_EXPANDED_BYTES", 150)
    total = leak_gate({"sum.zip": _zip({"a.txt": b"a" * 100, "b.txt": b"b" * 100})})
    assert total.gate is ExportGate.BLOCKED
    assert "sum.zip!/b.txt: archive entry exceeds the scan size budget" in _notes(total)


def _corrupt_crc(data: bytes) -> bytes:
    raw = bytearray(data)
    local = raw.find(b"PK\x03\x04")
    central = raw.find(b"PK\x01\x02")
    (crc,) = struct.unpack_from("<I", raw, local + 14)
    struct.pack_into("<I", raw, local + 14, crc ^ 0xFFFFFFFF)
    struct.pack_into("<I", raw, central + 16, crc ^ 0xFFFFFFFF)
    return bytes(raw)


@pytest.mark.req("TH-05", "TH-06")
def test_corrupt_entry_and_unreadable_archive_block() -> None:
    corrupt = leak_gate({"crc.zip": _corrupt_crc(_zip({"data.txt": b"synthetic payload " * 20}))})
    assert corrupt.gate is ExportGate.BLOCKED
    assert "crc.zip!/data.txt: corrupt archive entry; not scanned" in _notes(corrupt)

    unreadable = leak_gate({"junk.zip": b"PK\x03\x04" + b"\x00" * 40})
    assert unreadable.gate is ExportGate.BLOCKED
    assert "junk.zip: unreadable archive; contents could not be scanned" in _notes(unreadable)


@pytest.mark.req("TH-05", "TH-06")
def test_encrypted_entry_name_is_redacted_in_notes() -> None:
    canary = make_canary()
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as zf:
        zf.writestr(f"dump-{canary}.txt", b"ciphertext")
    raw = bytearray(buf.getvalue())
    raw[6] |= 0x1
    central = raw.find(b"PK\x01\x02")
    raw[central + 8] |= 0x1
    report = leak_gate({"enc.zip": bytes(raw)}, canaries=[canary])
    assert report.gate is ExportGate.BLOCKED
    assert "encrypted archive entry cannot be scanned" in _notes(report)
    assert any(f.location.startswith("<file name>:") for f in report.findings)
    assert canary not in report.model_dump_json()


@pytest.mark.req("T-10", "NFR-24")
def test_json_is_parsed_within_budget_and_scanned_as_text_otherwise(monkeypatch: pytest.MonkeyPatch) -> None:
    canary = make_canary()
    doc = json.dumps({"items": [{"note": canary}]}).encode()
    parsed = leak_gate({"d.json": doc}, canaries=[canary])
    assert parsed.gate is ExportGate.BLOCKED
    (json_finding,) = parsed.findings
    assert json_finding.location.startswith("d.json:")
    assert not json_finding.location.startswith("d.json:L")

    broken = leak_gate({"d.json": b"{ not json " + canary.encode()}, canaries=[canary])
    assert broken.gate is ExportGate.BLOCKED
    assert broken.findings[0].location.startswith("d.json:L1:")

    monkeypatch.setattr(gate_module, "MAX_JSON_PARSE_BYTES", 8)
    oversized = leak_gate({"d.json": doc}, canaries=[canary])
    assert oversized.gate is ExportGate.BLOCKED
    assert oversized.findings[0].location.startswith("d.json:L1:")

    assert leak_gate({"n.json": b"null"}).gate is ExportGate.PASSED
