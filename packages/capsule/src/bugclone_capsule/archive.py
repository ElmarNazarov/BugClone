# SPDX-License-Identifier: Apache-2.0
"""Deterministic ``.bcz`` writer and bounded, defensive readers for zip and directory capsules.

Writer: entries sorted by path, fixed 1980-01-01 timestamps, fixed ``0644`` regular-file
permissions, Unix creator system, no directory entries, no extra fields, no comment. Identical
directory contents therefore produce an identical archive (and SHA-256) with the same zlib.

Readers never execute anything. They reject absolute/traversing/non-portable names, symlinks,
hardlinks, devices and other special entries, encrypted entries, duplicate (case-insensitive) names,
too many entries, oversized entries/archives and suspicious compression ratios (TH-06), and count
actual decompressed bytes instead of trusting headers.
"""

from __future__ import annotations

import hashlib
import os
import stat
import zipfile
import zlib
from collections.abc import Iterator
from dataclasses import dataclass, field
from pathlib import Path
from typing import BinaryIO, Literal

from bugclone_capsule import layout
from bugclone_capsule.layout import dir_problem, path_problem
from bugclone_capsule.models import CapsuleIssue, CapsuleLimits
from bugclone_domain.errors import ValidationFailedError

FIXED_DATE_TIME = (1980, 1, 1, 0, 0, 0)
FILE_MODE = 0o100644
_UNIX = 3
_CHUNK = 1024 * 1024
Compression = Literal["deflate", "store"]


class CapsuleReadError(Exception):
    """An entry could not be read within limits or is corrupt."""

    def __init__(self, code: str, message: str) -> None:
        super().__init__(message)
        self.code = code
        self.message = message


def file_sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with open(path, "rb") as fh:
        for chunk in iter(lambda: fh.read(_CHUNK), b""):
            digest.update(chunk)
    return digest.hexdigest()


# ------------------------------------------------------------------------------------------ writer
def _iter_capsule_files(src_dir: Path) -> list[tuple[str, Path]]:
    if src_dir.is_symlink() or not src_dir.is_dir():
        raise ValidationFailedError("capsule source must be a real directory")
    found: list[tuple[str, Path]] = []
    for dirpath, dirnames, filenames in os.walk(src_dir, followlinks=False):
        base = Path(dirpath)
        for name in list(dirnames):
            sub = base / name
            if sub.is_symlink() or sub.is_junction():
                raise ValidationFailedError(f"symlinked directory in capsule: {sub.relative_to(src_dir).as_posix()}")
        for name in filenames:
            full = base / name
            rel = full.relative_to(src_dir).as_posix()
            mode = full.lstat().st_mode
            if stat.S_ISLNK(mode) or not stat.S_ISREG(mode):
                raise ValidationFailedError(f"capsule entry is not a regular file: {rel}")
            problem = path_problem(rel)
            if problem is not None:
                raise ValidationFailedError(f"unsafe capsule path {rel!r}: {problem}")
            found.append((rel, full))
    found.sort(key=lambda item: item[0])
    names = [rel for rel, _ in found]
    if layout.MANIFEST not in names or layout.CHECKSUMS not in names:
        raise ValidationFailedError("not a capsule directory: manifest.json and checksums.sha256 are required")
    folded = [n.casefold() for n in names]
    if len(set(folded)) != len(folded):
        raise ValidationFailedError("capsule contains paths that differ only by case")
    return found


def write_bcz(src_dir: Path, out_path: Path, *, compression: Compression = "deflate") -> str:
    """Pack a capsule directory into a deterministic ``.bcz`` and return its SHA-256 (hex).

    The archive is written to ``<out_path>.tmp`` and atomically renamed. Entry order, timestamps,
    permissions and metadata are fixed, so identical directories give identical bytes.
    """
    files = _iter_capsule_files(Path(src_dir))
    out_path = Path(out_path)
    out_path.parent.mkdir(parents=True, exist_ok=True)
    tmp = out_path.with_name(out_path.name + ".tmp")
    method = zipfile.ZIP_DEFLATED if compression == "deflate" else zipfile.ZIP_STORED
    try:
        with open(tmp, "wb") as raw, zipfile.ZipFile(raw, "w", compression=method, allowZip64=True) as zf:
            for rel, full in files:
                info = zipfile.ZipInfo(rel, date_time=FIXED_DATE_TIME)
                info.compress_type = method
                info.create_system = _UNIX
                info.external_attr = FILE_MODE << 16
                info.file_size = full.stat().st_size
                with open(full, "rb") as src, zf.open(info, "w") as dst:
                    for chunk in iter(lambda: src.read(_CHUNK), b""):
                        dst.write(chunk)
        os.replace(tmp, out_path)
    finally:
        if tmp.exists():
            tmp.unlink()
    return file_sha256(out_path)


# ------------------------------------------------------------------------------------------ readers
@dataclass
class ScanResult:
    names: list[str] = field(default_factory=list)
    issues: list[CapsuleIssue] = field(default_factory=list)
    entry_count: int = 0
    declared_total: int = 0


def _issue(code: str, message: str, path: str | None = None) -> CapsuleIssue:
    return CapsuleIssue(code=code, severity="error", path=path, message=message)


def _safe_display(name: str) -> str:
    """Printable, bounded rendering of an untrusted entry name for issue reports."""
    cleaned = "".join(ch if 32 <= ord(ch) < 127 else "?" for ch in name)
    return cleaned[:200]


class ZipCapsuleReader:
    """Reads a ``.bcz`` with limits. Call :meth:`scan` before reading entries."""

    def __init__(self, zf: zipfile.ZipFile, limits: CapsuleLimits) -> None:
        self._zf = zf
        self._limits = limits
        self._infos: dict[str, zipfile.ZipInfo] = {}

    def scan(self) -> ScanResult:
        limits = self._limits
        result = ScanResult()
        infos = self._zf.infolist()
        result.entry_count = len(infos)
        if len(infos) > limits.max_entries:
            result.issues.append(_issue("TOO_MANY_ENTRIES", f"archive has more than {limits.max_entries} entries"))
            return result
        seen: set[str] = set()
        for info in infos:
            name = info.filename
            shown = _safe_display(info.orig_filename)
            if "\x00" in info.orig_filename or "\\" in info.orig_filename:
                result.issues.append(_issue("UNSAFE_PATH", "NUL byte or backslash in entry name", shown))
                continue
            if info.flag_bits & 0x1:
                result.issues.append(_issue("ENCRYPTED_ENTRY", "encrypted entries are not supported", shown))
                continue
            mode = (info.external_attr >> 16) & 0xFFFF
            ftype = stat.S_IFMT(mode)
            is_dir = name.endswith("/")
            if info.create_system == _UNIX and ftype not in (0, stat.S_IFREG, stat.S_IFDIR):
                kind = "symlink" if ftype == stat.S_IFLNK else "special file"
                result.issues.append(_issue("SPECIAL_ENTRY", f"{kind} entries are not allowed", shown))
                continue
            if is_dir:
                problem = dir_problem(name.rstrip("/"))
                if problem is not None:
                    result.issues.append(_issue("UNSAFE_PATH", problem, shown))
                continue
            if ftype == stat.S_IFDIR:
                result.issues.append(_issue("SPECIAL_ENTRY", "directory flagged entry without trailing slash", shown))
                continue
            problem = path_problem(name)
            if problem is not None:
                result.issues.append(_issue("UNSAFE_PATH", problem, shown))
                continue
            key = name.casefold()
            if key in seen:
                result.issues.append(_issue("DUPLICATE_ENTRY", "duplicate entry name", shown))
                continue
            seen.add(key)
            if info.compress_type not in (zipfile.ZIP_STORED, zipfile.ZIP_DEFLATED):
                result.issues.append(_issue("UNSUPPORTED_COMPRESSION", "only stored/deflated entries", shown))
                continue
            if info.file_size > limits.max_file_bytes:
                result.issues.append(_issue("ENTRY_TOO_LARGE", "entry exceeds the per-file limit", shown))
                continue
            if info.file_size > limits.ratio_min_bytes and info.file_size > limits.max_ratio * max(
                info.compress_size, 1
            ):
                result.issues.append(_issue("SUSPICIOUS_RATIO", "compression ratio exceeds the limit", shown))
                continue
            result.declared_total += info.file_size
            self._infos[name] = info
            result.names.append(name)
        if result.declared_total > limits.max_total_bytes:
            result.issues.append(_issue("ARCHIVE_TOO_LARGE", "expanded size exceeds the archive limit"))
        result.names.sort()
        return result

    def _stream(self, name: str, limit: int) -> Iterator[bytes]:
        info = self._infos.get(name)
        if info is None:
            raise CapsuleReadError("MISSING_FILE", "entry not available")
        cap = min(limit, info.file_size)
        total = 0
        try:
            with self._zf.open(info, "r") as fh:
                while True:
                    chunk = fh.read(_CHUNK)
                    if not chunk:
                        break
                    total += len(chunk)
                    if total > cap:
                        raise CapsuleReadError("ENTRY_TOO_LARGE", "entry expands beyond its declared size or limit")
                    yield chunk
        except (zipfile.BadZipFile, zlib.error, EOFError, OSError, RuntimeError, NotImplementedError) as exc:
            raise CapsuleReadError("CORRUPT_ENTRY", f"entry is corrupt ({type(exc).__name__})") from exc
        if total != info.file_size:
            raise CapsuleReadError("CORRUPT_ENTRY", "entry size differs from its header")

    def digest(self, name: str) -> tuple[str, int]:
        h = hashlib.sha256()
        size = 0
        for chunk in self._stream(name, self._limits.max_file_bytes):
            h.update(chunk)
            size += len(chunk)
        return h.hexdigest(), size

    def read(self, name: str, limit: int) -> bytes:
        info = self._infos.get(name)
        if info is not None and info.file_size > limit:
            raise CapsuleReadError("DOCUMENT_TOO_LARGE", "document exceeds the parse limit")
        return b"".join(self._stream(name, limit))

    def copy_to(self, name: str, dst: BinaryIO) -> tuple[str, int]:
        h = hashlib.sha256()
        size = 0
        for chunk in self._stream(name, self._limits.max_file_bytes):
            h.update(chunk)
            size += len(chunk)
            dst.write(chunk)
        return h.hexdigest(), size


class DirCapsuleReader:
    """Reads a capsule directory export with the same rules (no symlinks, portable paths, limits)."""

    def __init__(self, root: Path, limits: CapsuleLimits) -> None:
        self._root = root
        self._limits = limits
        self._paths: dict[str, Path] = {}

    def scan(self) -> ScanResult:
        limits = self._limits
        result = ScanResult()
        seen: set[str] = set()
        for dirpath, dirnames, filenames in os.walk(self._root, followlinks=False):
            base = Path(dirpath)
            for name in list(dirnames):
                sub = base / name
                rel = sub.relative_to(self._root).as_posix()
                if sub.is_symlink() or sub.is_junction():
                    result.issues.append(_issue("SPECIAL_ENTRY", "symlinked directory", _safe_display(rel)))
                    dirnames.remove(name)
                    continue
                problem = dir_problem(rel)
                if problem is not None:
                    result.issues.append(_issue("UNSAFE_PATH", problem, _safe_display(rel)))
                    dirnames.remove(name)
            for name in filenames:
                full = base / name
                rel = full.relative_to(self._root).as_posix()
                shown = _safe_display(rel)
                result.entry_count += 1
                if result.entry_count > limits.max_entries:
                    result.issues.append(_issue("TOO_MANY_ENTRIES", f"more than {limits.max_entries} files"))
                    return result
                st = full.lstat()
                if stat.S_ISLNK(st.st_mode) or not stat.S_ISREG(st.st_mode):
                    result.issues.append(_issue("SPECIAL_ENTRY", "symlink or special file", shown))
                    continue
                problem = path_problem(rel)
                if problem is not None:
                    result.issues.append(_issue("UNSAFE_PATH", problem, shown))
                    continue
                key = rel.casefold()
                if key in seen:
                    result.issues.append(_issue("DUPLICATE_ENTRY", "paths differ only by case", shown))
                    continue
                seen.add(key)
                if st.st_size > limits.max_file_bytes:
                    result.issues.append(_issue("ENTRY_TOO_LARGE", "file exceeds the per-file limit", shown))
                    continue
                result.declared_total += st.st_size
                self._paths[rel] = full
                result.names.append(rel)
        if result.declared_total > limits.max_total_bytes:
            result.issues.append(_issue("ARCHIVE_TOO_LARGE", "capsule exceeds the total size limit"))
        result.names.sort()
        return result

    def _stream(self, name: str, limit: int) -> Iterator[bytes]:
        path = self._paths.get(name)
        if path is None:
            raise CapsuleReadError("MISSING_FILE", "file not available")
        total = 0
        try:
            with open(path, "rb") as fh:
                for chunk in iter(lambda: fh.read(_CHUNK), b""):
                    total += len(chunk)
                    if total > limit:
                        raise CapsuleReadError("ENTRY_TOO_LARGE", "file exceeds the limit")
                    yield chunk
        except OSError as exc:
            raise CapsuleReadError("CORRUPT_ENTRY", f"file unreadable ({type(exc).__name__})") from exc

    def digest(self, name: str) -> tuple[str, int]:
        h = hashlib.sha256()
        size = 0
        for chunk in self._stream(name, self._limits.max_file_bytes):
            h.update(chunk)
            size += len(chunk)
        return h.hexdigest(), size

    def read(self, name: str, limit: int) -> bytes:
        path = self._paths.get(name)
        if path is not None and path.stat().st_size > limit:
            raise CapsuleReadError("DOCUMENT_TOO_LARGE", "document exceeds the parse limit")
        return b"".join(self._stream(name, limit))
