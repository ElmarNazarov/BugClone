# SPDX-License-Identifier: Apache-2.0
"""Streaming multipart parsing for uploads (FR-03, TH-05).

The request body is parsed incrementally with ``python_multipart``; the single ``file`` part is written
to a private temporary file under ``{home}/tmp`` while its SHA-256 is computed, and the per-file limit is
enforced *while streaming* (the connection is not drained into memory or disk past the limit). Small
text fields (``role``, ``media_type``) are kept in memory with a strict size cap.
"""

from __future__ import annotations

import asyncio
import contextlib
import hashlib
import os
import secrets
from dataclasses import dataclass, field
from pathlib import Path
from typing import IO

from python_multipart.multipart import MultipartParser, parse_options_header
from starlette.requests import ClientDisconnect, Request

from bugclone_api.errors import InvalidRequestError, PayloadTooLargeError, UnsupportedMediaError

MAX_FIELD_BYTES = 4096
MAX_FIELDS = 16
MULTIPART_OVERHEAD = 64 * 1024
FILE_FIELD = "file"


@dataclass
class ParsedUpload:
    path: Path
    sha256: str
    size: int
    filename: str | None
    content_type: str | None
    fields: dict[str, str] = field(default_factory=dict)

    def cleanup(self) -> None:
        with contextlib.suppress(OSError):
            self.path.unlink(missing_ok=True)


def _disposition(headers: dict[str, bytes]) -> tuple[str | None, str | None]:
    raw = headers.get("content-disposition")
    if raw is None:
        return None, None
    _value, params = parse_options_header(raw)
    name = params.get(b"name")
    filename = params.get(b"filename")
    return (
        name.decode("utf-8", errors="replace") if name is not None else None,
        filename.decode("utf-8", errors="replace") if filename is not None else None,
    )


def _open_private(target: Path) -> IO[bytes]:
    target.parent.mkdir(parents=True, exist_ok=True)
    fd = os.open(target, os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_BINARY", 0), 0o600)
    return os.fdopen(fd, "wb")


async def spool_multipart(request: Request, *, tmp_dir: Path, max_file_bytes: int) -> ParsedUpload:
    content_type = request.headers.get("content-type", "")
    ctype, params = parse_options_header(content_type)
    if ctype != b"multipart/form-data" or b"boundary" not in params:
        raise UnsupportedMediaError("uploads must be multipart/form-data with a 'file' part")
    declared = request.headers.get("content-length")
    if declared is not None and declared.isdigit() and int(declared) > max_file_bytes + MULTIPART_OVERHEAD:
        raise PayloadTooLargeError(
            "upload exceeds the per-file limit", details={"limit_bytes": max_file_bytes, "declared": int(declared)}
        )
    target = tmp_dir / f"upload-{secrets.token_hex(16)}.part"
    handle = await asyncio.to_thread(_open_private, target)

    headers: dict[str, bytes] = {}
    header_field = bytearray()
    header_value = bytearray()
    current: dict[str, object] = {"kind": None, "name": None, "buffer": bytearray()}
    fields: dict[str, str] = {}
    digest = hashlib.sha256()
    file_info: dict[str, object] = {"seen": False, "size": 0, "filename": None, "content_type": None}
    errors: list[Exception] = []

    def on_part_begin() -> None:
        headers.clear()
        current.update(kind=None, name=None, buffer=bytearray())

    def on_header_field(data: bytes, start: int, end: int) -> None:
        header_field.extend(data[start:end])

    def on_header_value(data: bytes, start: int, end: int) -> None:
        header_value.extend(data[start:end])

    def on_header_end() -> None:
        headers[header_field.decode("latin-1").lower()] = bytes(header_value)
        header_field.clear()
        header_value.clear()

    def on_headers_finished() -> None:
        name, filename = _disposition(headers)
        if name == FILE_FIELD and filename is not None:
            if file_info["seen"]:
                errors.append(InvalidRequestError("exactly one 'file' part is allowed"))
                return
            file_info["seen"] = True
            file_info["filename"] = filename
            raw_type = headers.get("content-type")
            file_info["content_type"] = raw_type.decode("latin-1")[:200] if raw_type else None
            current["kind"] = "file"
        elif name is not None and filename is None:
            if len(fields) >= MAX_FIELDS:
                errors.append(InvalidRequestError("too many form fields"))
                return
            current["kind"] = "field"
            current["name"] = name[:100]
        else:
            current["kind"] = "ignored"

    def on_part_data(data: bytes, start: int, end: int) -> None:
        if errors:
            return
        chunk = data[start:end]
        kind = current["kind"]
        if kind == "file":
            size = int(file_info["size"]) + len(chunk)  # type: ignore[call-overload]
            if size > max_file_bytes:
                errors.append(
                    PayloadTooLargeError("upload exceeds the per-file limit", details={"limit_bytes": max_file_bytes})
                )
                return
            file_info["size"] = size
            digest.update(chunk)
            handle.write(chunk)
        elif kind == "field":
            buffer = current["buffer"]
            assert isinstance(buffer, bytearray)
            if len(buffer) + len(chunk) > MAX_FIELD_BYTES:
                errors.append(InvalidRequestError("form field too large"))
                return
            buffer.extend(chunk)

    def on_part_end() -> None:
        if current["kind"] == "field" and not errors:
            buffer = current["buffer"]
            assert isinstance(buffer, bytearray)
            fields[str(current["name"])] = buffer.decode("utf-8", errors="replace").strip()

    parser = MultipartParser(
        params[b"boundary"],
        callbacks={
            "on_part_begin": on_part_begin,
            "on_header_field": on_header_field,
            "on_header_value": on_header_value,
            "on_header_end": on_header_end,
            "on_headers_finished": on_headers_finished,
            "on_part_data": on_part_data,
            "on_part_end": on_part_end,
        },
    )
    total_limit = max_file_bytes + MULTIPART_OVERHEAD
    total = 0
    try:
        try:
            async for chunk in request.stream():
                total += len(chunk)
                if total > total_limit:
                    raise PayloadTooLargeError(
                        "upload exceeds the per-file limit", details={"limit_bytes": max_file_bytes}
                    )
                parser.write(chunk)
                if errors:
                    raise errors[0]
            parser.finalize()
        except ClientDisconnect as exc:
            raise InvalidRequestError("client disconnected during upload") from exc
        except ValueError as exc:  # python_multipart raises ValueError subclasses on malformed bodies
            raise InvalidRequestError("malformed multipart body") from exc
        if errors:
            raise errors[0]
        if not file_info["seen"]:
            raise InvalidRequestError("missing 'file' part")
    except BaseException:
        handle.close()
        with contextlib.suppress(OSError):
            target.unlink(missing_ok=True)
        raise
    handle.close()
    return ParsedUpload(
        path=target,
        sha256=digest.hexdigest(),
        size=int(file_info["size"]),  # type: ignore[call-overload]
        filename=file_info["filename"] if isinstance(file_info["filename"], str) else None,
        content_type=file_info["content_type"] if isinstance(file_info["content_type"], str) else None,
        fields=fields,
    )
