# SPDX-License-Identifier: Apache-2.0
"""Export leak gate (Master §9.3, T-10, NFR-24).

``leak_gate`` scans an explicit list of export files and decides ``PASSED`` / ``NEEDS_REVIEW`` /
``BLOCKED``. The report states exactly what was scanned and what could not be machine-checked;
it is never a promise of anonymity.
"""

from __future__ import annotations

import io
import json
import re
import tarfile
import zipfile
import zlib
from collections import Counter
from collections.abc import Iterable, Mapping
from dataclasses import dataclass, field

from bugclone_domain.enums import ExportGate
from bugclone_privacy.models import BLOCKING_KINDS, PrivacyFinding, PrivacyReport, ScanResult
from bugclone_privacy.scanner import MIN_SENSITIVE_VALUE_LENGTH, scan_json, scan_text

MAX_ARCHIVE_DEPTH = 3
MAX_ARCHIVE_ENTRIES = 10_000
MAX_ENTRY_BYTES = 256 * 1024 * 1024
MAX_TOTAL_EXPANDED_BYTES = 1024 * 1024 * 1024
MAX_JSON_PARSE_BYTES = 64 * 1024 * 1024

SCOPE_DISCLAIMER = (
    "Pattern-based best-effort scan of the listed files only (secrets, credentials, canaries, exact "
    "sensitive values, common personal data); it does not prove the absence of personal or secret data "
    "and does not cover categories the detectors cannot recognise."
)

_IMAGE_MAGIC: tuple[tuple[bytes, str], ...] = (
    (b"\x89PNG\r\n\x1a\n", "image/png"),
    (b"\xff\xd8\xff", "image/jpeg"),
    (b"GIF87a", "image/gif"),
    (b"GIF89a", "image/gif"),
    (b"BM", "image/bmp"),
    (b"II*\x00", "image/tiff"),
    (b"MM\x00*", "image/tiff"),
)
_ASCII_RUNS = re.compile(rb"[\x20-\x7e\t]{6,}")
_UTF16_RUNS = re.compile(rb"(?:[\x20-\x7e]\x00){6,}")


@dataclass
class _GateState:
    canaries: list[str]
    sensitive: list[str]
    findings: list[PrivacyFinding] = field(default_factory=list)
    files: list[str] = field(default_factory=list)
    notes: list[str] = field(default_factory=list)
    hard_block: bool = False
    review: bool = False
    expanded: int = 0
    entries: int = 0


def _binary_kind(data: bytes) -> str | None:
    for magic, kind in _IMAGE_MAGIC:
        if data.startswith(magic):
            return kind
    if data[:4] == b"RIFF" and data[8:12] == b"WEBP":
        return "image/webp"
    if data.startswith(b"%PDF-"):
        return "application/pdf"
    if data[4:8] == b"ftyp" or data.startswith(b"\x1a\x45\xdf\xa3") or (data[:4] == b"RIFF" and data[8:12] == b"AVI "):
        return "video"
    return None


def _decode_text(data: bytes) -> str | None:
    if data.startswith(b"\xef\xbb\xbf"):
        data = data[3:]
    elif data.startswith((b"\xff\xfe", b"\xfe\xff")):
        try:
            return data.decode("utf-16")
        except UnicodeDecodeError:
            return None
    try:
        text = data.decode("utf-8")
    except UnicodeDecodeError:
        return None
    if not text:
        return text
    control = sum(1 for c in text[:65536] if ord(c) < 32 and c not in "\r\n\t\f\b")
    return None if control / min(len(text), 65536) > 0.02 else text


def _strings(data: bytes) -> str:
    runs = [m.group(0).decode("ascii") for m in _ASCII_RUNS.finditer(data)]
    runs.extend(m.group(0).decode("utf-16-le") for m in _UTF16_RUNS.finditer(data))
    return "\n".join(runs)


def _record(state: _GateState, name: str, result: ScanResult) -> None:
    for f in result.findings:
        state.findings.append(f.model_copy(update={"location": f"{name}:{f.location}"}))
    for note in result.notes:
        state.notes.append(f"{name}: {note}")
    if result.blocked:
        state.hard_block = True
    elif result.findings:
        state.review = True


def _scan_member_name(state: _GateState, display: str) -> str:
    result = scan_text(display, canaries=state.canaries, sensitive_values=state.sensitive)
    if result.findings:
        for f in result.findings:
            state.findings.append(f.model_copy(update={"location": f"<file name>:{f.location}"}))
        state.hard_block = state.hard_block or result.blocked
        state.review = True
    return str(result.redacted)


def _scan_zip(state: _GateState, name: str, data: bytes, depth: int) -> None:
    try:
        archive = zipfile.ZipFile(io.BytesIO(data))
        infos = archive.infolist()
    except (zipfile.BadZipFile, OSError, ValueError):
        state.hard_block = True
        state.notes.append(f"{name}: unreadable archive; contents could not be scanned")
        return
    with archive:
        for info in infos:
            if info.is_dir():
                continue
            state.entries += 1
            if state.entries > MAX_ARCHIVE_ENTRIES:
                state.hard_block = True
                state.notes.append(f"{name}: more than {MAX_ARCHIVE_ENTRIES} archive entries; scan incomplete")
                return
            member = _scan_member_name(state, f"{name}!/{info.filename}")
            if info.flag_bits & 0x1:
                state.hard_block = True
                state.notes.append(f"{member}: encrypted archive entry cannot be scanned")
                continue
            if info.file_size > MAX_ENTRY_BYTES or state.expanded + info.file_size > MAX_TOTAL_EXPANDED_BYTES:
                state.hard_block = True
                state.notes.append(f"{member}: archive entry exceeds the scan size budget; not scanned")
                continue
            try:
                with archive.open(info) as fh:
                    payload = fh.read(MAX_ENTRY_BYTES + 1)
            except (zipfile.BadZipFile, OSError, ValueError, NotImplementedError, zlib.error):
                state.hard_block = True
                state.notes.append(f"{member}: corrupt archive entry; not scanned")
                continue
            if len(payload) > MAX_ENTRY_BYTES:
                state.hard_block = True
                state.notes.append(f"{member}: archive entry larger than declared; not scanned")
                continue
            state.expanded += len(payload)
            _scan_blob(state, member, payload, depth + 1)


def _is_tar(data: bytes) -> bool:
    """POSIX/GNU tar: the ``ustar`` magic of the first header block."""
    return len(data) >= 512 and data[257:262] == b"ustar"


def _scan_tar(state: _GateState, name: str, data: bytes, depth: int) -> None:
    """Scan the regular files of a tar stream (SOURCE_INCLUDED capsules carry ``app/source.tar.gz``).

    Nothing is extracted to disk. Links, devices and other non-regular entries are never followed: their
    content cannot be scanned, so they block like an encrypted ZIP entry.
    """
    try:
        archive = tarfile.open(fileobj=io.BytesIO(data), mode="r:")
        members = archive.getmembers()
    except (tarfile.TarError, OSError, ValueError, EOFError):
        state.hard_block = True
        state.notes.append(f"{name}: unreadable tar archive; contents not scanned")
        return
    with archive:
        for info in members:
            if info.isdir():
                continue
            state.entries += 1
            if state.entries > MAX_ARCHIVE_ENTRIES:
                state.hard_block = True
                state.notes.append(f"{name}: more than {MAX_ARCHIVE_ENTRIES} archive entries; scan incomplete")
                return
            member = _scan_member_name(state, f"{name}!/{info.name}")
            if not info.isfile():
                state.hard_block = True
                state.notes.append(f"{member}: non-regular archive entry (link or device) cannot be scanned")
                continue
            if info.size > MAX_ENTRY_BYTES or state.expanded + info.size > MAX_TOTAL_EXPANDED_BYTES:
                state.hard_block = True
                state.notes.append(f"{member}: archive entry exceeds the scan size budget; not scanned")
                continue
            try:
                handle = archive.extractfile(info)
                payload = handle.read(MAX_ENTRY_BYTES + 1) if handle is not None else b""
            except (tarfile.TarError, OSError, ValueError, EOFError):
                state.hard_block = True
                state.notes.append(f"{member}: corrupt archive entry; not scanned")
                continue
            state.expanded += len(payload)
            _scan_blob(state, member, payload, depth + 1)


def _scan_gzip(state: _GateState, name: str, data: bytes, depth: int) -> None:
    decompressor = zlib.decompressobj(16 + zlib.MAX_WBITS)
    try:
        payload = decompressor.decompress(data, MAX_ENTRY_BYTES + 1)
    except zlib.error:
        state.hard_block = True
        state.notes.append(f"{name}: corrupt gzip stream; not scanned")
        return
    if len(payload) > MAX_ENTRY_BYTES or decompressor.unconsumed_tail:
        state.hard_block = True
        state.notes.append(f"{name}: gzip expands beyond the scan size budget; not scanned")
        return
    state.expanded += len(payload)
    _scan_blob(state, f"{name}!gunzip", payload, depth + 1)


def _scan_blob(state: _GateState, name: str, data: bytes, depth: int) -> None:
    state.files.append(name)
    if not data:
        return
    if data.startswith((b"PK\x03\x04", b"PK\x05\x06")):
        if depth >= MAX_ARCHIVE_DEPTH:
            state.hard_block = True
            state.notes.append(f"{name}: archive nesting deeper than {MAX_ARCHIVE_DEPTH}; not scanned")
            return
        _scan_zip(state, name, data, depth)
        return
    if data.startswith(b"\x1f\x8b"):
        if depth >= MAX_ARCHIVE_DEPTH:
            state.hard_block = True
            state.notes.append(f"{name}: compression nesting deeper than {MAX_ARCHIVE_DEPTH}; not scanned")
            return
        _scan_gzip(state, name, data, depth)
        return
    if _is_tar(data):
        if depth >= MAX_ARCHIVE_DEPTH:
            state.hard_block = True
            state.notes.append(f"{name}: archive nesting deeper than {MAX_ARCHIVE_DEPTH}; not scanned")
            return
        _scan_tar(state, name, data, depth)
        return
    kind = _binary_kind(data)
    if kind is not None:
        _record(state, name, scan_text(_strings(data), canaries=state.canaries, sensitive_values=state.sensitive))
        state.review = True
        state.notes.append(
            f"{name}: {kind} content (pixels/compressed streams) cannot be machine-scanned; "
            "only embedded text strings were checked; human preview required"
        )
        return
    text = _decode_text(data)
    if text is None:
        _record(state, name, scan_text(_strings(data), canaries=state.canaries, sensitive_values=state.sensitive))
        state.hard_block = True
        state.notes.append(f"{name}: unrecognised binary format; content could not be fully scanned")
        return
    stripped = text.lstrip()
    if stripped[:1] in ("{", "[") and len(data) <= MAX_JSON_PARSE_BYTES:
        try:
            parsed = json.loads(text)
        except (ValueError, RecursionError):
            parsed = None
        if parsed is not None:
            _record(state, name, scan_json(parsed, canaries=state.canaries, sensitive_values=state.sensitive))
            return
    _record(state, name, scan_text(text, canaries=state.canaries, sensitive_values=state.sensitive))


def leak_gate(
    files: Mapping[str, bytes],
    *,
    canaries: Iterable[str] = (),
    sensitive_values: Iterable[str] = (),
    scope: str = "listed-export-files",
) -> PrivacyReport:
    """Scan export files and return the gate decision.

    * ``BLOCKED`` — any secret/credential/canary/exact sensitive value, or content that could not be
      scanned (unknown binary, encrypted or corrupt archive, budget exceeded).
    * ``NEEDS_REVIEW`` — personal-data or high-entropy findings, or media that needs a human preview.
    * ``PASSED`` — nothing detected in fully scanned files.
    """
    values = [v for v in sensitive_values if v]
    short = [v for v in values if len(v) < MIN_SENSITIVE_VALUE_LENGTH]
    state = _GateState(
        canaries=[c for c in canaries if c], sensitive=[v for v in values if len(v) >= MIN_SENSITIVE_VALUE_LENGTH]
    )
    for name in sorted(files):
        display = _scan_member_name(state, name)
        _scan_blob(state, display, bytes(files[name]), 0)
    if not files:
        state.notes.append("no files were listed for export")
    if any(f.kind in BLOCKING_KINDS for f in state.findings):
        state.hard_block = True
    if state.findings:
        state.review = True
    gate = ExportGate.BLOCKED if state.hard_block else ExportGate.NEEDS_REVIEW if state.review else ExportGate.PASSED
    counts = Counter(f.kind.value for f in state.findings)
    notes = [SCOPE_DISCLAIMER, *dict.fromkeys(state.notes)]
    if short:
        notes.append(
            f"{len(short)} sensitive value(s) shorter than {MIN_SENSITIVE_VALUE_LENGTH} characters were not matched"
        )
    return PrivacyReport(
        gate=gate,
        scope=scope,
        files_scanned=state.files,
        findings=state.findings,
        notes=notes,
        counts_by_kind=dict(sorted(counts.items())),
    )
