# SPDX-License-Identifier: Apache-2.0
"""Helpers shared by the adapters' ``schema_from_introspection`` implementations."""

from __future__ import annotations

import json
import re
from collections.abc import Mapping
from typing import Any

from bugclone_datastores.errors import IntrospectionFormatError

INTROSPECTION_ALIAS = "bugclone_introspection"

_SENSITIVE_NAME = re.compile(
    r"(?:^|_)(?:e_?mail|phone|mobile|msisdn|password|passwd|pwd|secret|token|api_?key|access_?key|ssn|"
    r"iban|bic|card_?(?:number|no|num)|credit_?card|cvv|cvc|birth_?date|dob|date_of_birth|address|street|"
    r"zip_?code|postcode|postal_?code|ip_?addr(?:ess)?|first_?name|last_?name|full_?name|surname|"
    r"passport|tax_?id|national_?id|salary|geo_?location|latitude|longitude)(?:$|_)",
    re.IGNORECASE,
)
_CAMEL_BOUNDARY = re.compile(r"(?<=[a-z0-9])(?=[A-Z])")


def is_sensitive_name(name: str) -> bool:
    """Conservative column-name heuristic for fields that must never be copied from a reference."""
    snake = _CAMEL_BOUNDARY.sub("_", name).lower()
    return bool(_SENSITIVE_NAME.search(snake))


def extract_document(rows: Any, *, expected_format: str) -> dict[str, Any]:
    """Return the single JSON document produced by an adapter introspection query.

    Accepted shapes (whatever the runner's client produced):
    ``[{"bugclone_introspection": <dict | JSON text>}]``, ``[<document>]``, ``[{<one column>: <JSON>}]``,
    a bare document dict, or the JSON text itself.
    """
    if isinstance(rows, (str, bytes)):
        rows = [{INTROSPECTION_ALIAS: rows}]
    if isinstance(rows, Mapping):
        rows = [rows]
    if not isinstance(rows, list) or len(rows) != 1 or not isinstance(rows[0], Mapping):
        raise IntrospectionFormatError("introspection must yield exactly one row", details={"rows": _count(rows)})
    row = rows[0]
    doc: Any
    if row.get("format") == expected_format:
        doc = row
    elif INTROSPECTION_ALIAS in row:
        doc = row[INTROSPECTION_ALIAS]
    elif len(row) == 1:
        doc = next(iter(row.values()))
    else:
        raise IntrospectionFormatError("introspection row has no document column")
    if isinstance(doc, bytes):
        doc = doc.decode("utf-8")
    if isinstance(doc, str):
        try:
            doc = json.loads(doc)
        except ValueError as exc:
            raise IntrospectionFormatError("introspection document is not valid JSON") from exc
    if not isinstance(doc, dict) or doc.get("format") != expected_format:
        raise IntrospectionFormatError(
            "introspection document has an unexpected format", details={"expected": expected_format}
        )
    return doc


def as_list(value: Any) -> list[Any]:
    """JSON aggregates return NULL for empty sets; normalize to a list."""
    if value is None:
        return []
    if isinstance(value, str):
        value = json.loads(value)
    if not isinstance(value, list):
        raise IntrospectionFormatError("expected a JSON array in the introspection document")
    return value


def _count(rows: Any) -> int | None:
    try:
        return len(rows)
    except TypeError:
        return None
