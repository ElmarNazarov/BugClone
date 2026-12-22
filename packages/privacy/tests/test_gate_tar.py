# SPDX-License-Identifier: Apache-2.0
"""Leak gate over tar archives (T-10, NFR-24, FR-36).

A SOURCE_INCLUDED capsule carries its source as ``app/source.tar.gz``. The gate must read the members of
the tar stream like it reads ZIP entries: scan each regular file, block what it cannot scan, never pass an
archive unread. All archives here are built in memory from synthetic content.
"""

from __future__ import annotations

import gzip
import io
import tarfile

import pytest

from bugclone_domain.enums import ExportGate
from bugclone_privacy import gate as gate_mod
from bugclone_privacy.gate import leak_gate

CANARY = "BCCANARY-7f3a9c1e5b2d4086"


def _tar(members: dict[str, bytes], *, links: dict[str, str] | None = None) -> bytes:
    raw = io.BytesIO()
    with tarfile.open(fileobj=raw, mode="w", format=tarfile.PAX_FORMAT) as tar:
        for name, data in members.items():
            info = tarfile.TarInfo(name)
            info.size = len(data)
            info.mtime = 0
            tar.addfile(info, io.BytesIO(data))
        for name, target in (links or {}).items():
            info = tarfile.TarInfo(name)
            info.type = tarfile.SYMTYPE
            info.linkname = target
            tar.addfile(info)
    return raw.getvalue()


def _source_targz(members: dict[str, bytes], **kw: dict[str, str]) -> bytes:
    return gzip.compress(_tar(members, **kw), mtime=0)


CLEAN = {
    "app/main.py": b"def total(items):\n    return sum(item.quantity for item in items)\n",
    "app/requirements.txt": b"fastapi==0.115.0\n",
    "README.md": b"# Demo order service\n\nSynthetic demo application.\n",
}


@pytest.mark.req("T-10", "NFR-24", "FR-36")
def test_clean_source_archive_passes_and_lists_every_member() -> None:
    report = leak_gate({"app/source.tar.gz": _source_targz(CLEAN)})
    assert report.gate == ExportGate.PASSED, report.notes
    for name in CLEAN:
        assert f"app/source.tar.gz!gunzip!/{name}" in report.files_scanned


@pytest.mark.req("T-10", "NFR-24", "FR-36")
def test_canary_inside_a_tar_member_blocks_with_the_member_location() -> None:
    members = {**CLEAN, "app/config.py": f"TOKEN = '{CANARY}'\n".encode()}
    report = leak_gate({"app/source.tar.gz": _source_targz(members)}, canaries=[CANARY])
    assert report.gate == ExportGate.BLOCKED
    assert any(f.location.startswith("app/source.tar.gz!gunzip!/app/config.py") for f in report.findings)
    assert all(CANARY not in note for note in report.notes)


@pytest.mark.req("T-10", "NFR-24")
def test_plain_tar_is_scanned_too() -> None:
    report = leak_gate({"bundle.tar": _tar({"notes.txt": f"see {CANARY}".encode()})}, canaries=[CANARY])
    assert report.gate == ExportGate.BLOCKED
    assert "bundle.tar!/notes.txt" in report.files_scanned


@pytest.mark.req("T-10", "NFR-24")
def test_link_entries_are_not_followed_and_block() -> None:
    report = leak_gate({"app/source.tar.gz": _source_targz(CLEAN, links={"app/secret": "/etc/shadow"})})
    assert report.gate == ExportGate.BLOCKED
    assert any("non-regular archive entry" in note for note in report.notes)


@pytest.mark.req("T-10", "NFR-24")
def test_truncated_tar_blocks_instead_of_passing_unread() -> None:
    data = _tar({"app/main.py": b"x = 1\n" * 400})
    report = leak_gate({"broken.tar": data[:700]})
    assert report.gate == ExportGate.BLOCKED
    assert any("broken.tar" in note and "not scanned" in note for note in report.notes)


@pytest.mark.req("T-10", "NFR-24")
def test_tar_entry_budgets_block(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(gate_mod, "MAX_ENTRY_BYTES", 64)
    big = leak_gate({"big.tar": _tar({"app/data.txt": b"a" * 200})})
    assert big.gate == ExportGate.BLOCKED
    assert any("exceeds the scan size budget" in note for note in big.notes)
    monkeypatch.setattr(gate_mod, "MAX_ENTRY_BYTES", 256 * 1024 * 1024)
    monkeypatch.setattr(gate_mod, "MAX_ARCHIVE_ENTRIES", 2)
    many = leak_gate({"many.tar": _tar({f"f{i}.txt": b"ok\n" for i in range(4)})})
    assert many.gate == ExportGate.BLOCKED
    assert any("more than 2 archive entries" in note for note in many.notes)
