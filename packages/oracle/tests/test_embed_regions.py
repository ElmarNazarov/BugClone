# SPDX-License-Identifier: Apache-2.0
"""EMBED region extraction used by the capsule test renderers (FR-36): exactly one region or a hard error."""

from __future__ import annotations

import sys
import uuid
from collections.abc import Iterator
from pathlib import Path

import pytest

from bugclone_oracle.render._embed import embedded_source


@pytest.fixture
def package(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Iterator[tuple[str, Path]]:
    """A throw-away importable package (unique name, so no cached module or resource reader is reused)."""
    name = f"bc_embed_{uuid.uuid4().hex}"
    root = tmp_path / name
    root.mkdir()
    (root / "__init__.py").write_text("", encoding="utf-8")
    monkeypatch.syspath_prepend(str(tmp_path))
    yield name, root
    sys.modules.pop(name, None)


@pytest.mark.req("FR-36")
def test_region_is_extracted_with_crlf_normalised(package: tuple[str, Path]) -> None:
    (package[1] / "mod.py").write_bytes(
        b"import os\r\n# --- BEGIN EMBED: demo ---\r\n\r\nX = 1\r\nY = 2\r\n\r\n# --- END EMBED: demo ---\r\ntail\r\n"
    )
    assert embedded_source(package[0], "mod.py", "demo") == "X = 1\nY = 2\n"


@pytest.mark.req("FR-36")
def test_region_with_custom_comment_marker(package: tuple[str, Path]) -> None:
    (package[1] / "rt.ts").write_text(
        "// --- BEGIN EMBED: ts ---\nexport const a = 1;\n// --- END EMBED: ts ---\n", encoding="utf-8"
    )
    assert embedded_source(package[0], "rt.ts", "ts", comment="//") == "export const a = 1;\n"
    with pytest.raises(RuntimeError, match="exactly one EMBED region 'ts'"):
        embedded_source(package[0], "rt.ts", "ts")


@pytest.mark.req("FR-36")
@pytest.mark.parametrize(
    "text",
    [
        "X = 1\n",
        "# --- BEGIN EMBED: demo ---\nX = 1\n",
        "X = 1\n# --- END EMBED: demo ---\n",
        "# --- BEGIN EMBED: demo ---\nX\n# --- END EMBED: demo ---\n# --- BEGIN EMBED: demo ---\nY\n"
        "# --- END EMBED: demo ---\n",
    ],
    ids=["missing", "no-end", "no-begin", "duplicate"],
)
def test_missing_or_duplicate_region_is_an_error(package: tuple[str, Path], text: str) -> None:
    (package[1] / "mod.py").write_text(text, encoding="utf-8")
    with pytest.raises(RuntimeError, match=r"mod\.py must contain exactly one EMBED region 'demo'"):
        embedded_source(package[0], "mod.py", "demo")
