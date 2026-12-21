# SPDX-License-Identifier: Apache-2.0
"""Sentry event parsing (event JSON or an envelope containing an ``event``/``transaction`` item).

Personal and request data are dropped (``user``, request headers/cookies/body, ``extra``, frame
``vars`` and source context); messages are redacted. The result lists what was dropped.
"""

from __future__ import annotations

import json
from collections.abc import Mapping
from datetime import UTC, datetime
from typing import Any

from bugclone_media.errors import MediaRejectedError
from bugclone_media.parsers.common import (
    as_int,
    decode_text,
    load_json,
    maybe_gunzip,
    sanitize_attributes,
    sanitize_text,
    sanitize_url,
)

MAX_FRAMES = 50
MAX_BREADCRUMBS = 100
_EVENT_HINT_KEYS = frozenset(
    {"event_id", "exception", "message", "logentry", "platform", "breadcrumbs", "level", "sdk"}
)


def _from_envelope(text: str) -> dict[str, Any] | None:
    lines = text.split("\n")
    if len(lines) < 3:
        return None
    index = 1
    while index < len(lines):
        try:
            header = json.loads(lines[index])
        except ValueError:
            return None
        if not isinstance(header, dict):
            return None
        payload_line = lines[index + 1] if index + 1 < len(lines) else ""
        if header.get("type") in ("event", "error", "transaction"):
            try:
                payload = json.loads(payload_line)
            except ValueError:
                return None
            return payload if isinstance(payload, dict) else None
        index += 2
    return None


def _load(data: bytes | str | Mapping[str, Any]) -> dict[str, Any]:
    if isinstance(data, Mapping):
        return dict(data)
    raw = maybe_gunzip(data) if isinstance(data, bytes) else data
    try:
        event = load_json(raw, code="invalid_sentry_event")
    except MediaRejectedError:
        event = _from_envelope(decode_text(raw))
        if event is None:
            raise
    if not isinstance(event, dict):
        raise MediaRejectedError("invalid_sentry_event", "Sentry event must be a JSON object")
    if "event" in event and isinstance(event["event"], dict) and not (_EVENT_HINT_KEYS & event.keys()):
        event = event["event"]
    if not (_EVENT_HINT_KEYS & event.keys()):
        raise MediaRejectedError(
            "invalid_sentry_event", "JSON does not look like a Sentry event (no event_id/exception/message)"
        )
    return event


def _timestamp(value: Any) -> str | None:
    if isinstance(value, int | float) and not isinstance(value, bool):
        try:
            return datetime.fromtimestamp(float(value), tz=UTC).isoformat()
        except (OverflowError, OSError, ValueError):
            return None
    return str(value)[:64] if value else None


def _values(container: Any) -> list[Any]:
    if isinstance(container, Mapping):
        values = container.get("values")
        return values if isinstance(values, list) else []
    return container if isinstance(container, list) else []


def _frames(stacktrace: Any) -> list[dict[str, Any]]:
    frames = _values({"values": (stacktrace or {}).get("frames")}) if isinstance(stacktrace, Mapping) else []
    out = []
    for frame in frames[-MAX_FRAMES:]:
        if not isinstance(frame, Mapping):
            continue
        filename = frame.get("filename") or frame.get("abs_path") or ""
        out.append(
            {
                "filename": sanitize_url(filename) if "://" in str(filename) else sanitize_text(filename, max_len=256),
                "function": str(frame.get("function") or "")[:256] or None,
                "module": str(frame.get("module") or "")[:256] or None,
                "lineno": as_int(frame.get("lineno")),
                "colno": as_int(frame.get("colno")),
                "in_app": bool(frame.get("in_app")) if frame.get("in_app") is not None else None,
            }
        )
    return out


def parse_sentry_event(data: bytes | str | Mapping[str, Any]) -> dict[str, Any]:
    """Normalized, privacy-reduced Sentry event (guide §6)."""
    event = _load(data)
    dropped: list[str] = []
    message = event.get("message")
    logentry = event.get("logentry") if isinstance(event.get("logentry"), Mapping) else {}
    if isinstance(message, Mapping):
        message = message.get("formatted") or message.get("message")
    text = message or logentry.get("formatted") or logentry.get("message") or ""
    exceptions = []
    for exc in _values(event.get("exception")):
        if not isinstance(exc, Mapping):
            continue
        mechanism = exc.get("mechanism") if isinstance(exc.get("mechanism"), Mapping) else {}
        stack = exc.get("stacktrace")
        if isinstance(stack, Mapping) and any(
            isinstance(f, Mapping) and ("vars" in f or "context_line" in f) for f in stack.get("frames") or []
        ):
            dropped.append("exception.stacktrace.frames[].vars/context")
        exceptions.append(
            {
                "type": str(exc.get("type") or "")[:256] or None,
                "value": sanitize_text(exc.get("value") or "", max_len=2000) or None,
                "module": str(exc.get("module") or "")[:256] or None,
                "handled": mechanism.get("handled") if isinstance(mechanism.get("handled"), bool) else None,
                "mechanism": str(mechanism.get("type") or "")[:64] or None,
                "frames": _frames(stack),
            }
        )
    breadcrumbs = []
    for crumb in _values(event.get("breadcrumbs"))[-MAX_BREADCRUMBS:]:
        if not isinstance(crumb, Mapping):
            continue
        data_field = crumb.get("data") if isinstance(crumb.get("data"), Mapping) else {}
        item = {
            "timestamp": _timestamp(crumb.get("timestamp")),
            "type": str(crumb.get("type") or "default")[:32],
            "category": str(crumb.get("category") or "")[:64] or None,
            "level": str(crumb.get("level") or "")[:16] or None,
            "message": sanitize_text(crumb.get("message") or "", max_len=1000) or None,
        }
        if item["category"] in ("xhr", "fetch", "http") or item["type"] == "http":
            item["http"] = {
                "method": str(data_field.get("method") or "").upper()[:16] or None,
                "url": sanitize_url(data_field.get("url")) or None,
                "status_code": as_int(data_field.get("status_code")),
            }
        elif item["category"] == "navigation":
            item["navigation"] = {
                "from": sanitize_url(data_field.get("from")) or None,
                "to": sanitize_url(data_field.get("to")) or None,
            }
        breadcrumbs.append(item)
    request = event.get("request") if isinstance(event.get("request"), Mapping) else {}
    for key in ("headers", "cookies", "data", "env", "query_string"):
        if request.get(key):
            dropped.append(f"request.{key}")
    if event.get("user"):
        dropped.append("user")
    if event.get("extra"):
        dropped.append("extra")
    contexts = event.get("contexts") if isinstance(event.get("contexts"), Mapping) else {}
    picked_contexts: dict[str, Any] = {}
    for name in ("browser", "os", "runtime", "device", "app"):
        ctx = contexts.get(name)
        if isinstance(ctx, Mapping):
            picked_contexts[name] = {k: str(ctx[k])[:64] for k in ("name", "version", "family", "model") if ctx.get(k)}
    trace_ctx = contexts.get("trace") if isinstance(contexts.get("trace"), Mapping) else {}
    if trace_ctx:
        picked_contexts["trace"] = {
            "trace_id": str(trace_ctx.get("trace_id") or "")[:64] or None,
            "span_id": str(trace_ctx.get("span_id") or "")[:32] or None,
            "op": str(trace_ctx.get("op") or "")[:64] or None,
            "status": str(trace_ctx.get("status") or "")[:32] or None,
        }
    tags = event.get("tags")
    if isinstance(tags, list):
        tags = {str(t[0]): t[1] for t in tags if isinstance(t, list | tuple) and len(t) == 2}
    sdk = event.get("sdk") if isinstance(event.get("sdk"), Mapping) else {}
    return {
        "event_id": str(event.get("event_id") or "")[:64] or None,
        "timestamp": _timestamp(event.get("timestamp")),
        "level": str(event.get("level") or ("error" if exceptions else "info"))[:16],
        "platform": str(event.get("platform") or "")[:32] or None,
        "logger": str(event.get("logger") or "")[:128] or None,
        "transaction": sanitize_text(event.get("transaction") or "", max_len=256) or None,
        "release": str(event.get("release") or "")[:128] or None,
        "environment": str(event.get("environment") or "")[:64] or None,
        "message": sanitize_text(text, max_len=2000) if text else None,
        "exceptions": exceptions,
        "breadcrumbs": breadcrumbs,
        "request": {
            "method": str(request.get("method") or "").upper()[:16] or None,
            "url": sanitize_url(request.get("url")) or None,
        },
        "user_present": bool(event.get("user")),
        "tags": sanitize_attributes(tags if isinstance(tags, Mapping) else {}),
        "contexts": picked_contexts,
        "sdk": {"name": str(sdk.get("name") or "")[:64] or None, "version": str(sdk.get("version") or "")[:32] or None},
        "fingerprint": [
            sanitize_text(f, max_len=128) for f in (event.get("fingerprint") or [])[:10] if isinstance(f, str)
        ],
        "dropped": sorted(set(dropped)),
    }
