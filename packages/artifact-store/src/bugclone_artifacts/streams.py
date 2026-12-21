# SPDX-License-Identifier: Apache-2.0
"""Streaming helpers: bounded spooling with incremental SHA-256 (NFR-08, FR-04)."""

from __future__ import annotations

import asyncio
import hashlib
import inspect
from collections.abc import AsyncIterable, AsyncIterator, Iterable
from dataclasses import dataclass
from typing import IO, Any

from bugclone_artifacts.errors import PayloadTooLargeError

CHUNK_SIZE = 1024 * 1024
WRITE_BUFFER = 1024 * 1024


UploadSource = AsyncIterable[bytes] | Iterable[bytes] | bytes | bytearray | memoryview | Any


def _as_bytes(chunk: object) -> bytes:
    if isinstance(chunk, bytes):
        return chunk
    if isinstance(chunk, bytearray | memoryview):
        return bytes(chunk)
    raise TypeError("upload streams must yield bytes")


async def iter_source(source: UploadSource, chunk_size: int = CHUNK_SIZE) -> AsyncIterator[bytes]:
    """Normalize bytes, (async) iterables of bytes and (async) file-like objects to an async iterator."""
    if isinstance(source, bytes | bytearray | memoryview):
        data = bytes(source)
        for i in range(0, len(data), chunk_size):
            yield data[i : i + chunk_size]
        return
    if hasattr(source, "__aiter__"):
        async for chunk in source:
            yield _as_bytes(chunk)
        return
    if isinstance(source, str):
        raise TypeError("upload streams must yield bytes, not str")
    read = getattr(source, "read", None)
    if read is not None and callable(read):
        is_async = inspect.iscoroutinefunction(read)
        while True:
            result = read(chunk_size) if is_async else await asyncio.to_thread(read, chunk_size)
            if inspect.isawaitable(result):
                result = await result
            chunk = _as_bytes(result)
            if not chunk:
                return
            yield chunk
    if hasattr(source, "__iter__"):
        for chunk in source:
            yield _as_bytes(chunk)
        return
    raise TypeError("unsupported upload stream type")


@dataclass
class SpoolResult:
    sha256: str
    size: int


async def spool_to_file(source: UploadSource, fh: IO[bytes], max_bytes: int) -> SpoolResult:
    """Copy ``source`` into ``fh`` hashing as it goes; raise ``PayloadTooLargeError`` as soon as the
    stream passes ``max_bytes`` (the caller discards the partial file)."""
    hasher = hashlib.sha256()
    size = 0
    buffer = bytearray()
    async for chunk in iter_source(source):
        if not chunk:
            continue
        size += len(chunk)
        if size > max_bytes:
            raise PayloadTooLargeError(max_bytes, received_at_least=size)
        hasher.update(chunk)
        buffer.extend(chunk)
        if len(buffer) >= WRITE_BUFFER:
            await asyncio.to_thread(fh.write, bytes(buffer))
            buffer.clear()
    if buffer:
        await asyncio.to_thread(fh.write, bytes(buffer))
    await asyncio.to_thread(fh.flush)
    return SpoolResult(sha256=hasher.hexdigest(), size=size)
