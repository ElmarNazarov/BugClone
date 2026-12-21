# SPDX-License-Identifier: Apache-2.0
"""Deterministic serialization helpers (byte-identical output for identical inputs)."""

from __future__ import annotations

import hashlib
import json
import re
from typing import Any

import yaml
from pydantic import BaseModel

from bugclone_capsule.layout import CHECKSUMS, path_problem

_CHECKSUM_LINE = re.compile(r"^([0-9a-f]{64})  (\S(?:.*\S)?)$")


def jsonable(value: Any) -> Any:
    if isinstance(value, BaseModel):
        return value.model_dump(mode="json")
    if isinstance(value, list):
        return [jsonable(v) for v in value]
    return value


def json_bytes(value: Any) -> bytes:
    """Pretty, sorted, UTF-8 JSON with a trailing newline."""
    text = json.dumps(jsonable(value), indent=2, sort_keys=True, ensure_ascii=False, allow_nan=False)
    return (text + "\n").encode("utf-8")


class _NoAliasDumper(yaml.SafeDumper):
    """Safe dumper that never emits anchors/aliases (readers reject them)."""

    def ignore_aliases(self, data: Any) -> bool:
        return True


class _NoAliasLoader(yaml.SafeLoader):
    """Safe loader that rejects anchors/aliases (alias expansion bombs) in untrusted capsule YAML."""

    def compose_node(self, parent: Any, index: Any) -> Any:  # type: ignore[override]
        if self.check_event(yaml.AliasEvent):
            raise yaml.YAMLError("YAML aliases are not allowed in capsule documents")
        return super().compose_node(parent, index)


def yaml_bytes(value: Any) -> bytes:
    """Sorted block-style YAML (safe dumper only, no aliases)."""
    text = yaml.dump(
        jsonable(value),
        Dumper=_NoAliasDumper,
        sort_keys=True,
        allow_unicode=True,
        default_flow_style=False,
        width=120,
    )
    return text.encode("utf-8")


def load_yaml(data: bytes) -> Any:
    """Parse untrusted YAML: safe types only, aliases rejected. Raises ``yaml.YAMLError``."""
    return yaml.load(data.decode("utf-8"), Loader=_NoAliasLoader)  # noqa: S506 - SafeLoader subclass


def text_bytes(text: str) -> bytes:
    """UTF-8 bytes with normalized LF line endings."""
    return text.replace("\r\n", "\n").replace("\r", "\n").encode("utf-8")


def sha256_hex(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def render_checksums(entries: dict[str, str]) -> bytes:
    """``sha256sum``-compatible listing, sorted by path: ``<hex>  <path>\\n``."""
    lines = [f"{digest}  {path}\n" for path, digest in sorted(entries.items())]
    return "".join(lines).encode("utf-8")


class ChecksumParseError(ValueError):
    pass


def parse_checksums(data: bytes) -> dict[str, str]:
    """Parse ``checksums.sha256``. Raises :class:`ChecksumParseError` on malformed or unsafe lines."""
    try:
        text = data.decode("utf-8")
    except UnicodeDecodeError as exc:
        raise ChecksumParseError("checksums.sha256 is not UTF-8") from exc
    out: dict[str, str] = {}
    for lineno, raw in enumerate(text.split("\n"), start=1):
        if raw == "":
            continue
        match = _CHECKSUM_LINE.match(raw)
        if match is None:
            raise ChecksumParseError(f"malformed checksum line {lineno}")
        digest, path = match.group(1), match.group(2)
        problem = path_problem(path)
        if problem is not None or path == CHECKSUMS:
            raise ChecksumParseError(f"unsafe path on checksum line {lineno}: {problem or 'self reference'}")
        if path in out:
            raise ChecksumParseError(f"duplicate path on checksum line {lineno}")
        out[path] = digest
    return out
