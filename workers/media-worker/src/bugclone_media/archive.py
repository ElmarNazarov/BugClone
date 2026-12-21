# SPDX-License-Identifier: Apache-2.0
"""Safe archive inspection and extraction (T-02, TH-06).

Every limit is checked on the central directory *before* any byte is written and again while
streaming, because headers can lie. Rejected entries: ``..`` segments, absolute and drive paths,
UNC paths, Windows device names, alternate data streams, trailing dots/spaces, case-insensitive
duplicates, symlinks/hardlinks/devices, encrypted entries, unusual compression methods, nested
archives (unless allowed) and ratio/size bombs. A failed extraction leaves no partial files behind.
"""

from __future__ import annotations

import os
import shutil
import stat
import tarfile
import zipfile
from dataclasses import dataclass, field
from pathlib import Path, PurePosixPath

from bugclone_domain.models.policy import UploadLimits
from bugclone_media.errors import UnsafeArchiveError

MIB = 1024 * 1024
CHUNK = 1024 * 1024
#: Expansion ratio above which an entry larger than ``RATIO_MIN_BYTES`` is treated as a bomb.
MAX_COMPRESSION_RATIO = 200
RATIO_MIN_BYTES = 1 * MIB
MAX_NAME_LENGTH = 1024
MAX_PATH_DEPTH = 64

NESTED_ARCHIVE_EXTENSIONS = frozenset(
    {
        ".zip", ".jar", ".war", ".ear", ".apk", ".aab", ".ipa", ".xpi", ".crx", ".nupkg", ".whl", ".egg",
        ".tar", ".tgz", ".tbz", ".tbz2", ".txz", ".gz", ".bz2", ".xz", ".zst", ".7z", ".rar", ".cab", ".iso",
    }
)  # fmt: skip
_ARCHIVE_MAGIC = (
    b"PK\x03\x04",
    b"PK\x05\x06",
    b"\x1f\x8b",
    b"BZh",
    b"\xfd7zXZ\x00",
    b"\x28\xb5\x2f\xfd",
    b"7z\xbc\xaf\x27\x1c",
    b"Rar!\x1a\x07",
)
_WINDOWS_DEVICES = frozenset(
    {"con", "prn", "aux", "nul", "conin$", "conout$"}
    | {f"com{i}" for i in "0123456789¹²³"}
    | {f"lpt{i}" for i in "0123456789¹²³"}
)
_FORBIDDEN_CHARS = frozenset('<>:"|?*')
_ALLOWED_ZIP_METHODS = frozenset({zipfile.ZIP_STORED, zipfile.ZIP_DEFLATED, zipfile.ZIP_BZIP2, zipfile.ZIP_LZMA})


@dataclass
class ArchiveEntry:
    name: str
    size: int
    compressed_size: int
    is_dir: bool


@dataclass
class ArchiveInventory:
    """Result of a safe inspection: normalized entry names and declared sizes."""

    format: str
    entries: list[ArchiveEntry] = field(default_factory=list)

    @property
    def file_count(self) -> int:
        return sum(1 for e in self.entries if not e.is_dir)

    @property
    def total_size(self) -> int:
        return sum(e.size for e in self.entries)

    def names(self) -> list[str]:
        return [e.name for e in self.entries if not e.is_dir]

    def has(self, predicate_suffix: str) -> bool:
        return any(
            e.name == predicate_suffix or e.name.endswith(predicate_suffix) for e in self.entries if not e.is_dir
        )


def normalize_member_name(raw: str) -> str:
    """Validate an archive member name and return it as a relative POSIX path.

    Raises :class:`UnsafeArchiveError` for anything that could escape the destination or that
    Windows would silently rewrite. Directory names keep no trailing slash.
    """
    if not raw or "\x00" in raw or len(raw) > MAX_NAME_LENGTH:
        raise UnsafeArchiveError("invalid_name", "archive entry has an empty, overlong or NUL-containing name")
    name = raw.replace("\\", "/")
    if name.startswith("/") or name.startswith("//"):
        raise UnsafeArchiveError("absolute_path", "archive entry uses an absolute path")
    if len(name) >= 2 and name[1] == ":" and name[0].isalpha():
        raise UnsafeArchiveError("absolute_path", "archive entry uses a drive-qualified path")
    parts = [p for p in name.split("/") if p not in ("", ".")]
    if not parts:
        raise UnsafeArchiveError("invalid_name", "archive entry name resolves to the archive root")
    if len(parts) > MAX_PATH_DEPTH:
        raise UnsafeArchiveError("invalid_name", "archive entry is nested too deeply")
    for part in parts:
        if part == "..":
            raise UnsafeArchiveError("path_traversal", "archive entry escapes the destination ('..' segment)")
        if any(ord(ch) < 32 for ch in part) or any(ch in _FORBIDDEN_CHARS for ch in part):
            raise UnsafeArchiveError("invalid_name", "archive entry name contains reserved characters")
        if part.endswith((" ", ".")):
            raise UnsafeArchiveError("invalid_name", "archive entry name ends with a dot or space")
        if part.split(".", 1)[0].lower() in _WINDOWS_DEVICES:
            raise UnsafeArchiveError("invalid_name", "archive entry uses a reserved device name")
    return "/".join(parts)


def _is_root(raw: str) -> bool:
    return all(p in ("", ".") for p in raw.replace("\\", "/").split("/"))


def _is_nested_archive_name(name: str) -> bool:
    lowered = name.lower()
    return any(lowered.endswith(ext) for ext in NESTED_ARCHIVE_EXTENSIONS)


def _check_totals(count: int, total: int, limits: UploadLimits) -> None:
    if count > limits.max_archive_entries:
        raise UnsafeArchiveError(
            "too_many_entries",
            f"archive has more than {limits.max_archive_entries} entries",
            details={"limit": limits.max_archive_entries},
        )
    if total > limits.max_archive_expanded_mib * MIB:
        raise UnsafeArchiveError(
            "expanded_size_exceeded",
            f"archive expands beyond {limits.max_archive_expanded_mib} MiB",
            details={"limit_mib": limits.max_archive_expanded_mib},
        )


def _zip_entry_mode(info: zipfile.ZipInfo) -> int:
    return (info.external_attr >> 16) & 0xFFFF


def _open_zip(path: Path) -> zipfile.ZipFile:
    try:
        return zipfile.ZipFile(path)
    except zipfile.BadZipFile as exc:
        raise UnsafeArchiveError(
            "corrupt_archive", "archive is not a readable zip file (corrupt or truncated)"
        ) from exc
    except (OSError, ValueError, EOFError) as exc:
        raise UnsafeArchiveError("corrupt_archive", f"archive cannot be opened: {type(exc).__name__}") from exc


def _inspect_zipfile(zf: zipfile.ZipFile, limits: UploadLimits, *, allow_nested: bool) -> ArchiveInventory:
    infos = zf.infolist()
    _check_totals(len(infos), 0, limits)
    inventory = ArchiveInventory(format="zip")
    seen: dict[str, bool] = {}
    total = 0
    for info in infos:
        is_dir = info.is_dir()
        if is_dir and _is_root(info.filename):
            inventory.entries.append(ArchiveEntry("", 0, 0, True))
            continue
        name = normalize_member_name(info.filename)
        mode = _zip_entry_mode(info)
        file_type = stat.S_IFMT(mode) if mode else 0
        if file_type == stat.S_IFLNK:
            raise UnsafeArchiveError("symlink_entry", "archive contains a symbolic link")
        if file_type not in (0, stat.S_IFREG, stat.S_IFDIR):
            raise UnsafeArchiveError("special_entry", "archive contains a device, FIFO or socket entry")
        if info.flag_bits & 0x1:
            raise UnsafeArchiveError("encrypted_entry", "archive contains encrypted entries that cannot be scanned")
        if info.compress_type not in _ALLOWED_ZIP_METHODS:
            raise UnsafeArchiveError(
                "unsupported_compression", "archive uses an unsupported compression method",
                details={"method": info.compress_type},
            )  # fmt: skip
        key = name.lower()
        if key in seen and not (is_dir and seen[key]):
            raise UnsafeArchiveError("duplicate_entry", "archive contains duplicate (case-insensitive) entry names")
        seen[key] = is_dir
        if not is_dir:
            if not allow_nested and _is_nested_archive_name(name):
                raise UnsafeArchiveError("nested_archive", "archive contains a nested archive")
            ratio = info.file_size / max(info.compress_size, 1)
            if info.file_size > RATIO_MIN_BYTES and ratio > MAX_COMPRESSION_RATIO:
                raise UnsafeArchiveError(
                    "compression_ratio_exceeded",
                    f"entry expands {ratio:.0f}x (limit {MAX_COMPRESSION_RATIO}x)",
                    details={"ratio": round(ratio), "limit": MAX_COMPRESSION_RATIO},
                )
            total += info.file_size
            _check_totals(len(infos), total, limits)
        inventory.entries.append(ArchiveEntry(name, info.file_size, info.compress_size, is_dir))
    _check_file_dir_conflicts(inventory)
    return inventory


def _check_file_dir_conflicts(inventory: ArchiveInventory) -> None:
    files = {e.name.lower() for e in inventory.entries if not e.is_dir}
    for entry in inventory.entries:
        if not entry.name:
            continue
        parts = entry.name.lower().split("/")
        for depth in range(1, len(parts)):
            if "/".join(parts[:depth]) in files:
                raise UnsafeArchiveError("duplicate_entry", "archive uses a file name as a directory")


def inspect_zip(path: Path, *, limits: UploadLimits, allow_nested: bool = True) -> ArchiveInventory:
    """Validate a zip's central directory without extracting (sizes are the declared ones)."""
    with _open_zip(Path(path)) as zf:
        return _inspect_zipfile(zf, limits, allow_nested=allow_nested)


def _prepare_destination(dest: Path) -> tuple[Path, bool]:
    dest = Path(dest)
    created = not dest.exists()
    if created:
        dest.mkdir(parents=True)
    elif not dest.is_dir():
        raise UnsafeArchiveError("destination_conflict", "extraction destination is not a directory")
    elif any(dest.iterdir()):
        raise UnsafeArchiveError("destination_conflict", "extraction destination must be empty")
    return dest.resolve(strict=True), created


def _cleanup(dest: Path, created: bool) -> None:
    if created:
        shutil.rmtree(dest, ignore_errors=True)
        return
    for child in dest.iterdir():
        if child.is_dir() and not child.is_symlink():
            shutil.rmtree(child, ignore_errors=True)
        else:
            child.unlink(missing_ok=True)


def _target(root: Path, name: str) -> Path:
    target = root.joinpath(*PurePosixPath(name).parts)
    resolved = target.resolve()
    if resolved != root and not resolved.is_relative_to(root):
        raise UnsafeArchiveError("path_traversal", "archive entry resolves outside the destination")
    return target


def safe_extract_zip(path: Path, dest: Path, *, limits: UploadLimits, allow_nested: bool = False) -> list[str]:
    """Extract ``path`` into the empty (or new) directory ``dest`` under ``limits`` (guide §6).

    Returns the extracted file names as relative POSIX paths in archive order. On any violation an
    :class:`UnsafeArchiveError` with a stable ``reason_code`` is raised and nothing is left in
    ``dest``. Nested archives are rejected unless ``allow_nested`` (they are never auto-extracted).
    """
    zf = _open_zip(Path(path))
    with zf:
        inventory = _inspect_zipfile(zf, limits, allow_nested=allow_nested)
        root, created = _prepare_destination(dest)
        budget = limits.max_archive_expanded_mib * MIB
        written_total = 0
        extracted: list[str] = []
        try:
            for info, entry in zip(zf.infolist(), inventory.entries, strict=True):
                if entry.is_dir and not entry.name:
                    continue
                target = _target(root, entry.name)
                if entry.is_dir:
                    target.mkdir(parents=True, exist_ok=True)
                    continue
                target.parent.mkdir(parents=True, exist_ok=True)
                written = _stream_member(zf, info, target, budget - written_total, allow_nested=allow_nested)
                written_total += written
                extracted.append(entry.name)
        except UnsafeArchiveError:
            _cleanup(root, created)
            raise
        except (zipfile.BadZipFile, EOFError, OSError, ValueError, NotImplementedError) as exc:
            _cleanup(root, created)
            raise UnsafeArchiveError(
                "corrupt_archive", f"archive data is corrupt or truncated ({type(exc).__name__})"
            ) from exc
        except BaseException:
            _cleanup(root, created)
            raise
    return extracted


def _stream_member(zf: zipfile.ZipFile, info: zipfile.ZipInfo, target: Path, budget: int, *, allow_nested: bool) -> int:
    written = 0
    flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_BINARY", 0) | getattr(os, "O_NOFOLLOW", 0)
    fd = os.open(target, flags, 0o600)  # extracted uploads stay private to the worker user
    with os.fdopen(fd, "wb") as out, zf.open(info) as src:
        first = True
        while True:
            chunk = src.read(CHUNK)
            if not chunk:
                break
            if first and not allow_nested and chunk.startswith(_ARCHIVE_MAGIC):
                raise UnsafeArchiveError("nested_archive", "archive contains a nested archive (detected by content)")
            first = False
            written += len(chunk)
            if written > info.file_size:
                raise UnsafeArchiveError("size_mismatch", "entry expands beyond its declared size")
            if written > budget:
                raise UnsafeArchiveError("expanded_size_exceeded", "archive expands beyond the configured limit")
            out.write(chunk)
    if written != info.file_size:
        raise UnsafeArchiveError("size_mismatch", "entry is shorter than its declared size")
    return written


def inspect_tar(path: Path, *, limits: UploadLimits, file_size: int | None = None) -> ArchiveInventory:
    """Stream through a (possibly compressed) tar and validate every member header.

    Rejects links, devices, FIFOs, traversal, duplicates and size/entry/ratio limits. Member data is
    read (to detect truncation) but not stored.
    """
    path = Path(path)
    compressed_size = file_size if file_size is not None else path.stat().st_size
    inventory = ArchiveInventory(format="tar")
    seen: set[str] = set()
    total = 0
    budget = limits.max_archive_expanded_mib * MIB
    try:
        with tarfile.open(path, mode="r|*") as tf:
            for member in tf:
                if member.isdir() and _is_root(member.name):
                    continue
                name = normalize_member_name(member.name)
                if member.issym() or member.islnk():
                    raise UnsafeArchiveError("symlink_entry", "archive contains a symbolic or hard link")
                if not (member.isfile() or member.isdir()):
                    raise UnsafeArchiveError("special_entry", "archive contains a device, FIFO or other special entry")
                key = name.lower()
                if key in seen and not member.isdir():
                    raise UnsafeArchiveError(
                        "duplicate_entry", "archive contains duplicate (case-insensitive) entry names"
                    )
                seen.add(key)
                if member.isfile():
                    total += member.size
                _check_totals(len(inventory.entries) + 1, total, limits)
                if total > budget:
                    raise UnsafeArchiveError("expanded_size_exceeded", "archive expands beyond the configured limit")
                _check_ratio(total, compressed_size)
                if member.isfile():
                    reader = tf.extractfile(member)
                    read = 0
                    if reader is not None:
                        while chunk := reader.read(CHUNK):
                            read += len(chunk)
                    if read != member.size:
                        raise UnsafeArchiveError("corrupt_archive", "tar member is truncated")
                inventory.entries.append(ArchiveEntry(name, member.size, 0, member.isdir()))
    except UnsafeArchiveError:
        raise
    except (tarfile.TarError, EOFError, OSError, ValueError) as exc:
        raise UnsafeArchiveError("corrupt_archive", f"archive is corrupt or truncated ({type(exc).__name__})") from exc
    _check_file_dir_conflicts(inventory)
    return inventory


def _check_ratio(expanded: int, compressed: int) -> None:
    ratio = expanded / max(compressed, 1)
    if expanded > RATIO_MIN_BYTES and ratio > MAX_COMPRESSION_RATIO:
        raise UnsafeArchiveError(
            "compression_ratio_exceeded",
            f"archive expands {ratio:.0f}x (limit {MAX_COMPRESSION_RATIO}x)",
            details={"ratio": round(ratio), "limit": MAX_COMPRESSION_RATIO},
        )
