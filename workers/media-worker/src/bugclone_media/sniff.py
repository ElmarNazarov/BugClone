# SPDX-License-Identifier: Apache-2.0
"""Content sniffing by magic bytes (FR-03, T-02).

The declared type and the file name are never trusted for binary formats: a ``.png`` that starts with
``%PDF`` is a PDF. File names only refine *textual* content (CSV vs. plain text, YAML, Markdown...),
where bytes alone cannot decide.
"""

from __future__ import annotations

import codecs
import json
import re
from pathlib import PurePath

OCTET_STREAM = "application/octet-stream"
SNIFF_BYTES = 8192

EXECUTABLE_TYPES = frozenset(
    {
        "application/x-msdownload",
        "application/x-executable",
        "application/x-mach-binary",
        "application/java-vm",
        "application/wasm",
        "application/x-sharedlib",
    }
)
TEXT_TYPES = frozenset(
    {
        "text/plain",
        "text/markdown",
        "text/csv",
        "text/html",
        "text/x-diff",
        "application/json",
        "application/x-ndjson",
        "application/yaml",
        "application/xml",
        "application/sql",
        "image/svg+xml",
    }
)
ARCHIVE_TYPES = frozenset(
    {
        "application/zip",
        "application/gzip",
        "application/x-tar",
        "application/x-bzip2",
        "application/x-xz",
        "application/zstd",
        "application/x-7z-compressed",
        "application/vnd.rar",
    }
)

ALIASES = {
    "image/jpg": "image/jpeg",
    "image/pjpeg": "image/jpeg",
    "image/x-png": "image/png",
    "application/x-zip-compressed": "application/zip",
    "application/x-zip": "application/zip",
    "application/x-gzip": "application/gzip",
    "application/x-gtar": "application/x-tar",
    "application/x-pdf": "application/pdf",
    "text/json": "application/json",
    "application/x-json": "application/json",
    "application/har+json": "application/json",
    "application/jsonl": "application/x-ndjson",
    "application/x-jsonlines": "application/x-ndjson",
    "application/jsonlines": "application/x-ndjson",
    "application/x-yaml": "application/yaml",
    "text/yaml": "application/yaml",
    "text/x-yaml": "application/yaml",
    "text/xml": "application/xml",
    "text/x-log": "text/plain",
    "text/x-markdown": "text/markdown",
    "text/x-patch": "text/x-diff",
    "text/x-sql": "application/sql",
    "video/x-m4v": "video/mp4",
    "video/mkv": "video/x-matroska",
    "video/avi": "video/x-msvideo",
    "video/msvideo": "video/x-msvideo",
    "audio/x-wav": "audio/wav",
    "audio/wave": "audio/wav",
}

_EXTENSION_TEXT_TYPES = {
    ".csv": "text/csv",
    ".tsv": "text/csv",
    ".md": "text/markdown",
    ".markdown": "text/markdown",
    ".yaml": "application/yaml",
    ".yml": "application/yaml",
    ".sql": "application/sql",
    ".diff": "text/x-diff",
    ".patch": "text/x-diff",
    ".ndjson": "application/x-ndjson",
    ".jsonl": "application/x-ndjson",
    ".log": "text/plain",
    ".txt": "text/plain",
}

_FTYP_BRANDS = {
    "qt  ": "video/quicktime",
    "heic": "image/heic",
    "heix": "image/heic",
    "hevc": "image/heic",
    "heim": "image/heic",
    "heis": "image/heic",
    "mif1": "image/heif",
    "msf1": "image/heif",
    "avif": "image/avif",
    "avis": "image/avif",
    "M4A ": "audio/mp4",
    "M4B ": "audio/mp4",
    "crx ": "image/x-canon-cr3",
}
_MP4_BRANDS = frozenset(
    {"isom", "iso2", "iso3", "iso4", "iso5", "iso6", "mp41", "mp42", "avc1", "dash", "M4V ", "M4VP", "f4v ", "mmp4"}
)

_DIFF_RE = re.compile(rb"^(?:diff --git |Index: |--- [^\r\n]*\r?\n\+\+\+ )", re.MULTILINE)
_YAML_STRONG = re.compile(rb"^(?:%YAML|openapi\s*:|swagger\s*:|asyncapi\s*:)", re.MULTILINE)
_YAML_WEAK = re.compile(rb"^---\s*$", re.MULTILINE)


def normalize_media_type(media_type: str | None) -> str | None:
    """Lowercase, strip parameters and resolve common aliases (``image/jpg`` -> ``image/jpeg``)."""
    if media_type is None:
        return None
    base = media_type.split(";", 1)[0].strip().lower()
    if not base:
        return None
    return ALIASES.get(base, base)


def _ebml_doctype(head: bytes) -> str:
    window = head[:4096]
    if b"webm" in window:
        return "video/webm"
    if b"matroska" in window:
        return "video/x-matroska"
    return OCTET_STREAM


def _ftyp(head: bytes) -> str | None:
    if len(head) < 12 or head[4:8] != b"ftyp":
        return None
    size = int.from_bytes(head[0:4], "big")
    brands = [head[8:12].decode("latin-1")]
    end = min(size if size >= 16 else 16, len(head))
    for offset in range(16, end - 3, 4):
        brands.append(head[offset : offset + 4].decode("latin-1"))
    for brand in brands:
        if brand in _FTYP_BRANDS:
            return _FTYP_BRANDS[brand]
    if any(brand in _MP4_BRANDS for brand in brands) or brands[0].startswith(("mp4", "iso", "3gp")):
        return "video/mp4"
    return "video/mp4" if brands[0].strip() else None


def _binary_magic(head: bytes) -> str | None:
    if head.startswith(b"\x89PNG\r\n\x1a\n"):
        return "image/png"
    if head.startswith(b"\xff\xd8\xff"):
        return "image/jpeg"
    if head.startswith((b"GIF87a", b"GIF89a")):
        return "image/gif"
    if head.startswith(b"RIFF") and len(head) >= 12:
        kind = head[8:12]
        return {b"WEBP": "image/webp", b"AVI ": "video/x-msvideo", b"WAVE": "audio/wav"}.get(kind, OCTET_STREAM)
    if head.startswith((b"II*\x00", b"MM\x00*")):
        return "image/tiff"
    if (
        head.startswith(b"BM")
        and len(head) >= 18
        and int.from_bytes(head[14:18], "little") in (12, 40, 52, 56, 108, 124)
    ):
        return "image/bmp"
    if head.startswith(b"\x00\x00\x01\x00") and len(head) >= 6 and head[4:6] != b"\x00\x00":
        return "image/x-icon"
    ftyp = _ftyp(head)
    if ftyp is not None:
        return ftyp
    if head.startswith(b"\x1a\x45\xdf\xa3"):
        return _ebml_doctype(head)
    if head.lstrip(b"\xef\xbb\xbf \t\r\n\x00").startswith(b"%PDF-"):
        return "application/pdf"
    if head.startswith((b"PK\x03\x04", b"PK\x05\x06", b"PK\x07\x08")):
        return "application/zip"
    if head.startswith(b"\x1f\x8b"):
        return "application/gzip"
    if len(head) >= 262 and head[257:262] == b"ustar":
        return "application/x-tar"
    if head.startswith(b"BZh") and len(head) >= 4 and head[3:4].isdigit():
        return "application/x-bzip2"
    if head.startswith(b"\xfd7zXZ\x00"):
        return "application/x-xz"
    if head.startswith(b"\x28\xb5\x2f\xfd"):
        return "application/zstd"
    if head.startswith(b"7z\xbc\xaf\x27\x1c"):
        return "application/x-7z-compressed"
    if head.startswith(b"Rar!\x1a\x07"):
        return "application/vnd.rar"
    if head.startswith(b"SQLite format 3\x00"):
        return "application/x-sqlite3"
    if head.startswith(b"MZ"):
        return "application/x-msdownload"
    if head.startswith(b"\x7fELF"):
        return "application/x-executable"
    if head.startswith((b"\xfe\xed\xfa\xce", b"\xfe\xed\xfa\xcf", b"\xce\xfa\xed\xfe", b"\xcf\xfa\xed\xfe")):
        return "application/x-mach-binary"
    if head.startswith(b"\xca\xfe\xba\xbe"):
        # Mach-O universal binaries and Java classes share this magic; both are executable content.
        return (
            "application/java-vm"
            if len(head) >= 8 and int.from_bytes(head[4:8], "big") > 30
            else "application/x-mach-binary"
        )
    if head.startswith(b"\x00asm"):
        return "application/wasm"
    if head.startswith(b"#!"):
        return "application/x-executable"
    return None


def decode_text_head(head: bytes) -> str | None:
    """Decode a text prefix (UTF-8/UTF-16 with BOM) or return ``None`` for binary content.

    A multi-byte character cut at the end of the prefix is tolerated.
    """
    if head.startswith(codecs.BOM_UTF8):
        data, encoding = head[3:], "utf-8"
    elif head.startswith((codecs.BOM_UTF16_LE, codecs.BOM_UTF16_BE)):
        data, encoding = head, "utf-16"
    else:
        data, encoding = head, "utf-8"
    if encoding == "utf-8" and b"\x00" in data:
        return None
    decoder = codecs.getincrementaldecoder(encoding)("strict")
    try:
        text = decoder.decode(data, final=False)
    except UnicodeDecodeError:
        return None
    controls = sum(1 for ch in text if ord(ch) < 32 and ch not in "\t\n\r\f\v\x1b")
    if text and controls / len(text) > 0.01:
        return None
    return text


def _looks_ndjson(text: str) -> bool:
    lines = [line.strip() for line in text.splitlines() if line.strip()]
    if len(lines) < 2 or not lines[0].startswith("{"):
        return False
    try:
        first = json.loads(lines[0])
    except ValueError:
        return False
    return isinstance(first, dict) and lines[1].startswith("{")


def _text_type(text: str, raw: bytes, filename: str | None) -> str:
    stripped = text.lstrip("﻿ \t\r\n")
    ext = PurePath(filename).suffix.lower() if filename else ""
    if stripped.startswith(("{", "[")):
        if _looks_ndjson(stripped) or ext in (".ndjson", ".jsonl"):
            return "application/x-ndjson"
        return "application/json"
    lowered = stripped[:512].lower()
    if lowered.startswith("<?xml") or lowered.startswith("<svg"):
        return "image/svg+xml" if "<svg" in lowered else "application/xml"
    if lowered.startswith(("<!doctype html", "<html")):
        return "text/html"
    if _DIFF_RE.search(raw[:4096]):
        return "text/x-diff"
    if _YAML_STRONG.search(raw[:2048]):
        return "application/yaml"
    if ext in _EXTENSION_TEXT_TYPES:
        return _EXTENSION_TEXT_TYPES[ext]
    if _YAML_WEAK.search(raw[:2048]):
        return "application/yaml"
    return "text/plain"


def sniff_media_type(head: bytes, filename: str | None = None) -> str:
    """Media type of content whose first bytes are ``head`` (guide §6).

    Binary formats are decided by magic bytes only; ``filename`` refines textual content.
    Unknown binary content is ``application/octet-stream``.
    """
    head = bytes(head[:SNIFF_BYTES])
    if not head:
        return "application/x-empty"
    magic = _binary_magic(head)
    if magic is not None:
        return magic
    text = decode_text_head(head)
    if text is None:
        return OCTET_STREAM
    return _text_type(text, head, filename)


def is_textual(media_type: str) -> bool:
    return media_type in TEXT_TYPES or media_type.startswith("text/")
