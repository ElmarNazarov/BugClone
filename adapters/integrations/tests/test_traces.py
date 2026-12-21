# SPDX-License-Identifier: Apache-2.0
from __future__ import annotations

import base64
import json
from collections.abc import AsyncIterator

import httpx
import pytest
import respx

from bugclone_domain.enums import FactKind
from bugclone_integrations.errors import IntegrationValidationError, PayloadTooLargeError, WebhookPayloadError
from bugclone_integrations.providers.tracing import JaegerClient, TempoClient
from bugclone_integrations.traces import (
    detect_trace_format,
    import_trace_file,
    normalize_id,
    parse_trace,
)

TRACE_ID = "4bf92f3577b34da6a3ce929d0e0e4736"
ROOT = "00f067aa0ba902b7"
CHILD = "b7ad6b7169203331"
DB = "c1d2e3f4a5b6c7d8"


def _attr(key: str, value: object) -> dict:
    if isinstance(value, bool):
        return {"key": key, "value": {"boolValue": value}}
    if isinstance(value, int):
        return {"key": key, "value": {"intValue": str(value)}}
    return {"key": key, "value": {"stringValue": value}}


def otlp_trace(trace_id: str = TRACE_ID, ids: tuple[str, str, str] = (ROOT, CHILD, DB)) -> dict:
    root, child, db = ids
    return {
        "resourceSpans": [
            {
                "resource": {"attributes": [_attr("service.name", "checkout"), _attr("host.name", "prod-7")]},
                "scopeSpans": [
                    {
                        "spans": [
                            {
                                "traceId": trace_id,
                                "spanId": root,
                                "name": "POST /api/pay",
                                "kind": 2,
                                "startTimeUnixNano": "1700000000000000000",
                                "endTimeUnixNano": "1700000000900000000",
                                "status": {"code": 2, "message": "upstream failed"},
                                "attributes": [
                                    _attr("http.request.method", "POST"),
                                    _attr("http.response.status_code", 500),
                                    _attr("url.full", "https://shop.example/api/pay?card=4111111111111111"),
                                    _attr("http.request.header.authorization", "Bearer secret"),
                                    _attr("enduser.id", "carol"),
                                ],
                            },
                            {
                                "traceId": trace_id,
                                "spanId": child,
                                "parentSpanId": root,
                                "name": "charge",
                                "kind": "SPAN_KIND_CLIENT",
                                "startTimeUnixNano": "1700000000100000000",
                                "endTimeUnixNano": "1700000000800000000",
                                "status": {"code": "STATUS_CODE_ERROR"},
                                "attributes": [
                                    _attr("http.response.status_code", 502),
                                    _attr("peer.service", "payments"),
                                ],
                                "events": [
                                    {
                                        "name": "exception",
                                        "attributes": [
                                            _attr("exception.type", "TimeoutError"),
                                            _attr("exception.message", "payments timed out"),
                                            _attr("exception.stacktrace", "Traceback ... secret"),
                                        ],
                                    }
                                ],
                            },
                        ]
                    }
                ],
            },
            {
                "resource": {"attributes": [_attr("service.name", "postgres")]},
                "scopeSpans": [
                    {
                        "spans": [
                            {
                                "traceId": trace_id,
                                "spanId": db,
                                "parentSpanId": root,
                                "name": "SELECT orders",
                                "startTimeUnixNano": "1700000000010000000",
                                "endTimeUnixNano": "1700000000050000000",
                                "attributes": [
                                    _attr("db.system", "postgresql"),
                                    _attr("db.statement", "SELECT * FROM users WHERE email='carol@example.com'"),
                                ],
                            }
                        ]
                    }
                ],
            },
        ]
    }


@pytest.mark.req("FP-22", "TH-13")
def test_otlp_parse_keeps_allowlisted_attributes_only() -> None:
    doc = parse_trace(json.dumps(otlp_trace()).encode())
    assert doc.format == "otlp" and doc.trace_ids == [TRACE_ID]
    assert doc.services == ["checkout", "postgres"]
    root = next(s for s in doc.spans if s.span_id == ROOT)
    assert root.kind == "server" and root.status == "error" and root.duration_ns == 900_000_000
    assert root.attributes == {"http.request.method": "POST", "http.response.status_code": 500, "url.full": "/api/pay"}
    text = doc.model_dump_json()
    for leaked in ("4111111111111111", "Bearer secret", "carol", "prod-7", "db.statement", "Traceback"):
        assert leaked not in text, leaked
    child = next(s for s in doc.spans if s.span_id == CHILD)
    assert child.kind == "client" and child.parent_span_id == ROOT
    assert child.events[0].attributes == {"exception.type": "TimeoutError", "exception.message": "payments timed out"}
    assert root.source_path == "$.resourceSpans[0].scopeSpans[0].spans[0]"


@pytest.mark.req("FP-22", "FR-38")
def test_trace_observations_summary_errors_and_slowest_span() -> None:
    doc, observations = import_trace_file(otlp_trace(), case_id="case_t", artifact_id="art_t")
    assert doc.format == "otlp"
    texts = [o.text_sanitized for o in observations]
    assert texts[0].startswith(f"Trace {TRACE_ID[:16]}: 3 spans across 2 service(s)")
    assert "root 'POST /api/pay' (checkout) took 900.0 ms" in texts[0]
    assert any("Span 'charge' in service 'checkout' failed (HTTP 502; exception TimeoutError" in t for t in texts)
    assert any(t.startswith("Slowest span 'charge'") and "78%" in t for t in texts)
    error_obs = [o for o in observations if o.locator is not None and o.locator.kind == "jsonpath"]
    assert error_obs and all(o.fact_kind == FactKind.OBSERVED for o in observations)
    summary = observations[0]
    assert summary.locator is not None and summary.locator.kind == "whole"


@pytest.mark.req("FP-22")
def test_tempo_base64_ids_and_batches() -> None:
    def b64(hex_id: str) -> str:
        return base64.b64encode(bytes.fromhex(hex_id)).decode()

    tempo = {"batches": otlp_trace(b64(TRACE_ID), (b64(ROOT), b64(CHILD), b64(DB)))["resourceSpans"]}
    doc = parse_trace(tempo)
    assert doc.format == "tempo"
    assert doc.trace_ids == [TRACE_ID]
    assert {s.span_id for s in doc.spans} == {ROOT, CHILD, DB}
    assert doc.spans[0].source_path.startswith("$.batches[0]")
    assert normalize_id("not-an-id", length=16) is None


@pytest.mark.req("FP-22", "TH-13")
def test_jaeger_parse() -> None:
    jaeger = {
        "data": [
            {
                "traceID": TRACE_ID,
                "processes": {"p1": {"serviceName": "frontend", "tags": [{"key": "ip", "value": "10.0.0.7"}]}},
                "spans": [
                    {
                        "traceID": TRACE_ID,
                        "spanID": ROOT,
                        "operationName": "GET /checkout",
                        "references": [],
                        "startTime": 1700000000000000,
                        "duration": 250000,
                        "processID": "p1",
                        "tags": [
                            {"key": "http.status_code", "type": "int64", "value": 503},
                            {"key": "http.url", "type": "string", "value": "https://web.example/checkout?coupon=X"},
                            {"key": "span.kind", "type": "string", "value": "server"},
                            {"key": "user.email", "type": "string", "value": "dave@example.com"},
                        ],
                        "logs": [
                            {
                                "timestamp": 1,
                                "fields": [{"key": "event", "value": "error"}, {"key": "message", "value": "boom"}],
                            }
                        ],
                    },
                    {
                        "traceID": TRACE_ID,
                        "spanID": CHILD,
                        "operationName": "render",
                        "references": [{"refType": "CHILD_OF", "traceID": TRACE_ID, "spanID": ROOT}],
                        "startTime": 1700000000010000,
                        "duration": 1000,
                        "processID": "p1",
                        "tags": [{"key": "error", "type": "bool", "value": True}],
                    },
                ],
            }
        ]
    }
    assert detect_trace_format(jaeger) == "jaeger"
    doc = parse_trace(json.dumps(jaeger))
    root = next(s for s in doc.spans if s.span_id == ROOT)
    assert root.service == "frontend" and root.kind == "server"
    assert root.status == "error"  # HTTP 503
    assert root.attributes["http.url"] == "/checkout"
    assert root.duration_ns == 250_000_000
    child = next(s for s in doc.spans if s.span_id == CHILD)
    assert child.parent_span_id == ROOT and child.status == "error"
    assert "dave@example.com" not in doc.model_dump_json() and "10.0.0.7" not in doc.model_dump_json()
    assert root.source_path == "$.data[0].spans[0]"


@pytest.mark.req("FP-22", "NFR-26")
def test_limits_and_malformed_input() -> None:
    doc = parse_trace(otlp_trace(), max_spans=2)
    assert doc.truncated and len(doc.spans) == 2
    with pytest.raises(WebhookPayloadError):
        parse_trace(b"{not json")
    with pytest.raises(WebhookPayloadError):
        parse_trace({"hello": "world"})
    from bugclone_integrations.traces import load_json

    with pytest.raises(PayloadTooLargeError):
        load_json(b"[" + b" " * 100 + b"]", max_bytes=10)


@pytest.fixture
async def jaeger(make_client) -> AsyncIterator[JaegerClient]:
    client = make_client(JaegerClient, {"base_url": "https://jaeger.example"})
    yield client
    await client.aclose()


@pytest.mark.req("FP-22")
async def test_jaeger_and_tempo_fetch(jaeger, make_client, tokens) -> None:
    jaeger_doc = {
        "data": [
            {
                "traceID": TRACE_ID,
                "processes": {},
                "spans": [{"traceID": TRACE_ID, "spanID": ROOT, "operationName": "op", "startTime": 1, "duration": 2}],
            }
        ]
    }
    async with respx.mock(base_url="https://jaeger.example", assert_all_called=True) as mock:
        route = mock.get(f"/api/traces/{TRACE_ID}").mock(return_value=httpx.Response(200, json=jaeger_doc))
        doc, observations = await jaeger.import_trace(TRACE_ID.upper(), case_id="case_j")
    assert "authorization" not in route.calls.last.request.headers
    assert doc.trace_ids == [TRACE_ID] and observations

    with pytest.raises(IntegrationValidationError):
        await jaeger.fetch_trace("../../admin")

    tempo = make_client(
        TempoClient, {"base_url": "https://tempo.example", "auth_scheme": "bearer"}, secret_ref="env:TRACE_TOKEN_T"
    )
    async with respx.mock(base_url="https://tempo.example") as mock:
        route = mock.get(f"/api/traces/{TRACE_ID}").mock(
            return_value=httpx.Response(200, json={"batches": otlp_trace()["resourceSpans"]})
        )
        doc = await tempo.fetch_trace(TRACE_ID)
        mock.get("/ready").mock(return_value=httpx.Response(200, text="ready"))
        health = await tempo.test_connection()
    await tempo.aclose()
    assert route.calls.last.request.headers["authorization"] == f"Bearer {tokens['TRACE_TOKEN_T']}"
    assert doc.format == "tempo" and len(doc.spans) == 3
    assert health.ok


@pytest.mark.req("FP-22")
def test_bearer_trace_backend_needs_secret(make_client) -> None:
    with pytest.raises(IntegrationValidationError):
        make_client(TempoClient, {"base_url": "https://tempo.example", "auth_scheme": "bearer"})
