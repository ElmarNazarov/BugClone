# SPDX-License-Identifier: Apache-2.0
"""OTLP JSON, Jaeger JSON and Grafana Tempo trace import -> sanitized spans and observations (FP-22).

The supported field set is finite (spec §12.3): span identity, service, name, kind, timing,
status, an allowlist of semantic-convention attributes and exception events. URL attributes keep
the path only; SQL statements, headers, user agents, peer addresses and arbitrary attributes are
dropped. No live tracing backend is required: files work offline.
"""

from __future__ import annotations

import base64
import binascii
import json
from collections.abc import Mapping
from typing import Any, Literal
from urllib.parse import urlsplit

from pydantic import Field

from bugclone_domain.enums import ConfidenceClass, FactKind
from bugclone_domain.ids import new_id
from bugclone_domain.models.common import Locator, StrictModel
from bugclone_domain.models.evidence import Observation
from bugclone_integrations.errors import PayloadTooLargeError, WebhookPayloadError
from bugclone_integrations.redaction import DefaultRedactor, RedactionFinding, Redactor, merge_findings

MAX_TRACE_BYTES = 50 * 1024 * 1024
DEFAULT_MAX_SPANS = 20_000

AttrValue = str | int | float | bool

ATTRIBUTE_ALLOWLIST = frozenset(
    {
        "http.method",
        "http.request.method",
        "http.status_code",
        "http.response.status_code",
        "http.route",
        "http.target",
        "http.url",
        "url.full",
        "url.path",
        "http.scheme",
        "db.system",
        "db.operation",
        "db.operation.name",
        "db.sql.table",
        "db.collection.name",
        "rpc.system",
        "rpc.service",
        "rpc.method",
        "rpc.grpc.status_code",
        "messaging.system",
        "messaging.operation",
        "messaging.destination.name",
        "exception.type",
        "exception.message",
        "error.type",
        "error",
        "otel.status_code",
        "otel.status_description",
        "span.kind",
        "service.version",
        "deployment.environment",
        "deployment.environment.name",
        "component",
        "code.function",
        "code.filepath",
        "code.lineno",
        "code.namespace",
        "peer.service",
    }
)
URL_ATTRIBUTES = frozenset({"http.url", "url.full", "http.target", "url.path"})
EVENT_ATTRIBUTE_ALLOWLIST = frozenset({"exception.type", "exception.message", "event", "error.kind", "message"})
_KIND_NAMES = {1: "internal", 2: "server", 3: "client", 4: "producer", 5: "consumer"}


class SpanEvent(StrictModel):
    name: str
    attributes: dict[str, AttrValue] = Field(default_factory=dict)


class TraceSpan(StrictModel):
    trace_id: str
    span_id: str
    parent_span_id: str | None = None
    service: str | None = None
    name: str
    kind: str | None = None
    start_unix_ns: int | None = None
    duration_ns: int | None = None
    status: Literal["ok", "error", "unset"] = "unset"
    status_message: str | None = None
    attributes: dict[str, AttrValue] = Field(default_factory=dict)
    events: list[SpanEvent] = Field(default_factory=list)
    source_path: str

    @property
    def http_status(self) -> int | None:
        for key in ("http.response.status_code", "http.status_code"):
            value = self.attributes.get(key)
            if isinstance(value, int) and not isinstance(value, bool):
                return value
            if isinstance(value, str) and value.isdigit():
                return int(value)
        return None


class TraceDocument(StrictModel):
    format: Literal["otlp", "jaeger", "tempo"]
    trace_ids: list[str] = Field(default_factory=list)
    spans: list[TraceSpan] = Field(default_factory=list)
    services: list[str] = Field(default_factory=list)
    truncated: bool = False
    redactions: list[RedactionFinding] = Field(default_factory=list)


def _payload_error(message: str) -> WebhookPayloadError:
    return WebhookPayloadError(message, provider="trace", operation="parse_trace")


def load_json(data: bytes | str | Mapping[str, Any] | list[Any], *, max_bytes: int = MAX_TRACE_BYTES) -> Any:
    if isinstance(data, Mapping | list):
        return data
    raw = data.encode("utf-8") if isinstance(data, str) else data
    if len(raw) > max_bytes:
        raise PayloadTooLargeError(f"trace file exceeds {max_bytes} bytes", provider="trace", operation="parse_trace")
    try:
        return json.loads(raw)
    except (ValueError, UnicodeDecodeError):
        raise _payload_error("trace file is not valid JSON") from None


def normalize_id(value: Any, *, length: int) -> str | None:
    """OTLP/JSON ids are hex; Tempo's protobuf JSON uses base64. Return lower-case hex."""
    if not isinstance(value, str) or not value:
        return None
    text = value.strip()
    if len(text) in (16, 32) and all(c in "0123456789abcdefABCDEF" for c in text):
        return text.lower().rjust(length, "0")
    try:
        decoded = base64.b64decode(text, validate=True)
    except (binascii.Error, ValueError):
        return None
    if len(decoded) not in (8, 16):
        return None
    return decoded.hex().rjust(length, "0")


class _Cleaner:
    def __init__(self, redactor: Redactor) -> None:
        self.redactor = redactor
        self.findings: list[RedactionFinding] = []

    def text(self, value: str, limit: int = 500) -> str:
        result = self.redactor.redact(value[: limit * 4])
        self.findings = merge_findings(self.findings, result.findings)
        if result.blocked:
            return "[withheld]"
        return result.text[:limit]

    def attr(self, key: str, value: Any) -> AttrValue | None:
        if isinstance(value, bool | int | float):
            return value
        if not isinstance(value, str):
            return None
        if key in URL_ATTRIBUTES:
            try:
                value = urlsplit(value).path or "/"
            except ValueError:
                return None
        return self.text(value, 500)

    def attributes(self, pairs: list[tuple[str, Any]], allow: frozenset[str]) -> dict[str, AttrValue]:
        out: dict[str, AttrValue] = {}
        for key, value in pairs:
            if key in allow:
                cleaned = self.attr(key, value)
                if cleaned is not None:
                    out[key] = cleaned
        return out


def _otlp_value(value: Any) -> Any:
    if not isinstance(value, Mapping):
        return None
    if "stringValue" in value:
        return value["stringValue"]
    if "intValue" in value:
        try:
            return int(value["intValue"])
        except (TypeError, ValueError):
            return None
    if "doubleValue" in value:
        try:
            return float(value["doubleValue"])
        except (TypeError, ValueError):
            return None
    if "boolValue" in value:
        return bool(value["boolValue"])
    if "arrayValue" in value:
        items = [_otlp_value(v) for v in (value["arrayValue"] or {}).get("values", []) or []]
        strings = [str(i) for i in items if isinstance(i, str | int | float)]
        return ",".join(strings) if strings else None
    return None


def _otlp_pairs(attributes: Any) -> list[tuple[str, Any]]:
    pairs: list[tuple[str, Any]] = []
    for item in attributes or []:
        if isinstance(item, Mapping) and isinstance(item.get("key"), str):
            pairs.append((item["key"], _otlp_value(item.get("value"))))
    return pairs


def _int(value: Any) -> int | None:
    if isinstance(value, bool):
        return None
    if isinstance(value, int):
        return value
    if isinstance(value, str) and value.strip().isdigit():
        return int(value.strip())
    return None


def _otlp_status(status: Any) -> tuple[Literal["ok", "error", "unset"], str | None]:
    if not isinstance(status, Mapping):
        return "unset", None
    code = status.get("code")
    message = status.get("message") if isinstance(status.get("message"), str) else None
    if code in (2, "2", "STATUS_CODE_ERROR"):
        return "error", message
    if code in (1, "1", "STATUS_CODE_OK"):
        return "ok", message
    return "unset", message


def _otlp_kind(kind: Any) -> str | None:
    if isinstance(kind, int):
        return _KIND_NAMES.get(kind)
    if isinstance(kind, str):
        name = kind.removeprefix("SPAN_KIND_").lower()
        return name if name in _KIND_NAMES.values() else None
    return None


def _finish(
    fmt: Literal["otlp", "jaeger", "tempo"], spans: list[TraceSpan], truncated: bool, cleaner: _Cleaner
) -> TraceDocument:
    for span in spans:
        status_code = span.http_status
        if span.status != "error" and (
            (status_code is not None and status_code >= 500)
            or span.attributes.get("error") is True
            or str(span.attributes.get("otel.status_code", "")).upper() == "ERROR"
        ):
            span.status = "error"
    return TraceDocument(
        format=fmt,
        trace_ids=sorted({s.trace_id for s in spans}),
        spans=spans,
        services=sorted({s.service for s in spans if s.service}),
        truncated=truncated,
        redactions=cleaner.findings,
    )


def parse_otlp_trace(
    data: bytes | str | Mapping[str, Any],
    *,
    redactor: Redactor | None = None,
    max_spans: int = DEFAULT_MAX_SPANS,
    fmt: Literal["otlp", "tempo"] = "otlp",
) -> TraceDocument:
    """Parse OTLP/JSON (``resourceSpans``) and Tempo (``batches`` / ``trace.resourceSpans``)."""
    doc = load_json(data)
    if not isinstance(doc, Mapping):
        raise _payload_error("OTLP trace must be a JSON object")
    root_key = "resourceSpans"
    container: Mapping[str, Any] = doc
    if isinstance(doc.get("trace"), Mapping):
        container = doc["trace"]
    if "batches" in container and "resourceSpans" not in container:
        root_key = "batches"
    resource_spans = container.get(root_key)
    if not isinstance(resource_spans, list):
        raise _payload_error("OTLP trace has no resourceSpans/batches array")
    prefix = "$.trace" if container is not doc else "$"
    cleaner = _Cleaner(redactor or DefaultRedactor())
    spans: list[TraceSpan] = []
    truncated = False
    for r_index, resource_span in enumerate(resource_spans):
        if not isinstance(resource_span, Mapping):
            continue
        resource = resource_span.get("resource") if isinstance(resource_span.get("resource"), Mapping) else {}
        resource_attrs = dict(_otlp_pairs(resource.get("attributes")))
        service_raw = resource_attrs.get("service.name")
        service = cleaner.text(service_raw, 200) if isinstance(service_raw, str) else None
        scope_key = "scopeSpans" if "scopeSpans" in resource_span else "instrumentationLibrarySpans"
        for s_index, scope_span in enumerate(resource_span.get(scope_key) or []):
            if not isinstance(scope_span, Mapping):
                continue
            for p_index, span in enumerate(scope_span.get("spans") or []):
                if not isinstance(span, Mapping):
                    continue
                if len(spans) >= max_spans:
                    truncated = True
                    break
                trace_id = normalize_id(span.get("traceId"), length=32)
                span_id = normalize_id(span.get("spanId"), length=16)
                if not trace_id or not span_id:
                    continue
                start = _int(span.get("startTimeUnixNano"))
                end = _int(span.get("endTimeUnixNano"))
                status, status_message = _otlp_status(span.get("status"))
                events = []
                for event in (span.get("events") or [])[:20]:
                    if isinstance(event, Mapping) and isinstance(event.get("name"), str):
                        events.append(
                            SpanEvent(
                                name=cleaner.text(event["name"], 100),
                                attributes=cleaner.attributes(
                                    _otlp_pairs(event.get("attributes")), EVENT_ATTRIBUTE_ALLOWLIST
                                ),
                            )
                        )
                spans.append(
                    TraceSpan(
                        trace_id=trace_id,
                        span_id=span_id,
                        parent_span_id=normalize_id(span.get("parentSpanId"), length=16),
                        service=service,
                        name=cleaner.text(str(span.get("name") or "unnamed"), 300),
                        kind=_otlp_kind(span.get("kind")),
                        start_unix_ns=start,
                        duration_ns=(end - start) if start is not None and end is not None and end >= start else None,
                        status=status,
                        status_message=cleaner.text(status_message, 500) if status_message else None,
                        attributes=cleaner.attributes(_otlp_pairs(span.get("attributes")), ATTRIBUTE_ALLOWLIST),
                        events=events,
                        source_path=f"{prefix}.{root_key}[{r_index}].{scope_key}[{s_index}].spans[{p_index}]",
                    )
                )
    return _finish(fmt, spans, truncated, cleaner)


def _jaeger_pairs(items: Any) -> list[tuple[str, Any]]:
    pairs: list[tuple[str, Any]] = []
    for item in items or []:
        if isinstance(item, Mapping) and isinstance(item.get("key"), str):
            pairs.append((item["key"], item.get("value")))
    return pairs


def parse_jaeger_trace(
    data: bytes | str | Mapping[str, Any] | list[Any],
    *,
    redactor: Redactor | None = None,
    max_spans: int = DEFAULT_MAX_SPANS,
) -> TraceDocument:
    """Parse the Jaeger query-API / UI export JSON (``{"data": [{traceID, spans, processes}]}``)."""
    doc = load_json(data)
    if isinstance(doc, Mapping) and isinstance(doc.get("data"), list):
        traces, prefix = doc["data"], "$.data"
    elif isinstance(doc, Mapping) and isinstance(doc.get("spans"), list):
        traces, prefix = [doc], "$"
    elif isinstance(doc, list):
        traces, prefix = doc, "$"
    else:
        raise _payload_error("Jaeger trace must contain data[] or spans[]")
    cleaner = _Cleaner(redactor or DefaultRedactor())
    spans: list[TraceSpan] = []
    truncated = False
    for t_index, trace in enumerate(traces):
        if not isinstance(trace, Mapping):
            continue
        processes = trace.get("processes") if isinstance(trace.get("processes"), Mapping) else {}
        base = f"{prefix}[{t_index}]" if prefix == "$.data" or isinstance(doc, list) else "$"
        for s_index, span in enumerate(trace.get("spans") or []):
            if not isinstance(span, Mapping):
                continue
            if len(spans) >= max_spans:
                truncated = True
                break
            trace_id = normalize_id(span.get("traceID") or trace.get("traceID"), length=32)
            span_id = normalize_id(span.get("spanID"), length=16)
            if not trace_id or not span_id:
                continue
            parent = None
            for ref in span.get("references") or []:
                if isinstance(ref, Mapping) and ref.get("refType") in ("CHILD_OF", "FOLLOWS_FROM"):
                    parent = normalize_id(ref.get("spanID"), length=16)
                    if ref.get("refType") == "CHILD_OF":
                        break
            process = processes.get(span.get("processID")) if isinstance(span.get("processID"), str) else None
            service_raw = (process or {}).get("serviceName") if isinstance(process, Mapping) else None
            tags = _jaeger_pairs(span.get("tags"))
            tag_map = dict(tags)
            start_us = _int(span.get("startTime"))
            duration_us = _int(span.get("duration"))
            status: Literal["ok", "error", "unset"] = "unset"
            if tag_map.get("error") in (True, "true") or str(tag_map.get("otel.status_code", "")).upper() == "ERROR":
                status = "error"
            elif str(tag_map.get("otel.status_code", "")).upper() == "OK":
                status = "ok"
            events = []
            for log in (span.get("logs") or [])[:20]:
                if not isinstance(log, Mapping):
                    continue
                fields = _jaeger_pairs(log.get("fields"))
                name = dict(fields).get("event")
                events.append(
                    SpanEvent(
                        name=cleaner.text(name if isinstance(name, str) else "log", 100),
                        attributes=cleaner.attributes(fields, EVENT_ATTRIBUTE_ALLOWLIST),
                    )
                )
            kind = tag_map.get("span.kind")
            spans.append(
                TraceSpan(
                    trace_id=trace_id,
                    span_id=span_id,
                    parent_span_id=parent,
                    service=cleaner.text(service_raw, 200) if isinstance(service_raw, str) else None,
                    name=cleaner.text(str(span.get("operationName") or "unnamed"), 300),
                    kind=kind if isinstance(kind, str) and kind in _KIND_NAMES.values() else None,
                    start_unix_ns=start_us * 1000 if start_us is not None else None,
                    duration_ns=duration_us * 1000 if duration_us is not None else None,
                    status=status,
                    status_message=None,
                    attributes=cleaner.attributes(tags, ATTRIBUTE_ALLOWLIST),
                    events=events,
                    source_path=f"{base}.spans[{s_index}]",
                )
            )
    return _finish("jaeger", spans, truncated, cleaner)


def detect_trace_format(doc: Any) -> Literal["otlp", "jaeger", "tempo"]:
    if isinstance(doc, Mapping):
        if "resourceSpans" in doc:
            return "otlp"
        if "batches" in doc or isinstance(doc.get("trace"), Mapping):
            return "tempo"
        if isinstance(doc.get("data"), list) or isinstance(doc.get("spans"), list):
            return "jaeger"
    if isinstance(doc, list):
        return "jaeger"
    raise _payload_error("unrecognized trace format (expected OTLP JSON, Tempo or Jaeger JSON)")


def parse_trace(
    data: bytes | str | Mapping[str, Any] | list[Any],
    *,
    format: Literal["auto", "otlp", "jaeger", "tempo"] = "auto",
    redactor: Redactor | None = None,
    max_spans: int = DEFAULT_MAX_SPANS,
) -> TraceDocument:
    doc = load_json(data)
    fmt = detect_trace_format(doc) if format == "auto" else format
    if fmt == "jaeger":
        return parse_jaeger_trace(doc, redactor=redactor, max_spans=max_spans)
    return parse_otlp_trace(doc, redactor=redactor, max_spans=max_spans, fmt=fmt)


def _ms(ns: int | None) -> str:
    return f"{ns / 1_000_000:.1f} ms" if ns is not None else "unknown duration"


def _observation(
    *, case_id: str, artifact_id: str | None, text: str, locator_kind: str, path: str | None, data: dict[str, Any]
) -> Observation:
    if artifact_id:
        locator = (
            Locator(artifact_id=artifact_id, kind="jsonpath", jsonpath=path)
            if locator_kind == "jsonpath"
            else Locator(artifact_id=artifact_id, kind="whole")
        )
        return Observation(
            id=new_id(),
            case_id=case_id,
            source_artifact_id=artifact_id,
            locator=locator,
            fact_kind=FactKind.OBSERVED,
            text_sanitized=text[:4000],
            confidence_class=ConfidenceClass.LIKELY,
            extractor="trace-import",
            data=data,
        )
    return Observation(
        id=new_id(),
        case_id=case_id,
        fact_kind=FactKind.REPORTED,
        text_sanitized=text[:4000],
        confidence_class=ConfidenceClass.UNCERTAIN,
        extractor="trace-import",
        data={**data, "jsonpath": path} if path else data,
    )


def trace_observations(
    doc: TraceDocument, *, case_id: str, artifact_id: str | None = None, max_error_spans: int = 10
) -> list[Observation]:
    """Observations: one trace summary per trace, failing spans and the slowest span.

    Locators point into the *original* trace file (``source_path``), which must be the artifact
    referenced by ``artifact_id``.
    """
    out: list[Observation] = []
    for trace_id in doc.trace_ids:
        spans = [s for s in doc.spans if s.trace_id == trace_id]
        ids = {s.span_id for s in spans}
        roots = [s for s in spans if not s.parent_span_id or s.parent_span_id not in ids]
        roots.sort(key=lambda s: s.start_unix_ns or 0)
        root = roots[0] if roots else None
        services = sorted({s.service for s in spans if s.service})
        errors = [s for s in spans if s.status == "error"]
        summary = (
            f"Trace {trace_id[:16]}: {len(spans)} spans across {len(services)} service(s)"
            + (f" ({', '.join(services[:8])})" if services else "")
            + (
                f"; root '{root.name}' ({root.service or 'unknown service'}) took {_ms(root.duration_ns)}"
                if root
                else ""
            )
            + f"; {len(errors)} failing span(s)"
            + ("; trace truncated at the span limit" if doc.truncated else "")
        )
        out.append(
            _observation(
                case_id=case_id,
                artifact_id=artifact_id,
                text=summary,
                locator_kind="whole",
                path=None,
                data={
                    "trace_id": trace_id,
                    "span_count": len(spans),
                    "services": services,
                    "error_span_count": len(errors),
                    "root_span_id": root.span_id if root else None,
                    "format": doc.format,
                },
            )
        )
        for span in errors[:max_error_spans]:
            details = []
            if span.http_status is not None:
                details.append(f"HTTP {span.http_status}")
            route = (
                span.attributes.get("http.route")
                or span.attributes.get("url.path")
                or span.attributes.get("http.target")
            )
            if route:
                details.append(f"route {route}")
            for event in span.events:
                exc_type = event.attributes.get("exception.type")
                if exc_type:
                    exc_msg = event.attributes.get("exception.message")
                    details.append(f"exception {exc_type}" + (f": {exc_msg}" if exc_msg else ""))
                    break
            if span.status_message:
                details.append(f"status message: {span.status_message}")
            text = f"Span '{span.name}' in service '{span.service or 'unknown'}' failed" + (
                f" ({'; '.join(details)})" if details else ""
            )
            out.append(
                _observation(
                    case_id=case_id,
                    artifact_id=artifact_id,
                    text=text,
                    locator_kind="jsonpath",
                    path=span.source_path,
                    data={
                        "trace_id": span.trace_id,
                        "span_id": span.span_id,
                        "service": span.service,
                        "name": span.name,
                        "http_status": span.http_status,
                        "duration_ns": span.duration_ns,
                        "attributes": dict(span.attributes),
                    },
                )
            )
        timed = [s for s in spans if s.duration_ns is not None and s is not root]
        if timed and root is not None and root.duration_ns:
            slowest = max(timed, key=lambda s: s.duration_ns or 0)
            share = (slowest.duration_ns or 0) / root.duration_ns * 100
            out.append(
                _observation(
                    case_id=case_id,
                    artifact_id=artifact_id,
                    text=(
                        f"Slowest span '{slowest.name}' ({slowest.service or 'unknown service'}) took "
                        f"{_ms(slowest.duration_ns)} ({share:.0f}% of the root span)"
                    ),
                    locator_kind="jsonpath",
                    path=slowest.source_path,
                    data={"span_id": slowest.span_id, "duration_ns": slowest.duration_ns},
                )
            )
    return out


def import_trace_file(
    data: bytes | str | Mapping[str, Any] | list[Any],
    *,
    case_id: str,
    artifact_id: str | None = None,
    format: Literal["auto", "otlp", "jaeger", "tempo"] = "auto",
    redactor: Redactor | None = None,
    max_spans: int = DEFAULT_MAX_SPANS,
) -> tuple[TraceDocument, list[Observation]]:
    doc = parse_trace(data, format=format, redactor=redactor, max_spans=max_spans)
    return doc, trace_observations(doc, case_id=case_id, artifact_id=artifact_id)


__all__ = [
    "ATTRIBUTE_ALLOWLIST",
    "SpanEvent",
    "TraceDocument",
    "TraceSpan",
    "detect_trace_format",
    "import_trace_file",
    "normalize_id",
    "parse_jaeger_trace",
    "parse_otlp_trace",
    "parse_trace",
    "trace_observations",
]
