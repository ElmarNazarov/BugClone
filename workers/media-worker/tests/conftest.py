# SPDX-License-Identifier: Apache-2.0
"""Synthetic fixtures for media tests. Every input is generated here; no real user data."""

from __future__ import annotations

import io
import json
import struct
import zipfile
from collections.abc import Iterator
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
from PIL import Image, ImageDraw

from bugclone_media.tools import clear_tool_cache
from bugclone_privacy import report_reserved_email_domains


@pytest.fixture(autouse=True)
def _fresh_tool_cache(monkeypatch: pytest.MonkeyPatch) -> Iterator[None]:
    # Host-independent defaults: container mode only where a test opts in (docker tests set these).
    for env in ("BUGCLONE_MEDIA_IMAGE", "BUGCLONE_MEDIA_TOOLS", "BUGCLONE_MEDIA_CONTAINER_PREFIX"):
        monkeypatch.delenv(env, raising=False)
    clear_tool_cache()
    yield
    clear_tool_cache()


@pytest.fixture(autouse=True)
def _reserved_emails_reported() -> Iterator[None]:
    # NFR-29: planted addresses use reserved domains (example.com/.org), which the detectors treat as
    # fictional by default; report them here so the tests still prove that addresses are redacted.
    with report_reserved_email_domains():
        yield


def png_bytes(
    width: int = 64, height: int = 48, color: tuple[int, int, int] = (200, 30, 30), fmt: str = "PNG"
) -> bytes:
    image = Image.new("RGB", (width, height), color)
    ImageDraw.Draw(image).rectangle((4, 4, width // 2, height // 2), fill=(10, 10, 240))
    buf = io.BytesIO()
    image.save(buf, format=fmt)
    return buf.getvalue()


def box(kind: bytes, payload: bytes) -> bytes:
    return struct.pack(">I", 8 + len(payload)) + kind + payload


def mp4_bytes(
    *, seconds: float = 12.5, timescale: int = 1000, width: int = 1280, height: int = 720, with_moov: bool = True
) -> bytes:
    ftyp = box(b"ftyp", b"isom" + struct.pack(">I", 512) + b"isomiso2avc1mp41")
    mvhd = b"\x00\x00\x00\x00" + struct.pack(">IIII", 0, 0, timescale, int(seconds * timescale)) + b"\x00" * 80
    tkhd = (
        b"\x00\x00\x00\x07"
        + struct.pack(">IIII", 0, 0, 1, 0)
        + struct.pack(">I", int(seconds * timescale))
        + b"\x00" * 8
        + b"\x00" * 8
        + b"\x00" * 36
        + struct.pack(">II", width << 16, height << 16)
    )
    moov = box(b"moov", box(b"mvhd", mvhd) + box(b"trak", box(b"tkhd", tkhd)))
    mdat = box(b"mdat", b"\x00" * 256)
    return ftyp + (moov if with_moov else b"") + mdat


def _ebml(ident: bytes, data: bytes) -> bytes:
    return ident + b"\x01" + len(data).to_bytes(7, "big") + data


def webm_bytes(*, seconds: float = 12.345, width: int = 640, height: int = 480, with_duration: bool = True) -> bytes:
    header = _ebml(b"\x1a\x45\xdf\xa3", _ebml(b"\x42\x82", b"webm"))
    info_children = _ebml(b"\x2a\xd7\xb1", (1_000_000).to_bytes(3, "big"))
    if with_duration:
        info_children += _ebml(b"\x44\x89", struct.pack(">d", seconds * 1000.0))
    info = _ebml(b"\x15\x49\xa9\x66", info_children)
    video = _ebml(b"\xe0", _ebml(b"\xb0", width.to_bytes(2, "big")) + _ebml(b"\xba", height.to_bytes(2, "big")))
    tracks = _ebml(b"\x16\x54\xae\x6b", _ebml(b"\xae", video))
    cluster = _ebml(b"\x1f\x43\xb6\x75", b"\x00" * 32)
    return header + _ebml(b"\x18\x53\x80\x67", info + tracks + cluster)


def avi_bytes(*, usec_per_frame: int = 40_000, frames: int = 250, width: int = 320, height: int = 240) -> bytes:
    avih = struct.pack("<14I", usec_per_frame, 0, 0, 0, frames, 0, 1, 0, width, height, 0, 0, 0, 0)
    hdrl = b"hdrl" + b"avih" + struct.pack("<I", len(avih)) + avih
    lst = b"LIST" + struct.pack("<I", len(hdrl)) + hdrl
    body = b"AVI " + lst + b"JUNK" + struct.pack("<I", 16) + b"\x00" * 16
    return b"RIFF" + struct.pack("<I", len(body)) + body


def pdf_bytes(pages: list[str], *, catalog_extra: str = "") -> bytes:
    """Minimal valid PDF with one Helvetica text line per page."""
    objects: list[bytes] = []
    page_ids = []
    font_id = 3 + 2 * len(pages)
    for index, text in enumerate(pages):
        page_id = 3 + 2 * index
        page_ids.append(page_id)
        escaped = text.replace("\\", "\\\\").replace("(", "\\(").replace(")", "\\)")
        stream = f"BT /F1 12 Tf 72 720 Td ({escaped}) Tj ET".encode("latin-1")
        objects.append(
            f"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 612 792] /Contents {page_id + 1} 0 R "
            f"/Resources << /Font << /F1 {font_id} 0 R >> >> >>".encode()
        )
        objects.append(b"<< /Length " + str(len(stream)).encode() + b" >>\nstream\n" + stream + b"\nendstream")
    kids = " ".join(f"{i} 0 R" for i in page_ids)
    all_objects = [
        f"<< /Type /Catalog /Pages 2 0 R {catalog_extra}>>".encode(),
        f"<< /Type /Pages /Kids [{kids}] /Count {len(pages)} >>".encode(),
        *objects,
        b"<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>",
    ]
    out = bytearray(b"%PDF-1.4\n")
    offsets = []
    for number, body in enumerate(all_objects, start=1):
        offsets.append(len(out))
        out += f"{number} 0 obj\n".encode() + body + b"\nendobj\n"
    xref = len(out)
    out += f"xref\n0 {len(all_objects) + 1}\n0000000000 65535 f \n".encode()
    for offset in offsets:
        out += f"{offset:010d} 00000 n \n".encode()
    out += f"trailer\n<< /Size {len(all_objects) + 1} /Root 1 0 R >>\nstartxref\n{xref}\n%%EOF\n".encode()
    return bytes(out)


def har_dict() -> dict[str, Any]:
    def entry(method: str, url: str, status: int, *, body: str = "", time: float = 120.0) -> dict[str, Any]:
        return {
            "startedDateTime": "2026-01-02T10:00:00.000Z",
            "time": time,
            "request": {
                "method": method,
                "url": url,
                "httpVersion": "HTTP/1.1",
                "headers": [
                    {"name": "Authorization", "value": "Bearer bcx_canary_0123456789abcdef0123456789abcdef"},
                    {"name": "Cookie", "value": "session=s3cr3tsessionvalue"},
                    {"name": "Accept", "value": "application/json"},
                ],
                "queryString": [{"name": "token", "value": "abc123def456"}],
                "cookies": [{"name": "session", "value": "s3cr3tsessionvalue"}],
                "postData": {
                    "mimeType": "application/json",
                    "text": json.dumps({"quantity": 18, "card": "4111111111111111"}),
                },
                "headersSize": -1,
                "bodySize": 40,
            },
            "response": {
                "status": status,
                "statusText": "Internal Server Error" if status == 500 else "OK",
                "httpVersion": "HTTP/1.1",
                "headers": [
                    {"name": "Set-Cookie", "value": "session=new"},
                    {"name": "Content-Type", "value": "application/json"},
                ],
                "cookies": [],
                "content": {"size": len(body), "mimeType": "application/json", "text": body},
                "redirectURL": "",
                "headersSize": -1,
                "bodySize": len(body),
            },
            "cache": {},
            "timings": {"send": 1, "wait": 100, "receive": 2},
            "serverIPAddress": "203.0.113.10",
        }

    return {
        "log": {
            "version": "1.2",
            "creator": {"name": "synthetic", "version": "1"},
            "pages": [
                {"id": "page_1", "startedDateTime": "2026-01-02T10:00:00.000Z", "title": "Shop", "pageTimings": {}}
            ],
            "entries": [
                entry(
                    "GET",
                    "https://shop.test/api/orders/123?token=abc123def456",
                    200,
                    body='{"id": 123, "items": [1, 2]}',
                ),
                entry(
                    "POST",
                    "https://user:p4ssw0rd@shop.test/api/orders/123/ship?token=abc123def456#frag",
                    500,
                    body=json.dumps(
                        {
                            "error": {
                                "code": "INSUFFICIENT_STOCK",
                                "message": "shipped 18 of 15 for jane.roe@example.com",
                            }
                        }
                    ),
                ),
            ],
        }
    }


def otlp_dict() -> dict[str, Any]:
    return {
        "resourceSpans": [
            {
                "resource": {"attributes": [{"key": "service.name", "value": {"stringValue": "orders"}}]},
                "scopeSpans": [
                    {
                        "scope": {"name": "synthetic-instrumentation"},
                        "spans": [
                            {
                                "traceId": "5B8EFFF798038103D269B633813FC60C",
                                "spanId": "EEE19B7EC3C1B174",
                                "name": "POST /api/orders/{id}/ship",
                                "kind": 2,
                                "startTimeUnixNano": "1700000000000000000",
                                "endTimeUnixNano": "1700000000250000000",
                                "attributes": [
                                    {"key": "http.request.method", "value": {"stringValue": "POST"}},
                                    {"key": "http.route", "value": {"stringValue": "/api/orders/{id}/ship"}},
                                    {"key": "http.response.status_code", "value": {"intValue": "500"}},
                                    {
                                        "key": "url.full",
                                        "value": {"stringValue": "https://shop.test/api/orders/7/ship?token=abc"},
                                    },
                                    {"key": "user.password", "value": {"stringValue": "hunter2hunter2"}},
                                ],
                                "events": [
                                    {
                                        "name": "exception",
                                        "timeUnixNano": "1700000000200000000",
                                        "attributes": [
                                            {
                                                "key": "exception.type",
                                                "value": {"stringValue": "InsufficientStockError"},
                                            },
                                            {"key": "exception.message", "value": {"stringValue": "shipped 18 of 15"}},
                                        ],
                                    }
                                ],
                                "status": {"code": 2, "message": "boom"},
                            },
                            {
                                "traceId": "5B8EFFF798038103D269B633813FC60C",
                                "spanId": "AAA19B7EC3C1B174",
                                "parentSpanId": "EEE19B7EC3C1B174",
                                "name": "SELECT orders",
                                "kind": "SPAN_KIND_CLIENT",
                                "startTimeUnixNano": "1700000000010000000",
                                "endTimeUnixNano": "1700000000020000000",
                                "attributes": [
                                    {"key": "db.system", "value": {"stringValue": "postgresql"}},
                                    {
                                        "key": "db.statement",
                                        "value": {
                                            "stringValue": "SELECT * FROM orders WHERE email='buyer@example.org'"
                                        },
                                    },
                                ],
                                "status": {"code": "STATUS_CODE_OK"},
                            },
                        ],
                    }
                ],
            }
        ]
    }


def jaeger_dict() -> dict[str, Any]:
    return {
        "data": [
            {
                "traceID": "abc123",
                "spans": [
                    {
                        "traceID": "abc123",
                        "spanID": "s1",
                        "operationName": "HTTP POST /ship",
                        "references": [],
                        "startTime": 1_700_000_000_000_000,
                        "duration": 250_000,
                        "tags": [
                            {"key": "error", "type": "bool", "value": True},
                            {"key": "http.status_code", "type": "int64", "value": 500},
                            {"key": "http.method", "type": "string", "value": "POST"},
                        ],
                        "logs": [
                            {
                                "timestamp": 1_700_000_000_100_000,
                                "fields": [
                                    {"key": "event", "type": "string", "value": "error"},
                                    {"key": "error.kind", "type": "string", "value": "TimeoutError"},
                                    {"key": "message", "type": "string", "value": "db timeout"},
                                ],
                            }
                        ],
                        "processID": "p1",
                    },
                    {
                        "traceID": "abc123",
                        "spanID": "s2",
                        "operationName": "db.query",
                        "references": [{"refType": "CHILD_OF", "traceID": "abc123", "spanID": "s1"}],
                        "startTime": 1_700_000_000_050_000,
                        "duration": 10_000,
                        "tags": [],
                        "processID": "p1",
                    },
                ],
                "processes": {"p1": {"serviceName": "orders", "tags": []}},
            }
        ]
    }


def sentry_dict() -> dict[str, Any]:
    return {
        "event_id": "fc6d8c0c43fc4630ad850ee518f1b9d0",
        "timestamp": 1_700_000_000.5,
        "platform": "javascript",
        "level": "error",
        "release": "shop@1.2.3",
        "environment": "staging",
        "exception": {
            "values": [
                {
                    "type": "TypeError",
                    "value": "Cannot read properties of undefined (reading 'id') for jane.roe@example.com",
                    "mechanism": {"type": "onerror", "handled": False},
                    "stacktrace": {
                        "frames": [
                            {"filename": "node_modules/react.js", "function": "render", "lineno": 10, "in_app": False},
                            {
                                "filename": "https://shop.test/static/checkout.js?v=abc",
                                "function": "handleSubmit",
                                "lineno": 42,
                                "colno": 7,
                                "in_app": True,
                                "vars": {"password": "hunter2"},
                                "context_line": "const id = order.id",
                            },
                        ]
                    },
                }
            ]
        },
        "breadcrumbs": {
            "values": [
                {
                    "timestamp": 1_700_000_000.1,
                    "category": "fetch",
                    "type": "http",
                    "data": {"method": "POST", "url": "/api/ship?token=x", "status_code": 500},
                },
                {"timestamp": 1_700_000_000.2, "category": "ui.click", "message": "button#ship"},
            ]
        },
        "request": {
            "url": "https://shop.test/checkout?session=abc",
            "method": "GET",
            "headers": {"Cookie": "a=b"},
            "cookies": "a=b",
        },
        "user": {"id": "42", "email": "jane.roe@example.com", "ip_address": "198.51.100.7"},
        "tags": [["browser", "Chrome 120"], ["api_key", "sk_live_51HxQqQ2eZvKYlo2C0123456789abcdef"]],
        "contexts": {
            "browser": {"name": "Chrome", "version": "120"},
            "trace": {"trace_id": "5b8efff798038103d269b633813fc60c", "span_id": "eee19b7ec3c1b174"},
        },
        "extra": {"secret": "value"},
        "sdk": {"name": "sentry.javascript.browser", "version": "7.0.0"},
    }


def playwright_trace_bytes(*, include_trace: bool = True) -> bytes:
    trace_events = [
        {"type": "context-options", "version": 7, "browserName": "chromium", "platform": "linux", "monotonicTime": 1000.0,
         "title": "checkout ships too much", "options": {"viewport": {"width": 1280, "height": 720}, "baseURL": "https://shop.test/?token=zzz"}},
        {"type": "before", "callId": "call@1", "startTime": 1100.0, "apiName": "page.goto", "class": "Frame", "method": "goto",
         "params": {"url": "https://shop.test/login?next=/cart"}, "pageId": "page@1"},
        {"type": "after", "callId": "call@1", "endTime": 1500.0},
        {"type": "before", "callId": "call@2", "startTime": 1600.0, "apiName": "locator.fill", "class": "Frame", "method": "fill",
         "params": {"selector": "#password", "value": "hunter2hunter2"}, "pageId": "page@1"},
        {"type": "after", "callId": "call@2", "endTime": 1650.0},
        {"type": "before", "callId": "call@3", "startTime": 1700.0, "apiName": "locator.click", "class": "Frame", "method": "click",
         "params": {"selector": "button#ship"}, "pageId": "page@1"},
        {"type": "after", "callId": "call@3", "endTime": 6700.0, "error": {"error": {"message": "Timeout 5000ms exceeded", "name": "TimeoutError"}}},
        {"type": "console", "messageType": "error", "text": "Failed to load resource: 500 for jane.roe@example.com", "time": 1800.0,
         "pageId": "page@1", "location": {"url": "https://shop.test/app.js", "lineNumber": 3}},
        {"type": "event", "class": "BrowserContext", "method": "pageError", "time": 1900.0,
         "params": {"error": {"error": {"message": "Uncaught TypeError: x is undefined", "name": "TypeError"}}}},
        {"type": "screencast-frame", "pageId": "page@1", "sha1": "abc.jpeg", "width": 1280, "height": 720, "timestamp": 2000.0},
    ]  # fmt: skip
    network = [
        {"type": "resource-snapshot", "snapshot": {**har_dict()["log"]["entries"][1], "_monotonicTime": 1750.0}},
    ]
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as zf:
        if include_trace:
            zf.writestr("trace.trace", "\n".join(json.dumps(e) for e in trace_events))
            zf.writestr("trace.network", "\n".join(json.dumps(e) for e in network))
            zf.writestr("trace.stacks", "{}")
        zf.writestr("resources/abc.jpeg", png_bytes(fmt="JPEG"))
    return buf.getvalue()


def write(tmp_path: Path, name: str, data: bytes | str) -> Path:
    path = tmp_path / name
    path.parent.mkdir(parents=True, exist_ok=True)
    if isinstance(data, str):
        path.write_text(data, encoding="utf-8", newline="\n")
    else:
        path.write_bytes(data)
    return path


@pytest.fixture(scope="session")
def synth() -> SimpleNamespace:
    """Builders for synthetic inputs (tests import mode is importlib, so they come via a fixture)."""
    return SimpleNamespace(
        png=png_bytes,
        mp4=mp4_bytes,
        webm=webm_bytes,
        avi=avi_bytes,
        pdf=pdf_bytes,
        har=har_dict,
        otlp=otlp_dict,
        jaeger=jaeger_dict,
        sentry=sentry_dict,
        playwright=playwright_trace_bytes,
        write=write,
    )
