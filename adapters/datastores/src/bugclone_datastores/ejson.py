# SPDX-License-Identifier: Apache-2.0
"""Minimal MongoDB Extended JSON (v2) helpers that need no driver installed.

Introspection documents and schema dumps travel as *canonical* EJSON text. The adapter only needs to
read scalars out of validators, index specs and counters (:func:`decode`); everything that is sent back
to the server (collection options, index specs, fixture documents) stays canonical EJSON untouched so
no BSON type is lost on the way.
"""

from __future__ import annotations

import base64
import math
from decimal import Decimal, InvalidOperation
from typing import Any

INT32_MIN, INT32_MAX = -(2**31), 2**31 - 1
INT64_MIN, INT64_MAX = -(2**63), 2**63 - 1


class EJSONWrapper(dict[str, Any]):
    """A BSON value with no plain Python equivalent here (ObjectId, date, binary, ...), kept verbatim."""


def _decode_wrapper(key: str, inner: Any) -> Any:
    if key == "$numberInt" or key == "$numberLong":
        return int(inner)
    if key == "$numberDouble":
        return float(inner)  # accepts "NaN", "Infinity", "-Infinity"
    if key == "$numberDecimal":
        try:
            return Decimal(inner)
        except InvalidOperation:
            return EJSONWrapper({key: inner})
    return EJSONWrapper({key: inner})


_WRAPPERS = frozenset(
    {
        "$numberInt",
        "$numberLong",
        "$numberDouble",
        "$numberDecimal",
        "$oid",
        "$date",
        "$binary",
        "$uuid",
        "$timestamp",
        "$regularExpression",
        "$minKey",
        "$maxKey",
        "$undefined",
        "$symbol",
        "$code",
        "$dbPointer",
    }
)


def decode(value: Any) -> Any:
    """Decode EJSON into Python values: numbers become int/float/Decimal, other BSON types stay wrapped."""
    if isinstance(value, dict):
        if len(value) == 1:
            key = next(iter(value))
            if key in _WRAPPERS:
                return _decode_wrapper(key, value[key])
        if len(value) == 2 and "$code" in value and "$scope" in value:
            return EJSONWrapper(value)
        return {k: decode(v) for k, v in value.items()}
    if isinstance(value, list):
        return [decode(v) for v in value]
    return value


def int_value(value: int) -> dict[str, str]:
    """Canonical EJSON for an integer: int32 when it fits, else int64."""
    if INT32_MIN <= value <= INT32_MAX:
        return {"$numberInt": str(value)}
    if INT64_MIN <= value <= INT64_MAX:
        return {"$numberLong": str(value)}
    raise OverflowError("integer outside the BSON int64 range")


def double_value(value: float) -> dict[str, str]:
    if math.isnan(value):
        return {"$numberDouble": "NaN"}
    if math.isinf(value):
        return {"$numberDouble": "Infinity" if value > 0 else "-Infinity"}
    return {"$numberDouble": repr(value)}


def date_value(epoch_millis: int) -> dict[str, Any]:
    return {"$date": {"$numberLong": str(epoch_millis)}}


def binary_value(data: bytes, subtype: str = "00") -> dict[str, Any]:
    return {"$binary": {"base64": base64.b64encode(data).decode("ascii"), "subType": subtype}}
