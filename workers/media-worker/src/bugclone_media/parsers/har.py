# SPDX-License-Identifier: Apache-2.0
"""HAR 1.2 parsing with privacy sanitizing (Master §12.2).

The sanitized HAR keeps metadata and structure only: query values, cookies, credential headers,
request bodies and response payloads are removed; JSON bodies are reduced to their structural
shape. For failed responses (status >= 400) well-known error fields (``code``, ``error``,
``message``...) are kept after redaction, because they identify the symptom.
"""

from __future__ import annotations

from typing import Any

from bugclone_media.errors import MediaRejectedError
from bugclone_media.parsers.common import (
    as_int,
    json_shape,
    load_json,
    sanitize_text,
    sanitize_url,
    url_path,
    url_pattern,
)
from bugclone_privacy import redact_header_value, redact_text, scan_json

MAX_ENTRIES = 50_000
MAX_BODY_FOR_SHAPE = 2 * 1024 * 1024
ERROR_FIELDS = (
    "code", "error", "error_code", "errorCode", "message", "title", "detail", "type", "status", "reason",
    "errors", "error_description",
)  # fmt: skip
_DROPPED_HEADERS = frozenset({"cookie", "set-cookie", "set-cookie2"})


def _headers(items: Any) -> list[dict[str, str]]:
    out: list[dict[str, str]] = []
    if not isinstance(items, list):
        return out
    for item in items[:200]:
        if not isinstance(item, dict):
            continue
        name = str(item.get("name", ""))[:256]
        if not name or name.lower() in _DROPPED_HEADERS:
            continue
        value = str(item.get("value", ""))[:4096]
        out.append({"name": name, "value": redact_header_value(name, value)})
    return out


def _names_only(items: Any) -> list[dict[str, str]]:
    if not isinstance(items, list):
        return []
    return [
        {"name": redact_text(str(i.get("name", "")))[:256], "value": "[REDACTED:query]"}
        for i in items[:200]
        if isinstance(i, dict)
    ]


def _body_shape(text: Any, mime: str) -> Any:
    if not isinstance(text, str) or not text or "json" not in mime or len(text) > MAX_BODY_FOR_SHAPE:
        return None
    try:
        return json_shape(load_json(text))
    except MediaRejectedError:
        return None


def _error_fields(text: Any, mime: str) -> dict[str, Any]:
    if not isinstance(text, str) or not text or len(text) > MAX_BODY_FOR_SHAPE:
        return {}
    if "json" in mime or text.lstrip().startswith("{"):
        try:
            body = load_json(text)
        except MediaRejectedError:
            return {}
        if not isinstance(body, dict):
            return {}
        picked: dict[str, Any] = {}
        sources = [body]
        if isinstance(body.get("error"), dict):
            sources.append(body["error"])
        for source in sources:
            for key in ERROR_FIELDS:
                value = source.get(key)
                if isinstance(value, str | int | float | bool) and key not in picked:
                    picked[key] = value if not isinstance(value, str) else value[:300]
                elif isinstance(value, list) and key == "errors" and key not in picked:
                    picked[key] = [v for v in value[:5] if isinstance(v, str | int | float | dict)]
        redacted = scan_json(picked).redacted
        return redacted if isinstance(redacted, dict) else {}
    return {}


def _sanitize_entry(entry: dict[str, Any], index: int) -> tuple[dict[str, Any], dict[str, Any]]:
    request = entry.get("request") if isinstance(entry.get("request"), dict) else {}
    response = entry.get("response") if isinstance(entry.get("response"), dict) else {}
    content = response.get("content") if isinstance(response.get("content"), dict) else {}
    post = request.get("postData") if isinstance(request.get("postData"), dict) else {}
    method = str(request.get("method", "")).upper()[:16]
    raw_url = request.get("url", "")
    status = as_int(response.get("status"))
    response_mime = str(content.get("mimeType", ""))[:128].lower()
    request_mime = str(post.get("mimeType", ""))[:128].lower()
    failed = status is None or status == 0 or status >= 400 or bool(entry.get("_error") or response.get("_error"))
    errors = _error_fields(content.get("text"), response_mime) if status is not None and status >= 400 else {}
    timings = entry.get("timings") if isinstance(entry.get("timings"), dict) else {}
    duration = entry.get("time")
    duration_ms = float(duration) if isinstance(duration, int | float) and duration >= 0 else None

    sanitized: dict[str, Any] = {
        "startedDateTime": str(entry.get("startedDateTime", ""))[:64],
        "time": duration_ms if duration_ms is not None else -1,
        "request": {
            "method": method,
            "url": sanitize_url(raw_url),
            "httpVersion": str(request.get("httpVersion", ""))[:32],
            "headers": _headers(request.get("headers")),
            "queryString": _names_only(request.get("queryString")),
            "cookies": [],
            "headersSize": as_int(request.get("headersSize")) or -1,
            "bodySize": as_int(request.get("bodySize")) or -1,
        },
        "response": {
            "status": status if status is not None else 0,
            "statusText": sanitize_text(response.get("statusText", ""), max_len=128),
            "httpVersion": str(response.get("httpVersion", ""))[:32],
            "headers": _headers(response.get("headers")),
            "cookies": [],
            "content": {
                "size": as_int(content.get("size")) or 0,
                "mimeType": response_mime,
            },
            "redirectURL": sanitize_url(response.get("redirectURL", "")),
            "headersSize": as_int(response.get("headersSize")) or -1,
            "bodySize": as_int(response.get("bodySize")) or -1,
        },
        "cache": {},
        "timings": {k: v for k, v in timings.items() if isinstance(v, int | float) and k in _TIMING_KEYS},
    }
    if entry.get("pageref"):
        sanitized["pageref"] = str(entry["pageref"])[:128]
    if entry.get("_resourceType"):
        sanitized["_resourceType"] = str(entry["_resourceType"])[:32]
    if post:
        sanitized["request"]["postData"] = {
            "mimeType": request_mime,
            "params": _names_only(post.get("params")),
            "text": "",
            "_shape": _body_shape(post.get("text"), request_mime),
        }
    shape = _body_shape(content.get("text"), response_mime)
    if shape is not None:
        sanitized["response"]["content"]["_shape"] = shape
    if errors:
        sanitized["response"]["content"]["_errorFields"] = errors
    if isinstance(entry.get("_webSocketMessages"), list):
        sanitized["_webSocketMessageCount"] = len(entry["_webSocketMessages"])
    cookie_count = len(request.get("cookies") or []) + len(response.get("cookies") or [])
    if cookie_count:
        sanitized["_cookiesRemoved"] = cookie_count

    summary = {
        "index": index,
        "started": sanitized["startedDateTime"],
        "method": method,
        "url": sanitized["request"]["url"],
        "url_pattern": url_pattern(raw_url),
        "path": url_path(raw_url),
        "status": status if status is not None else 0,
        "status_text": sanitized["response"]["statusText"],
        "duration_ms": duration_ms,
        "resource_type": sanitized.get("_resourceType"),
        "request_mime": request_mime or None,
        "response_mime": response_mime or None,
        "response_size": sanitized["response"]["content"]["size"],
        "failed": failed,
        "error_fields": errors,
        "page_ref": sanitized.get("pageref"),
    }
    return sanitized, summary


_TIMING_KEYS = frozenset({"blocked", "dns", "connect", "send", "wait", "receive", "ssl"})


def sanitize_har_entry(entry: dict[str, Any], index: int = 0) -> tuple[dict[str, Any], dict[str, Any]]:
    """Sanitize one HAR entry (also used for Playwright ``resource-snapshot`` events)."""
    if not isinstance(entry, dict):
        raise MediaRejectedError("invalid_har", "HAR entry must be an object")
    return _sanitize_entry(entry, index)


def parse_har(data: bytes | str | dict[str, Any]) -> tuple[dict[str, Any], list[dict[str, Any]]]:
    """Return ``(sanitized_har, request_summaries)`` (guide §6).

    The sanitized HAR is still HAR 1.2 shaped; BugClone additions use ``_`` prefixed fields and
    ``log._bugclone`` records truncation (more than 50 000 entries) and what was removed.
    """
    har = load_json(data, code="invalid_har")
    if not isinstance(har, dict) or not isinstance(har.get("log"), dict):
        raise MediaRejectedError("invalid_har", "HAR must be a JSON object with a 'log' object")
    log = har["log"]
    entries = log.get("entries")
    if not isinstance(entries, list):
        raise MediaRejectedError("invalid_har", "HAR log must contain an 'entries' array")
    creator = log.get("creator") if isinstance(log.get("creator"), dict) else {}
    browser = log.get("browser") if isinstance(log.get("browser"), dict) else {}
    pages = []
    for page in (log.get("pages") or [])[:1000]:
        if isinstance(page, dict):
            pages.append(
                {
                    "id": str(page.get("id", ""))[:128],
                    "startedDateTime": str(page.get("startedDateTime", ""))[:64],
                    "title": sanitize_text(page.get("title", ""), max_len=256),
                    "pageTimings": {
                        k: v for k, v in (page.get("pageTimings") or {}).items() if isinstance(v, int | float)
                    },
                }
            )
    sanitized_entries: list[dict[str, Any]] = []
    summaries: list[dict[str, Any]] = []
    for index, entry in enumerate(entries[:MAX_ENTRIES]):
        if not isinstance(entry, dict):
            raise MediaRejectedError("invalid_har", f"HAR entry {index} is not an object")
        sanitized, summary = _sanitize_entry(entry, index)
        sanitized_entries.append(sanitized)
        summaries.append(summary)
    result = {
        "log": {
            "version": str(log.get("version", "1.2"))[:16],
            "creator": {
                "name": sanitize_text(creator.get("name", ""), max_len=128),
                "version": str(creator.get("version", ""))[:64],
            },
            "pages": pages,
            "entries": sanitized_entries,
            "_bugclone": {
                "sanitized": True,
                "entries_total": len(entries),
                "truncated": len(entries) > MAX_ENTRIES,
                "removed": ["query values", "cookies", "credential headers", "request bodies", "response payloads"],
            },
        }
    }
    if browser:
        result["log"]["browser"] = {
            "name": str(browser.get("name", ""))[:64],
            "version": str(browser.get("version", ""))[:64],
        }
    return result, summaries
