# SPDX-License-Identifier: Apache-2.0
from __future__ import annotations

import gzip
import json
from pathlib import Path
from types import SimpleNamespace

import pytest

from bugclone_media import (
    parse_har,
    parse_jaeger,
    parse_log,
    parse_otlp_json,
    parse_playwright_trace,
    parse_sentry_event,
)
from bugclone_media.errors import MediaRejectedError
from bugclone_media.parsers import json_shape, sanitize_url, url_pattern

CANARY = "bcx_canary_0123456789abcdef0123456789abcdef"
EMAIL = "jane.roe@example.com"


def dump(value: object) -> str:
    return json.dumps(value, ensure_ascii=False)


@pytest.mark.req("TH-05", "T-10", "FR-08")
def test_har_strips_credentials_queries_cookies_and_payloads(synth: SimpleNamespace) -> None:
    sanitized, summaries = parse_har(json.dumps(synth.har()).encode())
    text = dump(sanitized) + dump(summaries)
    for secret in (
        CANARY,
        "s3cr3tsessionvalue",
        "abc123def456",
        "p4ssw0rd",
        "4111111111111111",
        EMAIL,
        "#frag",
        "203.0.113.10",
    ):
        assert secret not in text, secret
    entry = sanitized["log"]["entries"][1]
    assert entry["request"]["url"] == "https://shop.test/api/orders/123/ship?token=[REDACTED:query]"
    headers = {h["name"]: h["value"] for h in entry["request"]["headers"]}
    assert headers["Authorization"].startswith("[REDACTED") and "Cookie" not in headers
    assert entry["request"]["postData"]["_shape"]["properties"]["quantity"] == {"type": "integer"}
    assert entry["response"]["content"]["_errorFields"]["code"] == "INSUFFICIENT_STOCK"
    assert entry["_cookiesRemoved"] == 1
    assert sanitized["log"]["_bugclone"]["truncated"] is False
    failed = summaries[1]
    assert failed["failed"] and failed["status"] == 500 and failed["method"] == "POST"
    assert failed["url_pattern"] == "https://shop.test/api/orders/{id}/ship?token"
    assert summaries[0]["failed"] is False


@pytest.mark.req("FR-03")
def test_har_schema_errors() -> None:
    with pytest.raises(MediaRejectedError) as info:
        parse_har(b'{"log": {}}')
    assert info.value.reason_code == "invalid_har"
    with pytest.raises(MediaRejectedError):
        parse_har(b'{"log": {"entries": [1]}}')


@pytest.mark.req("FR-03", "TH-05")
def test_url_helpers() -> None:
    assert (
        sanitize_url("https://u:pw@Host.Example.com:8443/a/b?x=1&y=&z#f")
        == "https://host.example.com:8443/a/b?x=[REDACTED:query]&y&z"
    )
    assert sanitize_url("data:text/html;base64,PHNjcmlwdD4=") == "data:[REDACTED:inline-data]"
    assert (
        url_pattern("/api/users/42/orders/0d6f6f1c-7d0e-4f2a-9a49-1f5a5c3b2e10?b=1&a=2")
        == "/api/users/{id}/orders/{uuid}?a&b"
    )
    shape = json_shape({"a": [{"b": 1.5}], "c": None, "d": True})
    assert shape["properties"]["a"] == {
        "type": "array",
        "length": 1,
        "items": {"type": "object", "properties": {"b": {"type": "number"}}},
    }


@pytest.mark.req("FR-08", "TH-05")
def test_otlp_spans_are_normalized_and_redacted(synth: SimpleNamespace) -> None:
    records = parse_otlp_json(json.dumps(synth.otlp()).encode())
    assert records.total == 2 and not records.truncated
    root = next(r for r in records if r["span_id"] == "eee19b7ec3c1b174")
    assert root["trace_id"] == "5b8efff798038103d269b633813fc60c"
    assert root["service"] == "orders" and root["kind"] == "SERVER" and root["status"] == "ERROR"
    assert root["http"] == {
        "method": "POST",
        "status_code": 500,
        "route": "/api/orders/{id}/ship",
        "url": "https://shop.test/api/orders/7/ship?token=[REDACTED:query]",
    }
    assert root["exception"]["type"] == "InsufficientStockError"
    assert root["duration_ms"] == 250.0 and root["start_ms"] == 0.0
    assert root["events"][0]["time_ms"] == 200.0
    child = next(r for r in records if r["span_id"] == "aaa19b7ec3c1b174")
    assert child["parent_span_id"] == "eee19b7ec3c1b174" and child["kind"] == "CLIENT"
    assert child["db"]["system"] == "postgresql"
    text = dump(list(records))
    assert "hunter2hunter2" not in text and "buyer@example.org" not in text and "token=abc" not in text


@pytest.mark.req("FR-03", "FR-08")
def test_otlp_file_exporter_ndjson_gzip_and_logs(synth: SimpleNamespace) -> None:
    logs = {
        "resourceLogs": [
            {
                "resource": {"attributes": [{"key": "service.name", "value": {"stringValue": "web"}}]},
                "scopeLogs": [
                    {
                        "logRecords": [
                            {
                                "timeUnixNano": "1700000000300000000",
                                "severityNumber": 17,
                                "body": {"stringValue": f"failed for {EMAIL}"},
                            }
                        ]
                    }
                ],
            }
        ]
    }
    ndjson = (json.dumps(synth.otlp()) + "\n" + json.dumps(logs) + "\n").encode()
    records = parse_otlp_json(gzip.compress(ndjson))
    log = next(r for r in records if r["signal"] == "log")
    assert log["level"] == "ERROR" and EMAIL not in log["message"] and log["service"] == "web"
    with pytest.raises(MediaRejectedError) as info:
        parse_otlp_json(b'{"something": []}')
    assert info.value.reason_code == "invalid_otlp"


@pytest.mark.req("FR-08")
def test_jaeger_export(synth: SimpleNamespace) -> None:
    records = parse_jaeger(json.dumps(synth.jaeger()))
    root = next(r for r in records if r["name"] == "HTTP POST /ship")
    assert root["service"] == "orders" and root["status"] == "ERROR" and root["duration_ms"] == 250.0
    assert root["http"]["status_code"] == 500 and root["exception"]["type"] == "TimeoutError"
    child = next(r for r in records if r["name"] == "db.query")
    assert child["start_ms"] == 50.0 and child["parent_span_id"] == root["span_id"]
    with pytest.raises(MediaRejectedError):
        parse_jaeger(b'{"traces": []}')


@pytest.mark.req("FR-08", "TH-05", "TH-13")
def test_log_formats_and_stack_traces() -> None:
    lines = [
        json.dumps({"ts": "2026-01-02T10:00:00Z", "level": "info", "msg": "start", "service": "orders"}),
        json.dumps({"time": "2026-01-02T10:00:01Z", "level": 50, "msg": "ship failed", "err": {"type": "InsufficientStock", "message": "18 > 15"},
                    "trace_id": "abc", "password": "hunter2hunter2", "status": 500, "path": "/api/orders/7/ship"}),
        'time=2026-01-02T10:00:02Z level=warn msg="retrying request" attempt=2 api_key=sk_live_51HxQqQ2eZvKYlo2C0123456789abcdef',
        '203.0.113.9 - - [02/Jan/2026:10:00:03 +0000] "POST /api/orders/12/ship?token=zzz HTTP/1.1" 502 120',
        "2026-01-02 10:00:04,123 ERROR [main] com.shop.Orders - shipment rejected for " + EMAIL,
        "Traceback (most recent call last):",
        '  File "app.py", line 3, in <module>',
        "ValueError: quantity 18 exceeds 15",
        "plain line without structure",
    ]  # fmt: skip
    records = parse_log(("\n".join(lines) + "\n").encode())
    assert records.total == 6
    info, err, warn, access, text_rec, plain = records
    assert (info["format"], info["level"], info["fields"]) == ("json", "INFO", {"service": "orders"})
    assert err["level"] == "ERROR" and err["exception"]["type"] == "InsufficientStock" and err["trace_id"] == "abc"
    assert err["http"] == {"method": None, "path": "/api/orders/{id}/ship", "status_code": 500}
    assert warn["format"] == "logfmt" and warn["level"] == "WARN" and warn["message"] == "retrying request"
    assert access["format"] == "access" and access["level"] == "ERROR" and access["http"]["status_code"] == 502
    assert text_rec["level"] == "ERROR" and text_rec["line"] == 5 and text_rec["line_end"] == 8
    assert text_rec["exception"]["type"] == "ValueError" and "Traceback" in text_rec["stack"]
    assert plain["level"] is None and plain["line"] == 9
    blob = dump(list(records))
    for secret in ("hunter2hunter2", "sk_live_51HxQqQ2eZvKYlo2C0123456789abcdef", EMAIL, "token=zzz"):
        assert secret not in blob, secret


@pytest.mark.req("FR-08", "TH-05", "FR-06")
def test_playwright_trace(tmp_path: Path, synth: SimpleNamespace) -> None:
    path = synth.write(tmp_path, "trace.zip", synth.playwright())
    records = parse_playwright_trace(path)
    kinds = [r["kind"] for r in records]
    assert kinds[0] == "context" and {"action", "console", "page_error", "network", "screenshot"} <= set(kinds)
    context = records[0]
    assert context["browser"] == "chromium" and context["viewport"] == {"width": 1280, "height": 720}
    actions = {r["call_id"]: r for r in records if r["kind"] == "action"}
    assert actions["call@3"]["error"] == "Timeout 5000ms exceeded"
    assert actions["call@3"]["time_ms"] == 700.0 and actions["call@3"]["duration_ms"] == 5000.0
    assert actions["call@2"]["params"] == {"selector": "#password", "omitted": ["value"]}
    network = next(r for r in records if r["kind"] == "network")
    assert network["status"] == 500 and network["failed"] and network["error_fields"]["code"] == "INSUFFICIENT_STOCK"
    blob = dump(list(records))
    for secret in ("hunter2hunter2", EMAIL, "token=zzz", CANARY):
        assert secret not in blob, secret


@pytest.mark.req("FR-08", "TH-05")
def test_sentry_event_and_envelope(synth: SimpleNamespace) -> None:
    event = parse_sentry_event(json.dumps(synth.sentry()).encode())
    exc = event["exceptions"][0]
    assert exc["type"] == "TypeError" and exc["handled"] is False
    assert exc["frames"][-1] == {
        "filename": "https://shop.test/static/checkout.js?v=[REDACTED:query]",
        "function": "handleSubmit",
        "module": None,
        "lineno": 42,
        "colno": 7,
        "in_app": True,
    }
    assert event["breadcrumbs"][0]["http"]["status_code"] == 500
    assert event["request"] == {"method": "GET", "url": "https://shop.test/checkout?session=[REDACTED:query]"}
    assert event["user_present"] is True
    assert {"user", "extra", "request.headers", "request.cookies"} <= set(event["dropped"])
    blob = dump(event)
    for secret in (EMAIL, "hunter2", "198.51.100.7", "sk_live_51HxQqQ2eZvKYlo2C0123456789abcdef", "const id"):
        assert secret not in blob, secret
    envelope = "\n".join(
        [
            json.dumps({"event_id": "x"}),
            json.dumps({"type": "attachment"}),
            "{}",
            json.dumps({"type": "event"}),
            json.dumps(synth.sentry()),
        ]
    )
    assert parse_sentry_event(envelope.encode())["event_id"] == "fc6d8c0c43fc4630ad850ee518f1b9d0"
    with pytest.raises(MediaRejectedError) as info:
        parse_sentry_event(b'{"hello": "world"}')
    assert info.value.reason_code == "invalid_sentry_event"
