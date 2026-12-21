# SPDX-License-Identifier: Apache-2.0
"""Sentry event sanitization and evidence observations (FP-22; offline file import works without an account).

Both shapes are accepted: the raw SDK/webhook event (``exception.values``, ``request``,
``breadcrumbs``) and the REST API event (``entries[{type, data}]``). The result is a *sanitized
minimal document* with a fixed layout; observation locators (``$.exception.values[0]`` ...) point
into that document, which the API stores as a ``sentry_event`` artifact. Headers, cookies, request
bodies, query strings, user data, server names, local variables and absolute paths are dropped.
"""

from __future__ import annotations

import json
from collections.abc import Mapping
from typing import Any
from urllib.parse import urlsplit

from bugclone_domain.enums import ConfidenceClass, FactKind
from bugclone_domain.ids import new_id
from bugclone_domain.models.common import Locator
from bugclone_domain.models.evidence import Observation
from bugclone_integrations.errors import PayloadTooLargeError, WebhookPayloadError
from bugclone_integrations.redaction import (
    DefaultRedactor,
    RedactionFinding,
    Redactor,
    merge_findings,
)

MAX_EVENT_BYTES = 10 * 1024 * 1024
MAX_FRAMES = 15
MAX_EXCEPTIONS = 5
TAG_ALLOWLIST = frozenset(
    {
        "environment",
        "release",
        "level",
        "browser",
        "browser.name",
        "os",
        "os.name",
        "runtime",
        "runtime.name",
        "transaction",
        "handled",
        "mechanism",
        "device.family",
        "url",
    }
)
CONTEXT_FIELDS: dict[str, tuple[str, ...]] = {
    "trace": ("trace_id", "span_id", "op", "status"),
    "browser": ("name", "version"),
    "os": ("name", "version"),
    "runtime": ("name", "version"),
}


class _Sanitizer:
    def __init__(self, redactor: Redactor) -> None:
        self.redactor = redactor
        self.findings: list[RedactionFinding] = []

    def text(self, value: Any, limit: int = 1000) -> str | None:
        if value is None:
            return None
        if not isinstance(value, str):
            value = str(value)
        result = self.redactor.redact(value[: limit * 4])
        self.findings = merge_findings(self.findings, result.findings)
        if result.blocked:
            return "[content withheld by BugClone redaction]"
        return result.text[:limit]

    def path_only(self, url: Any) -> str | None:
        if not isinstance(url, str) or not url:
            return None
        try:
            parts = urlsplit(url.strip())
        except ValueError:
            return None
        return self.text(parts.path or "/", 500)


def _entries(event: Mapping[str, Any], kind: str) -> Any:
    for entry in event.get("entries") or []:
        if isinstance(entry, Mapping) and entry.get("type") == kind:
            return entry.get("data")
    return None


def _int(value: Any) -> int | None:
    if isinstance(value, bool):
        return None
    if isinstance(value, int):
        return value
    if isinstance(value, str) and value.isdigit():
        return int(value)
    return None


def load_event(data: bytes | str | Mapping[str, Any]) -> Mapping[str, Any]:
    if isinstance(data, Mapping):
        return _unwrap(data)
    raw = data.encode("utf-8") if isinstance(data, str) else data
    if len(raw) > MAX_EVENT_BYTES:
        raise PayloadTooLargeError(
            f"Sentry event exceeds {MAX_EVENT_BYTES} bytes", provider="sentry", operation="parse_event"
        )
    try:
        parsed = json.loads(raw)
    except (ValueError, UnicodeDecodeError):
        raise WebhookPayloadError(
            "Sentry event is not valid JSON", provider="sentry", operation="parse_event"
        ) from None
    if not isinstance(parsed, Mapping):
        raise WebhookPayloadError("Sentry event must be a JSON object", provider="sentry", operation="parse_event")
    return _unwrap(parsed)


def _unwrap(parsed: Mapping[str, Any]) -> Mapping[str, Any]:
    """Unwrap webhook / export envelopes.

    Accepted: ``{"data": {"event": {...}}}``, ``{"data": {"error": {...}}}`` and ``{"event": {...}}``.
    """
    inner = parsed.get("data") if isinstance(parsed.get("data"), Mapping) else parsed
    for key in ("event", "error"):
        if isinstance(inner.get(key), Mapping):
            return inner[key]
    return inner


def sanitize_sentry_event(
    data: bytes | str | Mapping[str, Any],
    *,
    redactor: Redactor | None = None,
    issue_id: str | None = None,
    max_breadcrumbs: int = 20,
) -> tuple[dict[str, Any], list[RedactionFinding]]:
    """Return ``(sanitized_document, redaction_findings)`` for a Sentry event."""
    event = load_event(data)
    s = _Sanitizer(redactor or DefaultRedactor())
    exception = event.get("exception") if isinstance(event.get("exception"), Mapping) else None
    values = (exception or {}).get("values") if exception else None
    if values is None:
        api_exc = _entries(event, "exception")
        values = api_exc.get("values") if isinstance(api_exc, Mapping) else None
    exceptions: list[dict[str, Any]] = []
    for value in list(values or [])[-MAX_EXCEPTIONS:]:
        if not isinstance(value, Mapping):
            continue
        stack = value.get("stacktrace") if isinstance(value.get("stacktrace"), Mapping) else {}
        frames_raw = [f for f in (stack.get("frames") or []) if isinstance(f, Mapping)]
        frames = [
            {
                "filename": s.text(f.get("filename") or f.get("module"), 300),
                "module": s.text(f.get("module"), 300),
                "function": s.text(f.get("function"), 200),
                "lineno": _int(f.get("lineno") if "lineno" in f else f.get("lineNo")),
                "colno": _int(f.get("colno") if "colno" in f else f.get("colNo")),
                "in_app": bool(f.get("in_app") if "in_app" in f else f.get("inApp")),
            }
            for f in frames_raw[-MAX_FRAMES:]
        ]
        mechanism = value.get("mechanism") if isinstance(value.get("mechanism"), Mapping) else {}
        exceptions.append(
            {
                "type": s.text(value.get("type"), 200),
                "value": s.text(value.get("value"), 1000),
                "module": s.text(value.get("module"), 300),
                "mechanism": {"type": s.text(mechanism.get("type"), 100), "handled": mechanism.get("handled")}
                if mechanism
                else None,
                "stacktrace": {"frames": frames},
            }
        )

    message: Any = event.get("message")
    if isinstance(message, Mapping):
        message = message.get("formatted") or message.get("message")
    if not message and isinstance(event.get("logentry"), Mapping):
        message = event["logentry"].get("formatted") or event["logentry"].get("message")
    if not message:
        api_msg = _entries(event, "message")
        if isinstance(api_msg, Mapping):
            message = api_msg.get("formatted") or api_msg.get("message")

    request = event.get("request") if isinstance(event.get("request"), Mapping) else _entries(event, "request")
    request_doc = None
    if isinstance(request, Mapping):
        method = request.get("method")
        request_doc = {
            "method": s.text(method, 10) if isinstance(method, str) else None,
            "url_path": s.path_only(request.get("url")),
        }

    tags_raw = event.get("tags")
    tags: dict[str, str] = {}
    items: list[tuple[Any, Any]] = []
    if isinstance(tags_raw, Mapping):
        items = list(tags_raw.items())
    elif isinstance(tags_raw, list):
        for tag in tags_raw:
            if isinstance(tag, Mapping):
                items.append((tag.get("key"), tag.get("value")))
            elif isinstance(tag, list | tuple) and len(tag) == 2:
                items.append((tag[0], tag[1]))
    for key, value in items:
        if isinstance(key, str) and key in TAG_ALLOWLIST and value is not None:
            tags[key] = (s.path_only(value) if key == "url" else s.text(value, 200)) or ""

    contexts_raw = event.get("contexts") if isinstance(event.get("contexts"), Mapping) else {}
    contexts: dict[str, dict[str, Any]] = {}
    for name, fields in CONTEXT_FIELDS.items():
        ctx = contexts_raw.get(name)
        if isinstance(ctx, Mapping):
            picked = {f: s.text(ctx.get(f), 200) for f in fields if ctx.get(f) is not None}
            if picked:
                contexts[name] = picked

    crumbs_raw: Any = event.get("breadcrumbs")
    if isinstance(crumbs_raw, Mapping):
        crumbs_raw = crumbs_raw.get("values")
    if crumbs_raw is None:
        api_crumbs = _entries(event, "breadcrumbs")
        crumbs_raw = api_crumbs.get("values") if isinstance(api_crumbs, Mapping) else None
    breadcrumbs: list[dict[str, Any]] = []
    for crumb in list(crumbs_raw or [])[-max_breadcrumbs:] if max_breadcrumbs else []:
        if not isinstance(crumb, Mapping):
            continue
        data_raw = crumb.get("data") if isinstance(crumb.get("data"), Mapping) else {}
        crumb_data = {
            "method": s.text(data_raw.get("method"), 10) if data_raw.get("method") else None,
            "status_code": _int(data_raw.get("status_code")),
            "url": s.path_only(data_raw.get("url")),
        }
        breadcrumbs.append(
            {
                "category": s.text(crumb.get("category"), 100),
                "type": s.text(crumb.get("type"), 50),
                "level": s.text(crumb.get("level"), 20),
                "timestamp": s.text(crumb.get("timestamp"), 40),
                "message": s.text(crumb.get("message"), 200),
                "data": {k: v for k, v in crumb_data.items() if v is not None},
            }
        )

    document = {
        "schema": "bugclone.sentry-event.sanitized.v1",
        "event_id": s.text(event.get("event_id") or event.get("eventID") or event.get("id"), 64),
        "issue_id": issue_id or s.text(event.get("groupID") or event.get("issue_id"), 64),
        "title": s.text(event.get("title"), 500),
        "culprit": s.text(event.get("culprit"), 500),
        "level": s.text(event.get("level"), 20),
        "platform": s.text(event.get("platform"), 50),
        "timestamp": s.text(event.get("timestamp") or event.get("dateCreated"), 40),
        "message": s.text(message, 2000) if message else None,
        "exception": {"values": exceptions},
        "request": request_doc,
        "tags": tags,
        "contexts": contexts,
        "breadcrumbs": breadcrumbs,
    }
    return document, s.findings


def _top_frame(frames: list[dict[str, Any]]) -> dict[str, Any] | None:
    for frame in reversed(frames):
        if frame.get("in_app"):
            return frame
    return frames[-1] if frames else None


def _observation(*, case_id: str, artifact_id: str | None, text: str, path: str, data: dict[str, Any]) -> Observation:
    if artifact_id:
        return Observation(
            id=new_id(),
            case_id=case_id,
            source_artifact_id=artifact_id,
            locator=Locator(artifact_id=artifact_id, kind="jsonpath", jsonpath=path),
            fact_kind=FactKind.OBSERVED,
            text_sanitized=text[:4000],
            confidence_class=ConfidenceClass.LIKELY,
            extractor="sentry-event",
            data=data,
        )
    return Observation(
        id=new_id(),
        case_id=case_id,
        fact_kind=FactKind.REPORTED,
        text_sanitized=text[:4000],
        confidence_class=ConfidenceClass.UNCERTAIN,
        extractor="sentry-event",
        data={**data, "jsonpath": path},
    )


def sentry_observations(
    document: Mapping[str, Any], *, case_id: str, artifact_id: str | None = None, max_breadcrumbs: int = 5
) -> list[Observation]:
    """Evidence observations from a *sanitized* Sentry document (see :func:`sanitize_sentry_event`).

    With ``artifact_id`` (the stored sanitized document) observations are OBSERVED with an exact
    JSONPath locator (FR-08); without it they are REPORTED/UNCERTAIN.
    """
    out: list[Observation] = []
    values = (document.get("exception") or {}).get("values") or []
    for index, value in enumerate(values):
        frames = (value.get("stacktrace") or {}).get("frames") or []
        top = _top_frame(frames)
        where = ""
        if top:
            location = top.get("filename") or top.get("module") or "?"
            line = f":{top['lineno']}" if top.get("lineno") else ""
            func = f" in {top['function']}" if top.get("function") else ""
            where = f" at {location}{line}{func}"
        text = f"Sentry exception {value.get('type') or 'Error'}: {value.get('value') or ''}".rstrip(": ") + where
        out.append(
            _observation(
                case_id=case_id,
                artifact_id=artifact_id,
                text=text,
                path=f"$.exception.values[{index}]",
                data={"exception_type": value.get("type"), "top_frame": top, "frame_count": len(frames)},
            )
        )
    if not values and document.get("message"):
        out.append(
            _observation(
                case_id=case_id,
                artifact_id=artifact_id,
                text=f"Sentry message: {document['message']}",
                path="$.message",
                data={"level": document.get("level")},
            )
        )
    request = document.get("request")
    if isinstance(request, Mapping) and (request.get("method") or request.get("url_path")):
        out.append(
            _observation(
                case_id=case_id,
                artifact_id=artifact_id,
                text=f"Failing request: {request.get('method') or '?'} {request.get('url_path') or '?'}",
                path="$.request",
                data=dict(request),
            )
        )
    tags = document.get("tags") or {}
    if tags:
        summary = ", ".join(f"{k}={v}" for k, v in sorted(tags.items()))
        out.append(
            _observation(
                case_id=case_id,
                artifact_id=artifact_id,
                text=f"Sentry context: {summary}",
                path="$.tags",
                data={"tags": dict(tags)},
            )
        )
    http_failures = 0
    for index, crumb in enumerate(document.get("breadcrumbs") or []):
        status = (crumb.get("data") or {}).get("status_code")
        if isinstance(status, int) and status >= 400 and http_failures < max_breadcrumbs:
            http_failures += 1
            data = crumb.get("data") or {}
            out.append(
                _observation(
                    case_id=case_id,
                    artifact_id=artifact_id,
                    text=f"Breadcrumb HTTP {data.get('method') or '?'} {data.get('url') or '?'} -> {status}",
                    path=f"$.breadcrumbs[{index}]",
                    data=dict(data),
                )
            )
    trace = (document.get("contexts") or {}).get("trace") or {}
    if trace.get("trace_id"):
        out.append(
            _observation(
                case_id=case_id,
                artifact_id=artifact_id,
                text=f"Event is linked to trace {trace['trace_id']}",
                path="$.contexts.trace",
                data={"trace_id": trace.get("trace_id"), "span_id": trace.get("span_id")},
            )
        )
    return out


def import_sentry_event(
    data: bytes | str | Mapping[str, Any],
    *,
    case_id: str,
    artifact_id: str | None = None,
    redactor: Redactor | None = None,
) -> tuple[dict[str, Any], list[Observation], list[RedactionFinding]]:
    """Offline import of a Sentry event JSON export: sanitized document + observations."""
    document, findings = sanitize_sentry_event(data, redactor=redactor)
    return document, sentry_observations(document, case_id=case_id, artifact_id=artifact_id), findings


__all__ = ["import_sentry_event", "load_event", "sanitize_sentry_event", "sentry_observations"]
