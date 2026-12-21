# SPDX-License-Identifier: Apache-2.0
"""PDF inspection with pypdf: never executes JavaScript, bounds pages and object-graph walks.

Active content (JavaScript, Launch actions, embedded files, RichMedia, XFA forms) is rejected at
intake: it cannot be scanned reliably and is never needed to describe a bug.
"""

from __future__ import annotations

import logging
from pathlib import Path
from typing import Any

from pypdf import PdfReader
from pypdf.errors import PdfReadError, PyPdfError
from pypdf.generic import ArrayObject, DictionaryObject, IndirectObject, NameObject

from bugclone_media.errors import MediaRejectedError

MAX_PAGES = 500
MAX_TEXT_PAGES = 50
MAX_OBJECTS_WALKED = 200_000
ACTIVE_NAMES = frozenset({"/JavaScript", "/JS", "/Launch", "/EmbeddedFile", "/EmbeddedFiles", "/RichMedia", "/XFA"})

logging.getLogger("pypdf").setLevel(logging.ERROR)


def _open(path: Path) -> PdfReader:
    try:
        reader = PdfReader(str(path), strict=False)
    except (PdfReadError, PyPdfError, ValueError, KeyError, TypeError, OSError, RecursionError) as exc:
        raise MediaRejectedError("corrupt_pdf", f"PDF structure cannot be read ({type(exc).__name__})") from exc
    if reader.is_encrypted:
        raise MediaRejectedError("encrypted_pdf", "encrypted PDFs cannot be scanned; upload an unencrypted copy")
    return reader


def _active_content(reader: PdfReader) -> set[str]:
    found: set[str] = set()
    seen: set[tuple[int, int]] = set()
    stack: list[Any] = [reader.trailer]
    walked = 0
    while stack:
        node = stack.pop()
        if isinstance(node, IndirectObject):
            key = (node.idnum, node.generation)
            if key in seen:
                continue
            seen.add(key)
            try:
                node = node.get_object()
            except (PdfReadError, PyPdfError, ValueError, KeyError, TypeError, OSError, RecursionError):
                continue
        walked += 1
        if walked > MAX_OBJECTS_WALKED:
            raise MediaRejectedError("pdf_too_complex", f"PDF object graph exceeds {MAX_OBJECTS_WALKED} objects")
        if isinstance(node, DictionaryObject):
            for name, value in node.items():
                if name in ACTIVE_NAMES:
                    found.add(str(name))
                if isinstance(value, NameObject) and value in ACTIVE_NAMES:
                    found.add(str(value))
                if name not in ("/Parent", "/P"):
                    stack.append(value)
        elif isinstance(node, ArrayObject):
            stack.extend(node)
    return found


def inspect_pdf(path: Path, *, max_pages: int = MAX_PAGES) -> dict[str, Any]:
    """Validate a PDF and return metadata (pages, version, truncation, text presence)."""
    path = Path(path)
    size = path.stat().st_size
    with path.open("rb") as fh:
        head = fh.read(1024)
        fh.seek(max(0, size - 2048))
        tail = fh.read()
    version = head.split(b"%PDF-", 1)[1][:3].decode("ascii", "replace") if b"%PDF-" in head else None
    truncated = b"%%EOF" not in tail
    reader = _open(path)
    try:
        pages = len(reader.pages)
    except (PdfReadError, PyPdfError, ValueError, KeyError, TypeError, RecursionError) as exc:
        raise MediaRejectedError("corrupt_pdf", f"PDF page tree cannot be read ({type(exc).__name__})") from exc
    if pages == 0:
        raise MediaRejectedError("corrupt_pdf", "PDF has no readable pages")
    if pages > max_pages:
        raise MediaRejectedError("too_many_pages", f"PDF has {pages} pages; limit is {max_pages}")
    active = _active_content(reader)
    if active:
        raise MediaRejectedError(
            "pdf_active_content",
            "PDF contains active or embedded content (" + ", ".join(sorted(active)) + "); remove it and upload again",
        )
    return {"pages": pages, "pdf_version": version, "truncated": truncated, "size_bytes": size}


def extract_pdf_text(path: Path, *, max_pages: int = MAX_TEXT_PAGES) -> tuple[list[tuple[int, str]], bool]:
    """Raw page texts (1-based page numbers) for the first ``max_pages`` pages and a truncation flag.

    Callers must sanitize the text before it leaves the worker.
    """
    reader = _open(Path(path))
    texts: list[tuple[int, str]] = []
    total = len(reader.pages)
    for number, page in enumerate(reader.pages[:max_pages], start=1):
        try:
            text = page.extract_text() or ""
        except (PdfReadError, PyPdfError, ValueError, KeyError, TypeError, RecursionError, ZeroDivisionError):
            text = ""
        texts.append((number, text))
    return texts, total > max_pages
