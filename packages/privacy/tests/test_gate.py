# SPDX-License-Identifier: Apache-2.0
from __future__ import annotations

import gzip
import io
import json
import zipfile

import pytest

from bugclone_domain.enums import ExportGate, FindingKind
from bugclone_privacy import SCOPE_DISCLAIMER, leak_gate, make_canary


def _zip(entries: dict[str, bytes]) -> bytes:
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as zf:
        for name, data in entries.items():
            zf.writestr(name, data)
    return buf.getvalue()


@pytest.mark.req("T-10", "NFR-24")
def test_clean_export_passes_with_scope_disclaimer() -> None:
    report = leak_gate(
        {
            "fixture.sql": b"INSERT INTO orders(id, ordered, shipped) VALUES (1, 15, 18);\n",
            "manifest.json": json.dumps({"capsule_id": "c1", "files": ["fixture.sql"]}).encode(),
            "README.md": b"Synthetic capsule for user1@example.com",
        }
    )
    assert report.gate is ExportGate.PASSED
    assert report.findings == []
    assert report.files_scanned == ["README.md", "fixture.sql", "manifest.json"]
    assert report.notes[0] == SCOPE_DISCLAIMER
    assert report.scope == "listed-export-files"


@pytest.mark.req("T-10", "NFR-24", "FR-33")
def test_canary_in_nested_archive_blocks_export() -> None:
    canary = make_canary()
    inner = _zip({"logs/app.log": f"INFO boot\nERROR token={canary}\n".encode()})
    outer = _zip({"evidence/inner.zip": inner, "ok.txt": b"fine"})
    report = leak_gate({"capsule.bcz": outer}, canaries=[canary], scope="capsule")
    assert report.gate is ExportGate.BLOCKED
    assert report.scope == "capsule"
    assert any(f.kind is FindingKind.CANARY for f in report.findings)
    assert any(name.endswith("inner.zip!/logs/app.log") for name in report.files_scanned)
    assert canary not in report.model_dump_json()


@pytest.mark.req("T-10", "NFR-24", "FR-33")
def test_sensitive_value_in_gzip_blocks() -> None:
    report = leak_gate(
        {"dump.json.gz": gzip.compress(b'{"customer": "Rowena Ravenclaw-7781"}')},
        sensitive_values=["Rowena Ravenclaw-7781"],
    )
    assert report.gate is ExportGate.BLOCKED
    assert report.counts_by_kind == {"sensitive_overlap": 1}


@pytest.mark.req("NFR-24", "FR-05")
@pytest.mark.usefixtures("reserved_emails_reported")
def test_personal_data_needs_review() -> None:
    report = leak_gate({"notes.txt": b"contact ann@mailbox.test"})
    assert report.gate is ExportGate.NEEDS_REVIEW
    assert report.findings[0].location == "notes.txt:L1:C9"


@pytest.mark.req("TH-05", "NFR-24")
def test_images_require_review_and_embedded_strings_are_scanned() -> None:
    png = b"\x89PNG\r\n\x1a\n" + b"\x00" * 16 + b"tEXtComment\x00" + make_canary().encode() + b"\x00" * 8
    report = leak_gate({"shot.png": png})
    assert report.gate is ExportGate.BLOCKED
    clean = leak_gate({"shot.png": b"\x89PNG\r\n\x1a\n" + b"\x00" * 32})
    assert clean.gate is ExportGate.NEEDS_REVIEW
    assert any("human preview required" in n for n in clean.notes)


@pytest.mark.req("TH-05", "TH-06")
def test_unknown_binary_corrupt_and_encrypted_archives_block() -> None:
    assert leak_gate({"blob.bin": bytes(range(256)) * 4}).gate is ExportGate.BLOCKED
    corrupt = _zip({"a.txt": b"hello world" * 10})[:-30]
    report = leak_gate({"broken.zip": corrupt})
    assert report.gate is ExportGate.BLOCKED
    assert any("unreadable archive" in n or "corrupt" in n for n in report.notes)

    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as zf:
        zf.writestr("secret.txt", b"ciphertext")
    raw = bytearray(buf.getvalue())
    raw[6] |= 0x1  # local header general-purpose flag: encrypted
    central = raw.find(b"PK\x01\x02")
    raw[central + 8] |= 0x1  # central directory flag
    encrypted = leak_gate({"enc.zip": bytes(raw)})
    assert encrypted.gate is ExportGate.BLOCKED
    assert any("encrypted" in n for n in encrypted.notes)


@pytest.mark.req("TH-05")
@pytest.mark.usefixtures("reserved_emails_reported")
def test_sensitive_file_names_are_reported_and_redacted() -> None:
    report = leak_gate({"exports/ann@mailbox.test.txt": b"ok"})
    assert report.gate is ExportGate.NEEDS_REVIEW
    assert all("ann@mailbox.test" not in name for name in report.files_scanned)


@pytest.mark.req("T-10")
def test_empty_file_list_and_short_sensitive_values_are_noted() -> None:
    report = leak_gate({}, sensitive_values=["ab"])
    assert report.gate is ExportGate.PASSED
    assert any("no files" in n for n in report.notes)
    assert any("shorter than" in n for n in report.notes)
