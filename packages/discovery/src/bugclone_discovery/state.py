# SPDX-License-Identifier: Apache-2.0
"""Canonical state signatures (BD-03, DT-11).

A state is ``role + route/operation + typed app-state summary``. The summary abstracts resource
snapshots: identifiers, timestamps, UUIDs and free text are dropped, numbers become sign classes,
small enumerations (status fields, booleans) are kept and lists become bounded multisets. Two runs
that differ only in volatile values therefore map to the same state hash.
"""

from __future__ import annotations

import re
from collections.abc import Mapping
from typing import Any

from bugclone_domain.canonical import content_hash
from bugclone_domain.models.discovery import StateSignature

MAX_LIST_ITEMS = 3
MAX_DEPTH = 4
_VOLATILE_KEY = re.compile(
    r"(^id$|_id$|Id$|_at$|_on$|At$|^created|^updated|timestamp|^etag$|^version$|token|secret|password|^sku$|name$|"
    r"^description$|^email$|^url$|^href$|^code$|^title$)",
    re.IGNORECASE,
)
_UUID = re.compile(r"^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$", re.IGNORECASE)
_DATE = re.compile(r"^\d{4}-\d{2}-\d{2}([T ]\d{2}:\d{2}(:\d{2}(\.\d+)?)?(Z|[+\-]\d{2}:?\d{2})?)?$")
_ENUM_LIKE = re.compile(r"^[a-z][a-z0-9_\-]{0,31}$")


def _number_class(value: float) -> str:
    if value == 0:
        return "zero"
    return "pos" if value > 0 else "neg"


def abstract_value(value: Any, depth: int = 0) -> Any:
    """Abstract one JSON value; returns None for volatile/free-text content."""
    if depth > MAX_DEPTH:
        return "…"
    if isinstance(value, bool):
        return value
    if isinstance(value, int | float):
        return _number_class(value)
    if isinstance(value, str):
        if _UUID.match(value) or _DATE.match(value):
            return None
        return value if _ENUM_LIKE.match(value) else None
    if isinstance(value, list):
        items = [abstract_value(v, depth + 1) for v in value]
        keys = sorted({content_hash(i)[7:19]: i for i in items if i is not None}.items())
        bag = [i for _, i in keys][:MAX_LIST_ITEMS]
        return {"n": min(len(value), MAX_LIST_ITEMS + 1), "items": bag}
    if isinstance(value, Mapping):
        out: dict[str, Any] = {}
        for key in sorted(value):
            name = str(key)
            if _VOLATILE_KEY.search(name):
                continue
            abstracted = abstract_value(value[key], depth + 1)
            if abstracted is not None:
                out[name] = abstracted
        return out
    return None


def relation_flags(snapshot: Mapping[str, Any]) -> dict[str, str]:
    """Order relations between numeric fields sharing a unit suffix (``allocated_quantity`` vs
    ``order_quantity``): ``lt``/``eq``/``gt``. These make over-allocation a distinct state."""
    numeric = {k: v for k, v in snapshot.items() if isinstance(v, int | float) and not isinstance(v, bool)}
    flags: dict[str, str] = {}
    names = sorted(numeric)
    for i, a in enumerate(names):
        for b in names[i + 1 :]:
            if a.rsplit("_", 1)[-1] != b.rsplit("_", 1)[-1] or "_" not in a or "_" not in b:
                continue
            if _VOLATILE_KEY.search(a) or _VOLATILE_KEY.search(b):
                continue
            va, vb = numeric[a], numeric[b]
            flags[f"{a}~{b}"] = "lt" if va < vb else "eq" if va == vb else "gt"
    return flags


def summarize_resources(resources: Mapping[str, Mapping[str, Any]]) -> dict[str, Any]:
    """``{"order": {...json...}}`` -> typed, id-free summary."""
    summary: dict[str, Any] = {}
    for rtype in sorted(resources):
        snapshot = resources[rtype]
        entry = abstract_value(snapshot) if isinstance(snapshot, Mapping) else {}
        if isinstance(snapshot, Mapping):
            flags = relation_flags(snapshot)
            if flags and isinstance(entry, dict):
                entry["relations"] = flags
        summary[rtype] = entry
    return summary


def state_signature(
    *, role: str | None, route: str | None, resources: Mapping[str, Mapping[str, Any]]
) -> StateSignature:
    app_state = summarize_resources(resources)
    digest = content_hash({"role": role, "route": route, "app_state": app_state})
    return StateSignature(state_hash=digest, route=route, role=role, controls=[], app_state=app_state)


INITIAL_STATE = state_signature(role=None, route="initial", resources={})
