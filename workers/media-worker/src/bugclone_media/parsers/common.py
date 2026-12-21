# SPDX-License-Identifier: Apache-2.0
"""Shared helpers for evidence parsers: bounded JSON loading, URL/text/attribute sanitizing."""

from __future__ import annotations

import base64
import binascii
import gzip
import io
import json
import re
from collections.abc import Iterable, Mapping
from typing import Any
from urllib.parse import parse_qsl, urlsplit, urlunsplit

from bugclone_media.errors import MediaRejectedError
from bugclone_privacy import placeholder, redact_text, scan_json

MAX_TEXT = 2000
MAX_ATTRIBUTES = 64
MAX_ATTRIBUTE_VALUE = 512
MAX_DECOMPRESSED = 256 * 1024 * 1024
QUERY_PLACEHOLDER = placeholder("query")

_UUID = re.compile(r"^[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}$")
_HEX = re.compile(r"^[0-9a-fA-F]{16,}$")
_NUMBER = re.compile(r"^\d+$")
_TOKENISH = re.compile(r"^(?=.*\d)(?=.*[A-Za-z])[A-Za-z0-9_\-]{20,}$")
_EMAILISH = re.compile(r"@")


class ParsedRecords(list):  # type: ignore[type-arg]
    """A ``list`` of parsed records that also reports truncation (NFR-18: never silent)."""

    def __init__(self, records: Iterable[Any] = (), *, truncated: bool = False, total: int | None = None) -> None:
        super().__init__(records)
        self.truncated = truncated
        self.total = total if total is not None else len(self)
        self.notes: list[str] = []


def maybe_gunzip(data: bytes, *, limit: int = MAX_DECOMPRESSED) -> bytes:
    """Transparently decompress gzip input with a hard output bound."""
    if not data.startswith(b"\x1f\x8b"):
        return data
    out = bytearray()
    try:
        with gzip.GzipFile(fileobj=io.BytesIO(data)) as gz:
            while chunk := gz.read(1024 * 1024):
                out.extend(chunk)
                if len(out) > limit:
                    raise MediaRejectedError(
                        "expanded_size_exceeded", f"compressed input expands beyond {limit // (1024 * 1024)} MiB"
                    )
    except (OSError, EOFError) as exc:
        raise MediaRejectedError("corrupt_archive", "gzip data is corrupt or truncated") from exc
    return bytes(out)


def decode_text(data: bytes | str) -> str:
    if isinstance(data, str):
        return data
    if data.startswith((b"\xff\xfe", b"\xfe\xff")):
        return data.decode("utf-16", "replace")
    return data.decode("utf-8-sig", "replace")


def load_json(data: bytes | str | Mapping[str, Any] | list[Any], *, code: str = "invalid_json") -> Any:
    """Parse JSON from bytes/str (or pass through an already parsed object) with typed errors."""
    if isinstance(data, Mapping | list):
        return data
    if isinstance(data, bytes):
        data = maybe_gunzip(data)
    text = decode_text(data)
    try:
        return json.loads(text)
    except RecursionError as exc:
        raise MediaRejectedError("json_too_deep", "JSON nesting exceeds the parser limit") from exc
    except json.JSONDecodeError as exc:
        raise MediaRejectedError(code, f"not valid JSON (line {exc.lineno}, column {exc.colno}): {exc.msg}") from exc


def load_json_lines(data: bytes | str, *, code: str = "invalid_json") -> list[Any]:
    """Parse NDJSON; blank lines are skipped, a broken line is a typed error with its line number."""
    if isinstance(data, bytes):
        data = maybe_gunzip(data)
    out: list[Any] = []
    for number, line in enumerate(decode_text(data).splitlines(), start=1):
        stripped = line.strip()
        if not stripped:
            continue
        try:
            out.append(json.loads(stripped))
        except RecursionError as exc:
            raise MediaRejectedError(
                "json_too_deep", f"JSON nesting exceeds the parser limit on line {number}"
            ) from exc
        except json.JSONDecodeError as exc:
            raise MediaRejectedError(code, f"line {number} is not valid JSON: {exc.msg}") from exc
    return out


def sanitize_text(value: Any, *, max_len: int = MAX_TEXT) -> str:
    """Privacy-redacted, length-bounded text. Truncation is marked with an ellipsis and the size."""
    text = value if isinstance(value, str) else ("" if value is None else str(value))
    if len(text) > max_len * 4:
        text = text[: max_len * 4]
    redacted = redact_text(text)
    if len(redacted) > max_len:
        return f"{redacted[:max_len]}… [truncated {len(redacted) - max_len} chars]"
    return redacted


def sanitize_url(url: Any) -> str:
    """URL without userinfo, fragment and query *values*; path secrets/PII redacted (§12.2)."""
    if not isinstance(url, str) or not url:
        return ""
    raw = url.strip()
    if raw[:5].lower() in ("data:", "blob:") or raw[:11].lower() == "javascript:":
        return raw.split(":", 1)[0].lower() + ":" + placeholder("inline-data")
    try:
        parts = urlsplit(raw)
    except ValueError:
        return sanitize_text(raw, max_len=MAX_ATTRIBUTE_VALUE)
    host = parts.hostname or ""
    netloc = host
    if parts.port is not None:
        netloc = f"{host}:{parts.port}"
    if ":" in host and not host.startswith("["):
        netloc = f"[{host}]" + (f":{parts.port}" if parts.port is not None else "")
    query = "&".join(
        f"{redact_text(name)}={QUERY_PLACEHOLDER}" if value else redact_text(name)
        for name, value in parse_qsl(parts.query, keep_blank_values=True)
    )
    path = redact_text(parts.path)
    rebuilt = urlunsplit((parts.scheme, netloc, path, query, ""))
    return rebuilt[:2048]


def _pattern_segment(segment: str) -> str:
    if not segment:
        return segment
    if _NUMBER.match(segment):
        return "{id}"
    if _UUID.match(segment):
        return "{uuid}"
    if _HEX.match(segment):
        return "{hex}"
    if _TOKENISH.match(segment) or _EMAILISH.search(segment) or segment.startswith("[REDACTED"):
        return "{value}"
    return segment


def url_pattern(url: Any) -> str:
    """Route-like pattern: ``https://shop.test/api/orders/{id}/ship?expand`` (ids, uuids, tokens folded)."""
    sanitized = sanitize_url(url)
    if not sanitized:
        return sanitized
    try:
        parts = urlsplit(sanitized)
    except ValueError:
        return sanitized
    path = "/".join(_pattern_segment(s) for s in parts.path.split("/"))
    names = sorted({name for name, _ in parse_qsl(parts.query, keep_blank_values=True)})
    return urlunsplit((parts.scheme, parts.netloc, path, "&".join(names), ""))


def url_path(url: Any) -> str:
    try:
        return urlsplit(sanitize_url(url)).path or "/"
    except ValueError:
        return "/"


def _bounded(value: Any, depth: int = 0) -> Any:
    if isinstance(value, str):
        return value if len(value) <= MAX_ATTRIBUTE_VALUE else value[:MAX_ATTRIBUTE_VALUE] + "…"
    if depth >= 4:
        return "…"
    if isinstance(value, Mapping):
        return {str(k)[:128]: _bounded(v, depth + 1) for k, v in list(value.items())[:MAX_ATTRIBUTES]}
    if isinstance(value, list | tuple):
        return [_bounded(v, depth + 1) for v in list(value)[:MAX_ATTRIBUTES]]
    return value


def sanitize_attributes(attributes: Mapping[str, Any] | None) -> dict[str, Any]:
    """Key-aware redaction (``password``, ``authorization``... values removed) plus size bounds."""
    if not attributes:
        return {}
    limited = dict(list(attributes.items())[:MAX_ATTRIBUTES])
    for key in list(limited):
        lowered = key.lower()
        if lowered in ("url.full", "http.url", "url", "http.target", "url.query", "db.statement", "db.query.text"):
            value = limited[key]
            limited[key] = (
                sanitize_url(value)
                if "url" in lowered or "target" in lowered
                else sanitize_text(value, max_len=MAX_ATTRIBUTE_VALUE)
            )
    result = scan_json(limited).redacted
    return _bounded(result) if isinstance(result, dict) else {}


def json_shape(value: Any, *, depth: int = 0, max_depth: int = 12, max_keys: int = 200) -> Any:
    """JSON-Schema-like structural shape without any values ("Prefer metadata and structural shape")."""
    if depth >= max_depth:
        return {"type": "truncated"}
    if isinstance(value, Mapping):
        props = {}
        for key in list(value)[:max_keys]:
            props[redact_text(str(key))[:128]] = json_shape(
                value[key], depth=depth + 1, max_depth=max_depth, max_keys=max_keys
            )
        shape: dict[str, Any] = {"type": "object", "properties": props}
        if len(value) > max_keys:
            shape["omitted_keys"] = len(value) - max_keys
        return shape
    if isinstance(value, list):
        shape = {"type": "array", "length": len(value)}
        if value:
            shape["items"] = json_shape(value[0], depth=depth + 1, max_depth=max_depth, max_keys=max_keys)
        return shape
    if isinstance(value, bool):
        return {"type": "boolean"}
    if isinstance(value, int):
        return {"type": "integer"}
    if isinstance(value, float):
        return {"type": "number"}
    if value is None:
        return {"type": "null"}
    return {"type": "string"}


def normalize_trace_id(value: Any, *, length: int) -> str | None:
    """Hex trace/span id (OTLP JSON uses hex; protobuf-JSON mapping uses base64)."""
    if not isinstance(value, str) or not value:
        return None
    candidate = value.strip()
    if re.fullmatch(r"[0-9a-fA-F]+", candidate) and len(candidate) <= length:
        return candidate.lower().rjust(length, "0")
    try:
        decoded = base64.b64decode(candidate, validate=True)
    except (binascii.Error, ValueError):
        return None
    hexed = decoded.hex()
    return hexed if len(hexed) == length else None


def first(mapping: Mapping[str, Any], *keys: str) -> Any:
    for key in keys:
        if key in mapping and mapping[key] not in (None, ""):
            return mapping[key]
    return None


def as_int(value: Any) -> int | None:
    if isinstance(value, bool):
        return None
    if isinstance(value, int):
        return value
    if isinstance(value, float) and value.is_integer():
        return int(value)
    if isinstance(value, str) and value.strip().lstrip("-").isdigit():
        return int(value.strip())
    return None
