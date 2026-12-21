# SPDX-License-Identifier: Apache-2.0
"""Canonical JSON and hashing helpers.

Canonical JSON: UTF-8, object keys sorted, no insignificant whitespace, no NaN/Infinity.
Spec hashes, scope hashes, candidate hashes and capsule manifest hashes are all ``sha256:<hex>``
over canonical JSON, so every component (Python, Rust, TypeScript) can recompute them.
"""

from __future__ import annotations

import hashlib
import json
from typing import Any

from pydantic import BaseModel


def to_jsonable(value: Any) -> Any:
    if isinstance(value, BaseModel):
        return value.model_dump(mode="json", by_alias=True, exclude_none=False)
    return value


def canonical_json(value: Any) -> str:
    return json.dumps(
        to_jsonable(value),
        sort_keys=True,
        separators=(",", ":"),
        ensure_ascii=False,
        allow_nan=False,
    )


def sha256_hex(data: bytes | str) -> str:
    if isinstance(data, str):
        data = data.encode("utf-8")
    return hashlib.sha256(data).hexdigest()


def content_hash(value: Any) -> str:
    """``sha256:<hex>`` of the canonical JSON form of ``value``."""
    return "sha256:" + sha256_hex(canonical_json(value))


def file_sha256(path: str) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as fh:
        for chunk in iter(lambda: fh.read(1024 * 1024), b""):
            h.update(chunk)
    return h.hexdigest()


def strip_prefix(digest: str) -> str:
    return digest.split(":", 1)[1] if digest.startswith("sha256:") else digest
