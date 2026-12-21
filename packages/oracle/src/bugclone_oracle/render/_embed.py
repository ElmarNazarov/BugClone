# SPDX-License-Identifier: Apache-2.0
"""Extraction of the EMBED regions that renderers copy verbatim into generated capsule tests."""

from __future__ import annotations

from importlib.resources import files


def embedded_source(package: str, filename: str, marker: str, *, comment: str = "#") -> str:
    """Text between ``<comment> --- BEGIN EMBED: <marker> ---`` and ``<comment> --- END EMBED: <marker> ---``."""
    text = files(package).joinpath(filename).read_text(encoding="utf-8").replace("\r\n", "\n")
    begin, end = f"{comment} --- BEGIN EMBED: {marker} ---\n", f"{comment} --- END EMBED: {marker} ---"
    if text.count(begin) != 1 or text.count(end) != 1:
        raise RuntimeError(f"{filename} must contain exactly one EMBED region {marker!r}")
    start, stop = text.index(begin) + len(begin), text.index(end)
    return text[start:stop].strip("\n") + "\n"
