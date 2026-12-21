# SPDX-License-Identifier: Apache-2.0
"""Structured and plain-text log parsing (JSON lines, logfmt, Common/Combined access log, text).

Every record keeps its source line numbers (``line``/``line_end``) for exact locators (FR-08).
Multi-line stack traces are attached to the preceding record. Messages and fields are redacted.
"""

from __future__ import annotations

import json
import re
import shlex
from typing import Any

from bugclone_media.parsers.common import (
    ParsedRecords,
    as_int,
    decode_text,
    first,
    maybe_gunzip,
    sanitize_attributes,
    sanitize_text,
    sanitize_url,
    url_pattern,
)

MAX_RECORDS = 200_000
MAX_LINES = 2_000_000
MAX_STACK_CHARS = 4000

_LEVELS = {
    "trace": "TRACE", "finest": "TRACE", "verbose": "TRACE",
    "debug": "DEBUG", "fine": "DEBUG", "dbg": "DEBUG",
    "info": "INFO", "information": "INFO", "notice": "INFO", "inf": "INFO",
    "warn": "WARN", "warning": "WARN", "wrn": "WARN",
    "error": "ERROR", "err": "ERROR", "severe": "ERROR", "critical": "FATAL", "crit": "FATAL",
    "fatal": "FATAL", "panic": "FATAL", "alert": "FATAL", "emerg": "FATAL", "emergency": "FATAL",
}  # fmt: skip
_TIME_KEYS = ("timestamp", "time", "ts", "@timestamp", "datetime", "date", "t")
_LEVEL_KEYS = ("level", "severity", "lvl", "loglevel", "log.level", "severityText", "levelname", "@l")
_MESSAGE_KEYS = ("message", "msg", "@m", "@mt", "text", "event", "body")
_LOGGER_KEYS = ("logger", "logger_name", "name", "loggerName", "log.logger", "category", "module")
_TRACE_KEYS = ("trace_id", "traceId", "traceID", "trace.id", "dd.trace_id", "otelTraceID")
_SPAN_KEYS = ("span_id", "spanId", "spanID", "span.id", "dd.span_id", "otelSpanID")
_ERROR_KEYS = ("error", "err", "exception", "exc_info", "stack", "stacktrace", "stack_trace", "error.stack")
_STANDARD_KEYS = frozenset(
    _TIME_KEYS + _LEVEL_KEYS + _MESSAGE_KEYS + _LOGGER_KEYS + _TRACE_KEYS + _SPAN_KEYS + _ERROR_KEYS
)

_ISO_TS = r"\d{4}-\d{2}-\d{2}[T ]\d{2}:\d{2}:\d{2}(?:[.,]\d{1,9})?(?:Z|[+-]\d{2}:?\d{2})?"
_TEXT_LINE = re.compile(
    rf"^\s*(?:\[?(?P<ts>{_ISO_TS})\]?\s*)?"
    r"(?:[|:\-]\s*)?"
    r"\[?(?P<level>TRACE|DEBUG|INFO|NOTICE|WARN(?:ING)?|ERROR|ERR|SEVERE|CRITICAL|FATAL|PANIC)\]?"
    r"(?::(?P<pylogger>[\w.\-]+):|\s+(?:\[(?P<thread>[^\]]{1,64})\]\s+)?(?P<logger>[\w.$\-]+(?=\s*[:\-]\s))?\s*[:\-]?\s*)"
    r"(?P<msg>.*)$",
    re.IGNORECASE,
)
_CLF = re.compile(
    r"^(?P<client>\S+) \S+ \S+ \[(?P<ts>[^\]]+)\] "
    r'"(?P<method>[A-Z]{3,10}) (?P<target>\S+)(?: (?P<proto>HTTP/[\d.]+))?" '
    r"(?P<status>\d{3}) (?P<size>\d+|-)"
)
_LOGFMT_PAIR = re.compile(r'(?P<key>[A-Za-z_@.][\w.@\-]*)=(?P<value>"(?:[^"\\]|\\.)*"|\S*)')
_CONTINUATION = re.compile(
    r"^(?:\s+\S|\s*at [\w$.<>/]+[(\s]|Traceback \(most recent call last\)|Caused by:|\s*\.\.\. \d+ more"
    r"|During handling of the above exception|The above exception was the direct cause)"
)
_EXCEPTION_LINE = re.compile(
    r"^(?P<type>(?:[a-zA-Z_][\w$]*\.)*[A-Z]\w*(?:Error|Exception|Fault|Panic|Failure|Exit|Interrupt))(?::\s*(?P<msg>.*))?$"
)
_HTTP_IN_MSG = re.compile(
    r"\b(?P<method>GET|POST|PUT|PATCH|DELETE|HEAD|OPTIONS)\s+(?P<target>(?:https?://|/)\S*)"
    r"(?:.*?\b(?:status(?:_code)?[=:\s]+|->\s*|returned\s+|responded\s+)(?P<status>[1-5]\d\d)\b)?",
    re.IGNORECASE,
)


def normalize_level(value: Any) -> str | None:
    if value is None:
        return None
    if isinstance(value, int | float) and not isinstance(value, bool):
        # Numeric levels follow pino/bunyan (the common JSON-logging convention): 10..60.
        number = int(value)
        if number >= 60:
            return "FATAL"
        if number >= 50:
            return "ERROR"
        if number >= 40:
            return "WARN"
        if number >= 30:
            return "INFO"
        return "DEBUG" if number >= 20 else "TRACE"
    return _LEVELS.get(str(value).strip().lower())


def _record(line_no: int, fmt: str) -> dict[str, Any]:
    return {
        "line": line_no,
        "line_end": line_no,
        "format": fmt,
        "timestamp": None,
        "level": None,
        "logger": None,
        "message": "",
        "fields": {},
        "trace_id": None,
        "span_id": None,
        "http": None,
        "exception": None,
        "stack": None,
        "truncated": False,
    }


def _http_from_message(message: str) -> dict[str, Any] | None:
    match = _HTTP_IN_MSG.search(message)
    if not match:
        return None
    return {
        "method": match.group("method").upper(),
        "path": url_pattern(match.group("target")),
        "status_code": as_int(match.group("status")),
    }


def _exception_from(text: str) -> dict[str, Any] | None:
    for line in reversed([ln.strip() for ln in text.splitlines() if ln.strip()]):
        match = _EXCEPTION_LINE.match(line)
        if match:
            return {
                "type": match.group("type")[:256],
                "message": sanitize_text(match.group("msg") or "", max_len=1000) or None,
            }
    return None


def _from_json(obj: dict[str, Any], line_no: int) -> dict[str, Any]:
    rec = _record(line_no, "json")
    ts = first(obj, *_TIME_KEYS)
    rec["timestamp"] = str(ts)[:64] if ts is not None else None
    level_value = first(obj, *_LEVEL_KEYS)
    rec["level"] = normalize_level(level_value) or (str(level_value).upper()[:16] if level_value is not None else None)
    message = first(obj, *_MESSAGE_KEYS)
    rec["message"] = sanitize_text(
        message if isinstance(message, str) else json.dumps(message) if message is not None else ""
    )
    logger = first(obj, *_LOGGER_KEYS)
    rec["logger"] = str(logger)[:128] if isinstance(logger, str) else None
    trace = first(obj, *_TRACE_KEYS)
    span = first(obj, *_SPAN_KEYS)
    rec["trace_id"] = str(trace)[:64] if trace is not None else None
    rec["span_id"] = str(span)[:32] if span is not None else None
    error = first(obj, *_ERROR_KEYS)
    if isinstance(error, dict):
        etype = first(error, "type", "kind", "name", "class")
        emsg = first(error, "message", "msg")
        rec["exception"] = {
            "type": str(etype)[:256] if etype else None,
            "message": sanitize_text(emsg or "", max_len=1000) or None,
        }
        stack = first(error, "stack", "stacktrace", "stack_trace")
        if isinstance(stack, str):
            rec["stack"] = sanitize_text(stack, max_len=MAX_STACK_CHARS)
    elif isinstance(error, str) and error:
        rec["stack"] = sanitize_text(error, max_len=MAX_STACK_CHARS)
        rec["exception"] = _exception_from(error) or {
            "type": None,
            "message": sanitize_text(error.splitlines()[0], max_len=1000),
        }
    status = as_int(first(obj, "status", "status_code", "statusCode", "http.status_code", "http.response.status_code"))
    method = first(obj, "method", "http.method", "http.request.method", "req.method")
    target = first(obj, "path", "url", "uri", "route", "http.route", "url.path", "req.url", "http.target")
    if status is not None or method is not None or target is not None:
        rec["http"] = {
            "method": str(method).upper()[:16] if method else None,
            "path": url_pattern(target) if isinstance(target, str) else None,
            "status_code": status,
        }
    elif rec["message"]:
        rec["http"] = _http_from_message(rec["message"])
    rec["fields"] = sanitize_attributes({k: v for k, v in obj.items() if k not in _STANDARD_KEYS})
    return rec


def _from_logfmt(line: str, line_no: int) -> dict[str, Any] | None:
    pairs = {m.group("key"): m.group("value") for m in _LOGFMT_PAIR.finditer(line)}
    if len(pairs) < 2 or not any(k in pairs for k in _LEVEL_KEYS + _MESSAGE_KEYS + _TIME_KEYS):
        return None
    parsed: dict[str, Any] = {}
    for key, value in pairs.items():
        if value.startswith('"'):
            try:
                value = shlex.split(value)[0] if value != '""' else ""
            except ValueError:
                value = value.strip('"')
        parsed[key] = value
    rec = _from_json(parsed, line_no)
    rec["format"] = "logfmt"
    return rec


def _from_clf(match: re.Match[str], line_no: int) -> dict[str, Any]:
    rec = _record(line_no, "access")
    status = int(match.group("status"))
    rec["timestamp"] = match.group("ts")[:64]
    rec["level"] = "ERROR" if status >= 500 else "WARN" if status >= 400 else "INFO"
    target = match.group("target")
    rec["http"] = {"method": match.group("method"), "path": url_pattern(target), "status_code": status}
    rec["message"] = f"{match.group('method')} {sanitize_url(target)} {status}"
    return rec


def _from_text(line: str, line_no: int) -> dict[str, Any]:
    rec = _record(line_no, "text")
    match = _TEXT_LINE.match(line)
    if match:
        rec["timestamp"] = match.group("ts")
        rec["level"] = normalize_level(match.group("level"))
        rec["logger"] = match.group("pylogger") or match.group("logger")
        message = match.group("msg")
    else:
        ts_match = re.match(rf"^\s*\[?({_ISO_TS})\]?\s*", line)
        if ts_match:
            rec["timestamp"] = ts_match.group(1)
            message = line[ts_match.end() :]
        else:
            message = line
    rec["message"] = sanitize_text(message.strip())
    rec["http"] = _http_from_message(rec["message"])
    exc = _exception_from(message)
    if exc:
        rec["exception"] = exc
    return rec


def parse_log(data: bytes | str) -> ParsedRecords:
    """Parse a log file into records (guide §6). gzip input is decompressed with a bound."""
    if isinstance(data, bytes):
        data = maybe_gunzip(data)
    text = decode_text(data)
    records: list[dict[str, Any]] = []
    total = 0
    stack_lines: list[str] = []
    truncated_lines = False

    def flush_stack() -> None:
        if records and stack_lines:
            current = records[-1]
            joined = "\n".join(stack_lines)
            existing = current.get("stack") or ""
            current["stack"] = sanitize_text((existing + "\n" if existing else "") + joined, max_len=MAX_STACK_CHARS)
            exc = _exception_from(joined)
            if exc and not current.get("exception"):
                current["exception"] = exc
            if current["level"] is None:
                current["level"] = "ERROR"
        stack_lines.clear()

    for line_no, raw in enumerate(text.splitlines(), start=1):
        if line_no > MAX_LINES:
            truncated_lines = True
            break
        line = raw.rstrip("\r")
        if not line.strip():
            continue
        continuation = bool(_CONTINUATION.match(line)) and not line.lstrip().startswith("{")
        if not continuation and stack_lines and _EXCEPTION_LINE.match(line.strip()):
            continuation = True  # the final "ValueError: ..." line of a Python traceback
        if records and continuation:
            stack_lines.append(line)
            records[-1]["line_end"] = line_no
            continue
        flush_stack()
        total += 1
        if len(records) >= MAX_RECORDS:
            continue
        stripped = line.strip()
        record: dict[str, Any] | None = None
        if stripped.startswith("{"):
            try:
                obj = json.loads(stripped)
            except (ValueError, RecursionError):
                obj = None
            if isinstance(obj, dict):
                record = _from_json(obj, line_no)
        if record is None:
            clf = _CLF.match(stripped)
            if clf:
                record = _from_clf(clf, line_no)
        if record is None and "=" in stripped:
            record = _from_logfmt(stripped, line_no)
        if record is None:
            record = _from_text(line, line_no)
        if len(line) > 8192:
            record["truncated"] = True
        records.append(record)
    flush_stack()
    result = ParsedRecords(records, truncated=truncated_lines or total > len(records), total=total)
    if truncated_lines:
        result.notes.append(f"only the first {MAX_LINES} lines were parsed")
    return result
