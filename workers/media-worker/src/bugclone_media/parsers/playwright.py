# SPDX-License-Identifier: Apache-2.0
"""Playwright ``trace.zip`` parsing (trace format v3-v8) without extracting to disk.

Input values typed into fields are never reported: for ``fill``/``type``/``press``-like actions only
the selector is kept (Master §12.2). Records are sorted by ``time_ms`` relative to the trace start.
"""

from __future__ import annotations

import json
import zipfile
from pathlib import Path
from typing import Any

from bugclone_domain.models.policy import UploadLimits
from bugclone_media.archive import inspect_zip
from bugclone_media.errors import MediaRejectedError, UnsafeArchiveError
from bugclone_media.parsers.common import ParsedRecords, as_int, sanitize_text, sanitize_url
from bugclone_media.parsers.har import sanitize_har_entry

MAX_MEMBER_BYTES = 256 * 1024 * 1024
MAX_RECORDS = 50_000
_SAFE_PARAMS = ("selector", "url", "key", "button", "clickCount", "timeout", "state", "waitUntil", "name", "role")
_VALUE_PARAMS = frozenset(
    {"value", "text", "values", "files", "password", "payload", "body", "data", "expression", "arg"}
)


def _read_member(zf: zipfile.ZipFile, name: str) -> bytes:
    out = bytearray()
    with zf.open(name) as fh:
        while chunk := fh.read(1024 * 1024):
            out.extend(chunk)
            if len(out) > MAX_MEMBER_BYTES:
                raise MediaRejectedError("trace_too_large", "a trace member exceeds 256 MiB")
    return bytes(out)


def _events(raw: bytes) -> list[dict[str, Any]]:
    events = []
    for line in raw.decode("utf-8", "replace").splitlines():
        line = line.strip()
        if not line:
            continue
        try:
            event = json.loads(line)
        except (ValueError, RecursionError):
            continue
        if isinstance(event, dict):
            events.append(event)
    return events


def _params(params: Any) -> dict[str, Any]:
    if not isinstance(params, dict):
        return {}
    out: dict[str, Any] = {}
    for key in _SAFE_PARAMS:
        value = params.get(key)
        if value is None:
            continue
        if key == "url":
            out[key] = sanitize_url(value)
        elif isinstance(value, str):
            out[key] = sanitize_text(value, max_len=512)
        elif isinstance(value, int | float | bool):
            out[key] = value
    omitted = sorted(k for k in params if k in _VALUE_PARAMS)
    if omitted:
        out["omitted"] = omitted
    return out


def _api_name(event: dict[str, Any]) -> str:
    name = event.get("apiName") or event.get("title")
    if not name and event.get("class") and event.get("method"):
        name = f"{str(event['class']).lower()}.{event['method']}"
    return str(name or event.get("method") or "action")[:128]


def parse_playwright_trace(path: Path, *, limits: UploadLimits | None = None) -> ParsedRecords:
    """Parse a Playwright trace archive into context/action/console/page_error/network/screenshot
    records (guide §6). The archive is checked with the same limits as uploads first."""
    limits = limits or UploadLimits()
    try:
        inventory = inspect_zip(Path(path), limits=limits, allow_nested=True)
    except UnsafeArchiveError as exc:
        raise MediaRejectedError(exc.reason_code, str(exc)) from exc
    trace_names = [n for n in inventory.names() if n.endswith(".trace") and not n.endswith(".stacks")]
    network_names = [n for n in inventory.names() if n.endswith(".network")]
    if not trace_names:
        raise MediaRejectedError(
            "not_a_playwright_trace", "archive has no '*.trace' member (Playwright trace expected)"
        )
    records: list[dict[str, Any]] = []
    total = 0
    origin: float | None = None
    actions: dict[str, dict[str, Any]] = {}
    with zipfile.ZipFile(path) as zf:
        trace_events = [e for name in trace_names for e in _events(_read_member(zf, name))]
        network_events = [e for name in network_names for e in _events(_read_member(zf, name))]
    for event in trace_events:
        if event.get("type") == "context-options" and isinstance(event.get("monotonicTime"), int | float):
            origin = float(event["monotonicTime"]) if origin is None else min(origin, float(event["monotonicTime"]))
    if origin is None:
        times = [
            float(t)
            for e in trace_events
            for t in (e.get("startTime"), e.get("time"), e.get("timestamp"), (e.get("metadata") or {}).get("startTime"))
            if isinstance(t, int | float)
        ]
        origin = min(times) if times else 0.0

    def rel(value: Any) -> float | None:
        return round(float(value) - origin, 3) if isinstance(value, int | float) else None

    def add(record: dict[str, Any]) -> None:
        nonlocal total
        total += 1
        if len(records) < MAX_RECORDS:
            records.append(record)

    for event in trace_events:
        kind = event.get("type")
        if kind == "context-options":
            options = event.get("options") if isinstance(event.get("options"), dict) else {}
            viewport = options.get("viewport") if isinstance(options.get("viewport"), dict) else None
            add(
                {
                    "kind": "context",
                    "time_ms": 0.0,
                    "trace_version": as_int(event.get("version")),
                    "browser": str(event.get("browserName", ""))[:32] or None,
                    "platform": str(event.get("platform", ""))[:32] or None,
                    "sdk_language": str(event.get("sdkLanguage", ""))[:32] or None,
                    "title": sanitize_text(event.get("title", ""), max_len=256) or None,
                    "viewport": {"width": as_int(viewport.get("width")), "height": as_int(viewport.get("height"))}
                    if viewport
                    else None,
                    "base_url": sanitize_url(options.get("baseURL")) or None,
                }
            )
        elif kind in ("before", "action"):
            meta = event.get("metadata") if kind == "action" and isinstance(event.get("metadata"), dict) else event
            call_id = str(meta.get("callId") or meta.get("id") or f"call@{len(actions)}")[:64]
            action = {
                "kind": "action",
                "call_id": call_id,
                "api_name": _api_name(meta),
                "params": _params(meta.get("params")),
                "page_id": str(meta.get("pageId"))[:64] if meta.get("pageId") else None,
                "time_ms": rel(meta.get("startTime")),
                "end_ms": rel(meta.get("endTime")),
                "duration_ms": None,
                "error": None,
            }
            error = meta.get("error")
            if isinstance(error, dict):
                inner = error.get("error") if isinstance(error.get("error"), dict) else error
                action["error"] = sanitize_text(inner.get("message", ""), max_len=2000) or "error"
            actions[call_id] = action
            add(action)
        elif kind == "after":
            action = actions.get(str(event.get("callId")))
            if action is not None:
                action["end_ms"] = rel(event.get("endTime"))
                error = event.get("error")
                if isinstance(error, dict):
                    inner = error.get("error") if isinstance(error.get("error"), dict) else error
                    action["error"] = sanitize_text(inner.get("message", ""), max_len=2000) or "error"
        elif kind == "console":
            location = event.get("location") if isinstance(event.get("location"), dict) else {}
            add(
                {
                    "kind": "console",
                    "level": str(event.get("messageType", "log"))[:16],
                    "text": sanitize_text(event.get("text", ""), max_len=2000),
                    "time_ms": rel(event.get("time")),
                    "page_id": str(event.get("pageId"))[:64] if event.get("pageId") else None,
                    "location": sanitize_url(location.get("url")) or None,
                    "line": as_int(location.get("lineNumber")),
                }
            )
        elif kind == "event" and event.get("method") in ("console", "pageError"):
            params = event.get("params") if isinstance(event.get("params"), dict) else {}
            if event["method"] == "pageError":
                err = params.get("error") if isinstance(params.get("error"), dict) else {}
                inner = err.get("error") if isinstance(err.get("error"), dict) else err
                message = inner.get("message") or (err.get("value") if isinstance(err.get("value"), str) else "")
                add(
                    {
                        "kind": "page_error",
                        "message": sanitize_text(message or "", max_len=2000),
                        "time_ms": rel(event.get("time")),
                    }
                )
            else:
                message = params.get("message") if isinstance(params.get("message"), dict) else params
                add(
                    {
                        "kind": "console",
                        "level": str(message.get("type", "log"))[:16],
                        "text": sanitize_text(message.get("text", ""), max_len=2000),
                        "time_ms": rel(event.get("time")),
                        "page_id": None,
                        "location": None,
                        "line": None,
                    }
                )
        elif kind == "error":
            add(
                {
                    "kind": "page_error",
                    "message": sanitize_text(event.get("message", ""), max_len=2000),
                    "time_ms": rel(event.get("time")),
                }
            )
        elif kind == "screencast-frame":
            sha1 = str(event.get("sha1", ""))[:128]
            add(
                {
                    "kind": "screenshot",
                    "sha1": sha1,
                    "resource": f"resources/{sha1}" if sha1 else None,
                    "width": as_int(event.get("width")),
                    "height": as_int(event.get("height")),
                    "time_ms": rel(event.get("timestamp")),
                    "page_id": str(event.get("pageId"))[:64] if event.get("pageId") else None,
                }
            )
        elif kind in ("stdout", "stderr"):
            add(
                {
                    "kind": kind,
                    "text": sanitize_text(event.get("text", ""), max_len=1000),
                    "time_ms": rel(event.get("timestamp")),
                }
            )
    for index, event in enumerate(network_events):
        if event.get("type") != "resource-snapshot" or not isinstance(event.get("snapshot"), dict):
            continue
        snapshot = event["snapshot"]
        _, summary = sanitize_har_entry(snapshot, index)
        add(
            {
                "kind": "network",
                "method": summary["method"],
                "url": summary["url"],
                "url_pattern": summary["url_pattern"],
                "status": summary["status"],
                "status_text": summary["status_text"],
                "failed": summary["failed"],
                "error_fields": summary["error_fields"],
                "time_ms": rel(snapshot.get("_monotonicTime")) if snapshot.get("_monotonicTime") is not None else None,
                "duration_ms": summary["duration_ms"],
                "resource_type": summary["resource_type"],
                "response_mime": summary["response_mime"],
            }
        )
    for action in actions.values():
        if action["time_ms"] is not None and action["end_ms"] is not None:
            action["duration_ms"] = round(action["end_ms"] - action["time_ms"], 3)
    records.sort(key=lambda r: (r.get("time_ms") is None, r.get("time_ms") or 0.0))
    return ParsedRecords(records, truncated=total > len(records), total=total)
