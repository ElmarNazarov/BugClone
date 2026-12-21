# SPDX-License-Identifier: Apache-2.0
"""OpenTelemetry (OTLP/JSON) and Jaeger JSON trace parsing into one normalized span shape.

Normalized span record::

    {"signal": "span", "trace_id", "span_id", "parent_span_id", "name", "service", "scope", "kind",
     "start_ms", "end_ms", "duration_ms", "status", "status_message", "attributes", "events",
     "http": {"method", "route", "status_code", "url"}, "db": {...}, "exception": {...} | None}

``start_ms`` is relative to the earliest span of the input. Attribute values are redacted.
"""

from __future__ import annotations

from collections.abc import Iterable, Mapping
from typing import Any

from bugclone_media.errors import MediaRejectedError
from bugclone_media.parsers.common import (
    ParsedRecords,
    as_int,
    first,
    load_json,
    load_json_lines,
    normalize_trace_id,
    sanitize_attributes,
    sanitize_text,
    sanitize_url,
    url_pattern,
)

MAX_SPANS = 200_000
MAX_EVENTS_PER_SPAN = 32

_OTLP_KINDS = {0: "UNSPECIFIED", 1: "INTERNAL", 2: "SERVER", 3: "CLIENT", 4: "PRODUCER", 5: "CONSUMER"}
_OTLP_STATUS = {0: "UNSET", 1: "OK", 2: "ERROR"}
_SEVERITY = {
    range(1, 5): "TRACE", range(5, 9): "DEBUG", range(9, 13): "INFO",
    range(13, 17): "WARN", range(17, 21): "ERROR", range(21, 25): "FATAL",
}  # fmt: skip


def _any_value(value: Any, depth: int = 0) -> Any:
    if not isinstance(value, Mapping) or depth > 8:
        return value
    if "stringValue" in value:
        return value["stringValue"]
    if "boolValue" in value:
        return bool(value["boolValue"])
    if "intValue" in value:
        return as_int(value["intValue"])
    if "doubleValue" in value:
        try:
            return float(value["doubleValue"])
        except (TypeError, ValueError):
            return None
    if "arrayValue" in value:
        return [_any_value(v, depth + 1) for v in (value["arrayValue"] or {}).get("values", [])[:64]]
    if "kvlistValue" in value:
        return _attributes((value["kvlistValue"] or {}).get("values", []), depth + 1)
    if "bytesValue" in value:
        return "[bytes]"
    return None


def _attributes(items: Any, depth: int = 0) -> dict[str, Any]:
    out: dict[str, Any] = {}
    if isinstance(items, Mapping):
        return dict(items)
    if not isinstance(items, list):
        return out
    for item in items[:256]:
        if isinstance(item, Mapping) and isinstance(item.get("key"), str):
            out[item["key"]] = _any_value(item.get("value"), depth)
    return out


def _enum(value: Any, table: dict[int, str], prefix: str) -> str:
    if isinstance(value, str):
        name = value.upper()
        return name[len(prefix) :] if name.startswith(prefix) else name
    number = as_int(value)
    return table.get(number if number is not None else 0, "UNSPECIFIED")


def _http(attrs: Mapping[str, Any]) -> dict[str, Any] | None:
    method = first(attrs, "http.request.method", "http.method")
    status = as_int(first(attrs, "http.response.status_code", "http.status_code"))
    url = first(attrs, "url.full", "http.url")
    route = first(attrs, "http.route", "url.path", "http.target")
    if method is None and status is None and url is None and route is None:
        return None
    return {
        "method": str(method).upper()[:16] if method else None,
        "status_code": status,
        "route": url_pattern(route) if isinstance(route, str) else None,
        "url": sanitize_url(url) if isinstance(url, str) else None,
    }


def _db(attrs: Mapping[str, Any]) -> dict[str, Any] | None:
    system = first(attrs, "db.system", "db.system.name")
    if system is None:
        return None
    return {
        "system": str(system)[:64],
        "operation": str(first(attrs, "db.operation", "db.operation.name") or "")[:64] or None,
        "statement": sanitize_text(first(attrs, "db.statement", "db.query.text") or "", max_len=500) or None,
    }


def _exception(events: Iterable[Mapping[str, Any]], attrs: Mapping[str, Any]) -> dict[str, Any] | None:
    for event in events:
        if event.get("name") == "exception":
            ev_attrs = event.get("raw_attributes", {})
            return {
                "type": str(ev_attrs.get("exception.type") or "")[:256] or None,
                "message": sanitize_text(ev_attrs.get("exception.message") or "", max_len=1000) or None,
                "stacktrace": sanitize_text(ev_attrs.get("exception.stacktrace") or "", max_len=2000) or None,
            }
    if attrs.get("error.type") or attrs.get("exception.type"):
        return {
            "type": str(attrs.get("exception.type") or attrs.get("error.type"))[:256],
            "message": sanitize_text(attrs.get("exception.message") or "", max_len=1000) or None,
            "stacktrace": None,
        }
    return None


def _finish(records: list[dict[str, Any]], total: int) -> ParsedRecords:
    starts = [r["_start_ns"] for r in records if r.get("_start_ns") is not None]
    origin = min(starts) if starts else 0
    for record in records:
        start = record.pop("_start_ns", None)
        end = record.pop("_end_ns", None)
        record["start_ms"] = round((start - origin) / 1e6, 3) if start is not None else None
        record["end_ms"] = round((end - origin) / 1e6, 3) if end is not None else None
        if start is not None and end is not None:
            record["duration_ms"] = round(max(0, end - start) / 1e6, 3)
        else:
            record.setdefault("duration_ms", None)
        for event in record.get("events", []):
            ts = event.pop("_time_ns", None)
            event["time_ms"] = round((ts - origin) / 1e6, 3) if ts is not None else None
            event.pop("raw_attributes", None)
    records.sort(key=lambda r: (r["start_ms"] is None, r["start_ms"] or 0))
    return ParsedRecords(records, truncated=total > len(records), total=total)


def _otlp_span(
    span: Mapping[str, Any], service: str | None, scope: str | None, resource: dict[str, Any]
) -> dict[str, Any]:
    attrs = _attributes(span.get("attributes"))
    events = []
    for event in (span.get("events") or [])[:MAX_EVENTS_PER_SPAN]:
        if not isinstance(event, Mapping):
            continue
        ev_attrs = _attributes(event.get("attributes"))
        events.append(
            {
                "name": sanitize_text(event.get("name", ""), max_len=128),
                "_time_ns": as_int(event.get("timeUnixNano")),
                "attributes": sanitize_attributes(ev_attrs),
                "raw_attributes": ev_attrs,
            }
        )
    status = span.get("status") if isinstance(span.get("status"), Mapping) else {}
    http = _http(attrs)
    status_name = _enum(status.get("code"), _OTLP_STATUS, "STATUS_CODE_")
    return {
        "signal": "span",
        "trace_id": normalize_trace_id(span.get("traceId"), length=32),
        "span_id": normalize_trace_id(span.get("spanId"), length=16),
        "parent_span_id": normalize_trace_id(span.get("parentSpanId"), length=16),
        "name": sanitize_text(span.get("name", ""), max_len=256),
        "service": service,
        "scope": scope,
        "kind": _enum(span.get("kind"), _OTLP_KINDS, "SPAN_KIND_"),
        "_start_ns": as_int(span.get("startTimeUnixNano")),
        "_end_ns": as_int(span.get("endTimeUnixNano")),
        "status": status_name,
        "status_message": sanitize_text(status.get("message", ""), max_len=1000) or None,
        "attributes": sanitize_attributes(attrs),
        "resource": sanitize_attributes(
            {k: v for k, v in resource.items() if k.startswith(("service.", "deployment.", "telemetry.sdk"))}
        ),
        "events": events,
        "http": http,
        "db": _db(attrs),
        "exception": _exception(events, attrs),
    }


def _otlp_log(record: Mapping[str, Any], service: str | None, scope: str | None) -> dict[str, Any]:
    attrs = _attributes(record.get("attributes"))
    severity_number = as_int(record.get("severityNumber")) or 0
    level = next((name for rng, name in _SEVERITY.items() if severity_number in rng), None)
    body = _any_value(record.get("body"))
    return {
        "signal": "log",
        "trace_id": normalize_trace_id(record.get("traceId"), length=32),
        "span_id": normalize_trace_id(record.get("spanId"), length=16),
        "service": service,
        "scope": scope,
        "level": (str(record.get("severityText") or "").upper()[:16] or level or "UNSPECIFIED"),
        "message": sanitize_text(body if isinstance(body, str) else str(body or ""), max_len=2000),
        "attributes": sanitize_attributes(attrs),
        "_start_ns": as_int(record.get("timeUnixNano")) or as_int(record.get("observedTimeUnixNano")),
        "_end_ns": None,
        "events": [],
        "exception": _exception([], attrs),
    }


def _otlp_documents(data: bytes | str | Mapping[str, Any] | list[Any]) -> list[Any]:
    try:
        doc = load_json(data, code="invalid_otlp")
    except MediaRejectedError:
        if isinstance(data, bytes | str):
            return load_json_lines(data, code="invalid_otlp")
        raise
    return doc if isinstance(doc, list) else [doc]


def parse_otlp_json(data: bytes | str | Mapping[str, Any]) -> ParsedRecords:
    """Parse OTLP/JSON traces and logs (single request or collector file-exporter NDJSON)."""
    records: list[dict[str, Any]] = []
    total = 0
    recognized = False
    for doc in _otlp_documents(data):
        if not isinstance(doc, Mapping):
            raise MediaRejectedError("invalid_otlp", "OTLP document must be a JSON object")
        for key, scope_key, item_key, kind in (
            ("resourceSpans", "scopeSpans", "spans", "span"),
            ("resourceLogs", "scopeLogs", "logRecords", "log"),
        ):
            for resource_block in doc.get(key) or []:
                recognized = True
                if not isinstance(resource_block, Mapping):
                    continue
                resource = _attributes((resource_block.get("resource") or {}).get("attributes"))
                service = resource.get("service.name")
                service = str(service)[:128] if service else None
                scopes = resource_block.get(scope_key) or resource_block.get("instrumentationLibrarySpans") or []
                for scope_block in scopes:
                    if not isinstance(scope_block, Mapping):
                        continue
                    scope_info = scope_block.get("scope") or scope_block.get("instrumentationLibrary") or {}
                    scope = (
                        str(scope_info.get("name"))[:128]
                        if isinstance(scope_info, Mapping) and scope_info.get("name")
                        else None
                    )
                    for item in scope_block.get(item_key) or []:
                        total += 1
                        if len(records) >= MAX_SPANS or not isinstance(item, Mapping):
                            continue
                        records.append(
                            _otlp_span(item, service, scope, resource)
                            if kind == "span"
                            else _otlp_log(item, service, scope)
                        )
            if doc.get("resourceMetrics"):
                recognized = True
    if not recognized:
        raise MediaRejectedError("invalid_otlp", "no resourceSpans or resourceLogs found (OTLP/JSON expected)")
    return _finish(records, total)


def _jaeger_tags(tags: Any) -> dict[str, Any]:
    if isinstance(tags, Mapping):
        return dict(tags)
    out: dict[str, Any] = {}
    for tag in tags or []:
        if isinstance(tag, Mapping) and isinstance(tag.get("key"), str):
            out[tag["key"]] = tag.get("value")
    return out


def _jaeger_traces(doc: Any) -> list[Mapping[str, Any]]:
    if isinstance(doc, Mapping) and isinstance(doc.get("data"), list):
        return [t for t in doc["data"] if isinstance(t, Mapping)]
    if isinstance(doc, Mapping) and isinstance(doc.get("spans"), list):
        return [doc]
    if isinstance(doc, list) and all(isinstance(t, Mapping) and "spans" in t for t in doc):
        return list(doc)
    raise MediaRejectedError("invalid_jaeger", "Jaeger JSON must contain 'data' traces or a 'spans' array")


def parse_jaeger(data: bytes | str | Mapping[str, Any] | list[Any]) -> ParsedRecords:
    """Parse a Jaeger UI/API JSON export (``{"data": [{traceID, spans, processes}]}``)."""
    doc = load_json(data, code="invalid_jaeger")
    records: list[dict[str, Any]] = []
    total = 0
    for trace in _jaeger_traces(doc):
        processes = trace.get("processes") if isinstance(trace.get("processes"), Mapping) else {}
        for span in trace.get("spans") or []:
            total += 1
            if len(records) >= MAX_SPANS or not isinstance(span, Mapping):
                continue
            tags = _jaeger_tags(span.get("tags"))
            process = processes.get(span.get("processID")) if isinstance(span.get("processID"), str) else None
            if not isinstance(process, Mapping):
                process = span.get("process") if isinstance(span.get("process"), Mapping) else {}
            parent = None
            for ref in span.get("references") or []:
                if isinstance(ref, Mapping) and ref.get("refType", "CHILD_OF") == "CHILD_OF":
                    parent = normalize_trace_id(ref.get("spanID"), length=16)
                    break
            if parent is None and span.get("parentSpanID"):
                parent = normalize_trace_id(span.get("parentSpanID"), length=16)
            events = []
            for log in (span.get("logs") or [])[:MAX_EVENTS_PER_SPAN]:
                if not isinstance(log, Mapping):
                    continue
                fields = _jaeger_tags(log.get("fields"))
                name = fields.get("event") or fields.get("message") or "log"
                if fields.get("event") == "error" or "error.kind" in fields or "error.object" in fields:
                    name = "exception"
                    fields = {
                        "exception.type": fields.get("error.kind") or fields.get("error.object"),
                        "exception.message": fields.get("message"),
                        "exception.stacktrace": fields.get("stack"),
                        **fields,
                    }
                ts = as_int(log.get("timestamp"))
                events.append(
                    {
                        "name": sanitize_text(str(name), max_len=128),
                        "_time_ns": ts * 1000 if ts is not None else None,
                        "attributes": sanitize_attributes(fields),
                        "raw_attributes": fields,
                    }
                )
            start_us = as_int(span.get("startTime"))
            duration_us = as_int(span.get("duration"))
            error = tags.get("error") in (True, "true") or str(tags.get("otel.status_code", "")).upper() == "ERROR"
            status_code = as_int(first(tags, "http.status_code", "http.response.status_code"))
            records.append(
                {
                    "signal": "span",
                    "trace_id": normalize_trace_id(span.get("traceID") or trace.get("traceID"), length=32),
                    "span_id": normalize_trace_id(span.get("spanID"), length=16),
                    "parent_span_id": parent,
                    "name": sanitize_text(span.get("operationName", ""), max_len=256),
                    "service": str(process.get("serviceName"))[:128] if process.get("serviceName") else None,
                    "scope": str(tags.get("otel.library.name") or tags.get("otel.scope.name") or "")[:128] or None,
                    "kind": str(tags.get("span.kind") or "UNSPECIFIED").upper()[:16],
                    "_start_ns": start_us * 1000 if start_us is not None else None,
                    "_end_ns": (start_us + duration_us) * 1000
                    if start_us is not None and duration_us is not None
                    else None,
                    "status": "ERROR" if error or (status_code is not None and status_code >= 500) else "UNSET",
                    "status_message": sanitize_text(tags.get("otel.status_description") or "", max_len=1000) or None,
                    "attributes": sanitize_attributes(tags),
                    "resource": sanitize_attributes(_jaeger_tags(process.get("tags"))),
                    "events": events,
                    "http": _http(tags),
                    "db": _db(tags),
                    "exception": _exception(events, tags),
                }
            )
    return _finish(records, total)
