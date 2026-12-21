# SPDX-License-Identifier: Apache-2.0
"""Deterministic observation extraction per artifact role (guide §6, FR-08, Master §8.2).

Rules:
* Facts parsed from machine evidence (HAR, logs, traces, Sentry, Playwright, bundles) are
  ``OBSERVED`` / ``CONFIRMED`` and always carry a source artifact and an exact locator.
* OCR text is ``OBSERVED`` with ``LIKELY``/``UNCERTAIN`` confidence, never ``CONFIRMED``.
* Statements in report text (or PDF pages) are ``REPORTED``.
* Capabilities that are missing on the host produce a ``MISSING`` fact with remediation instead
  of silently returning nothing.
Observation ids are UUIDv5 values derived from case, artifact and locator, so re-running the
extraction is idempotent.
"""

from __future__ import annotations

import tempfile
import uuid
from collections import Counter
from collections.abc import Iterable
from pathlib import Path
from typing import Any

from bugclone_domain.enums import ArtifactRole, ConfidenceClass, FactKind
from bugclone_domain.models.common import Locator
from bugclone_domain.models.evidence import EvidenceBundle, Observation
from bugclone_domain.models.policy import UploadLimits
from bugclone_media.images import inspect_image
from bugclone_media.ocr import ocr_image
from bugclone_media.parsers.common import ParsedRecords, load_json, sanitize_text, sanitize_url
from bugclone_media.parsers.har import parse_har
from bugclone_media.parsers.logs import parse_log
from bugclone_media.parsers.playwright import parse_playwright_trace
from bugclone_media.parsers.sentry import parse_sentry_event
from bugclone_media.parsers.traces import parse_jaeger, parse_otlp_json
from bugclone_media.pdf import extract_pdf_text, inspect_pdf
from bugclone_media.statements import Statement, extract_statements
from bugclone_media.video import extract_keyframes, probe_video

OBSERVATION_NAMESPACE = uuid.UUID("6f1d6c1e-6a7e-5b55-9a43-6275676c6f6e")
MAX_OBSERVATIONS = 500
MAX_REPORT_BYTES = 1024 * 1024
OCR_LIKELY = 0.85
SLOW_REQUEST_MS = 10_000


class _Collector:
    def __init__(self, case_id: str, artifact_id: str, *, limit: int = MAX_OBSERVATIONS) -> None:
        self.case_id = case_id
        self.artifact_id = artifact_id
        self.limit = limit
        self.items: list[Observation] = []
        self.dropped = 0
        self._ids: set[str] = set()

    def locator(self, kind: str, **fields: Any) -> Locator:
        return Locator(artifact_id=self.artifact_id, kind=kind, **fields)  # type: ignore[arg-type]

    def add(
        self,
        key: str,
        fact_kind: FactKind,
        text: str,
        *,
        locator: Locator | None,
        confidence: ConfidenceClass,
        extractor: str,
        data: dict[str, Any] | None = None,
        source: bool = True,
    ) -> None:
        if len(self.items) >= self.limit:
            self.dropped += 1
            return
        obs_id = str(uuid.uuid5(OBSERVATION_NAMESPACE, f"{self.case_id}|{self.artifact_id}|{extractor}|{key}"))
        if obs_id in self._ids:
            return
        self._ids.add(obs_id)
        self.items.append(
            Observation(
                id=obs_id,
                case_id=self.case_id,
                source_artifact_id=self.artifact_id if source else None,
                locator=locator,
                fact_kind=fact_kind,
                text_sanitized=sanitize_text(text, max_len=3900),
                confidence_class=confidence,
                extractor=extractor,
                data=data or {},
            )
        )

    def finish(self) -> list[Observation]:
        if self.dropped:
            self.limit += 1
            self.add(
                "truncation",
                FactKind.MISSING,
                f"{self.dropped} further observations were not recorded (limit {self.limit - 1} per artifact)",
                locator=self.locator("whole"),
                confidence=ConfidenceClass.CONFIRMED,
                extractor="bugclone_media.limits",
                data={"type": "truncation", "dropped": self.dropped},
            )
        return self.items


def _statement_observations(
    col: _Collector,
    statements: Iterable[Statement],
    *,
    extractor: str,
    page: int | None = None,
    fact_kind: FactKind = FactKind.REPORTED,
) -> None:
    for st in statements:
        locator = col.locator("page", page=page) if page is not None else col.locator("line", line=st.line)
        col.add(
            f"{page or 0}|{st.key()}",
            fact_kind,
            st.text,
            locator=locator,
            confidence=st.confidence,
            extractor=extractor,
            data={"type": st.type, **({"line": st.line} if page is not None else {}), **st.data},
        )


def _report_text(col: _Collector, path: Path, report_text: str | None) -> None:
    if report_text is None:
        raw = Path(path).read_bytes()[:MAX_REPORT_BYTES]
        report_text = raw.decode("utf-8-sig", "replace")
    statements, truncated = extract_statements(report_text)
    _statement_observations(col, statements, extractor="bugclone_media.report_text")
    if truncated:
        col.dropped += 1


def _ocr_lines(
    col: _Collector,
    image: Path,
    *,
    frame: dict[str, Any] | None,
    extractor: str,
    limits: UploadLimits,
    reference: bool = False,
) -> bool:
    result = ocr_image(image, limits=limits)
    if result.status != "OK":
        col.add(
            f"ocr-{result.status}",
            FactKind.MISSING,
            f"OCR not performed: {result.reason}",
            locator=col.locator("whole"),
            confidence=ConfidenceClass.CONFIRMED,
            extractor=extractor,
            data={
                "type": "capability",
                "capability": "tesseract",
                "status": result.status,
                "remediation": result.remediation,
            },
        )
        return False
    for index, line in enumerate(result.lines):
        if not line.text_sanitized.strip():
            continue
        if frame is not None:
            locator = col.locator("frame", frame_index=frame["index"], start_ms=frame.get("time_ms"), bbox=line.bbox)
        else:
            locator = col.locator("bbox", bbox=line.bbox)
        statements, _ = extract_statements(line.text_sanitized)
        tags = sorted({s.type for s in statements})
        col.add(
            f"ocr|{frame['index'] if frame else -1}|{index}",
            FactKind.OBSERVED,
            line.text_sanitized,
            locator=locator,
            confidence=ConfidenceClass.LIKELY if line.confidence >= OCR_LIKELY else ConfidenceClass.UNCERTAIN,
            extractor=f"tesseract {result.tool_version or ''}".strip(),
            data={
                "type": "ocr_text",
                "ocr_confidence": line.confidence,
                "statement_types": tags,
                "statements": [s.data for s in statements if s.data][:10],
                # A reference screenshot shows the expected state, not the observed one (FT-06).
                **({"reference": True} if reference else {}),
            },
        )
    return True


def _screenshot(col: _Collector, path: Path, media_type: str, limits: UploadLimits, *, reference: bool = False) -> None:
    meta = inspect_image(path, limits=limits)
    col.add(
        "image-meta",
        FactKind.OBSERVED,
        f"{meta['format']} screenshot {meta['width']}x{meta['height']}",
        locator=col.locator("whole"),
        confidence=ConfidenceClass.CONFIRMED,
        extractor="bugclone_media.image",
        data={"type": "image_metadata", **{k: meta[k] for k in ("width", "height", "format", "animated", "exif_gps")}},
    )
    _ocr_lines(col, path, frame=None, extractor="bugclone_media.ocr", limits=limits, reference=reference)


def _video(col: _Collector, path: Path, media_type: str, limits: UploadLimits) -> None:
    meta = probe_video(path, media_type)
    duration = meta.get("duration_s")
    end_ms = round(duration * 1000) if duration else None
    col.add(
        "video-meta",
        FactKind.OBSERVED,
        f"{meta.get('container')} video, duration {f'{duration:.1f}s' if duration else 'unknown'}, "
        f"{meta.get('width') or '?'}x{meta.get('height') or '?'}",
        locator=col.locator("timestamp", start_ms=0, end_ms=end_ms) if end_ms is not None else col.locator("whole"),
        confidence=ConfidenceClass.CONFIRMED,
        extractor=f"bugclone_media.video/{meta.get('source')}",
        data={
            "type": "video_metadata",
            **{k: meta.get(k) for k in ("container", "duration_s", "width", "height", "truncated")},
        },
    )
    with tempfile.TemporaryDirectory(prefix="bcx-frames-") as tmp:
        result = extract_keyframes(path, Path(tmp), limits=limits, duration_s=duration)
        if result.status != "OK":
            col.add(
                f"keyframes-{result.status}",
                FactKind.MISSING,
                f"keyframes not extracted: {result.reason}",
                locator=col.locator("whole"),
                confidence=ConfidenceClass.CONFIRMED,
                extractor="bugclone_media.video",
                data={
                    "type": "capability",
                    "capability": "ffmpeg",
                    "status": result.status,
                    "remediation": result.remediation,
                },
            )
            return
        ocr_available = True
        for frame in result.frames:
            col.add(
                f"frame|{frame.index}",
                FactKind.OBSERVED,
                f"keyframe {frame.index} at {frame.time_ms / 1000:.2f}s"
                if frame.time_ms is not None
                else f"keyframe {frame.index}",
                locator=col.locator("frame", frame_index=frame.index, start_ms=frame.time_ms),
                confidence=ConfidenceClass.CONFIRMED,
                extractor=f"ffmpeg {result.tool_version or ''}".strip(),
                data={
                    "type": "keyframe",
                    "time_ms": frame.time_ms,
                    "width": frame.width,
                    "height": frame.height,
                    "sampling_truncated": result.truncated,
                },
            )
            if ocr_available:
                ocr_available = _ocr_lines(
                    col,
                    Path(frame.path),
                    frame={"index": frame.index, "time_ms": frame.time_ms},
                    extractor="bugclone_media.ocr",
                    limits=limits,
                )


def _pdf(col: _Collector, path: Path, limits: UploadLimits) -> None:
    meta = inspect_pdf(path, max_pages=limits.max_pdf_pages)
    pages, truncated = extract_pdf_text(path)
    col.add(
        "pdf-meta",
        FactKind.OBSERVED,
        f"PDF document with {meta['pages']} pages",
        locator=col.locator("whole"),
        confidence=ConfidenceClass.CONFIRMED,
        extractor="pypdf",
        data={
            "type": "pdf_metadata",
            "pages": meta["pages"],
            "text_pages_scanned": len(pages),
            "text_truncated": truncated,
        },
    )
    text_pages = 0
    for number, text in pages:
        if not text.strip():
            continue
        text_pages += 1
        statements, _ = extract_statements(text)
        _statement_observations(col, statements, extractor="bugclone_media.pdf_text", page=number)
    if text_pages == 0:
        col.add(
            "pdf-no-text",
            FactKind.MISSING,
            "PDF pages contain no extractable text (scanned pages need OCR of rendered pages, which is not supported)",
            locator=col.locator("whole"),
            confidence=ConfidenceClass.CONFIRMED,
            extractor="pypdf",
            data={"type": "capability", "capability": "pdf_text", "status": "UNSUPPORTED"},
        )


def _har(col: _Collector, path: Path) -> None:
    sanitized, summaries = parse_har(path.read_bytes())
    failed = [s for s in summaries if s["failed"]]
    info = sanitized["log"]["_bugclone"]
    col.add(
        "har-summary",
        FactKind.OBSERVED,
        f"HAR with {info['entries_total']} requests, {len(failed)} failed",
        locator=col.locator("jsonpath", jsonpath="$.log.entries"),
        confidence=ConfidenceClass.CONFIRMED,
        extractor="bugclone_media.har",
        data={
            "type": "summary",
            "requests": info["entries_total"],
            "failed": len(failed),
            "truncated": info["truncated"],
        },
    )
    for s in summaries:
        slow = s["duration_ms"] is not None and s["duration_ms"] >= SLOW_REQUEST_MS
        if not (s["failed"] or slow):
            continue
        status = s["status"]
        label = f"{status} {s['status_text']}".strip() if status else "no response"
        code = (
            s["error_fields"].get("code") or s["error_fields"].get("error_code") or s["error_fields"].get("errorCode")
        )
        text = f"{s['method']} {s['url_pattern']} -> {label}"
        if code is not None and not isinstance(code, dict | list):
            text += f" (code {code})"
        if s["duration_ms"] is not None:
            text += f" in {s['duration_ms']:.0f} ms"
        col.add(
            f"har|{s['index']}",
            FactKind.OBSERVED,
            text,
            locator=col.locator("jsonpath", jsonpath=f"$.log.entries[{s['index']}]"),
            confidence=ConfidenceClass.CONFIRMED,
            extractor="bugclone_media.har",
            data={
                "type": "http_request",
                "method": s["method"],
                "url_pattern": s["url_pattern"],
                "status": status,
                "failed": s["failed"],
                "slow": slow,
                "duration_ms": s["duration_ms"],
                "error_fields": s["error_fields"],
            },
        )


def _logs(col: _Collector, path: Path) -> None:
    records = parse_log(path.read_bytes())
    levels = Counter(r["level"] or "UNKNOWN" for r in records)
    col.add(
        "log-summary",
        FactKind.OBSERVED,
        f"log with {records.total} records: " + ", ".join(f"{k} {v}" for k, v in sorted(levels.items())),
        locator=col.locator("whole"),
        confidence=ConfidenceClass.CONFIRMED,
        extractor="bugclone_media.log",
        data={"type": "summary", "records": records.total, "levels": dict(levels), "truncated": records.truncated},
    )
    for r in records:
        http = r.get("http") or {}
        status = http.get("status_code")
        notable = r["level"] in ("ERROR", "FATAL") or r.get("exception") or (status is not None and status >= 500)
        if not notable:
            continue
        exc = r.get("exception") or {}
        text = r["message"] or (f"{exc.get('type')}: {exc.get('message') or ''}" if exc else "")
        col.add(
            f"log|{r['line']}",
            FactKind.OBSERVED,
            text or f"{r['level']} record",
            locator=col.locator("line", line=r["line"]),
            confidence=ConfidenceClass.CONFIRMED,
            extractor="bugclone_media.log",
            data={
                "type": "log_record",
                "level": r["level"],
                "line_end": r["line_end"],
                "timestamp": r["timestamp"],
                "logger": r["logger"],
                "exception": r.get("exception"),
                "http": r.get("http"),
                "trace_id": r.get("trace_id"),
            },
        )


def _spans(col: _Collector, records: ParsedRecords, extractor: str) -> None:
    spans = [r for r in records if r.get("signal") == "span"]
    errors = [
        r for r in records if r.get("status") == "ERROR" or r.get("exception") or r.get("level") in ("ERROR", "FATAL")
    ]
    services = sorted({r["service"] for r in records if r.get("service")})
    col.add(
        "trace-summary",
        FactKind.OBSERVED,
        f"{len(spans)} spans from {len(services)} services; {len(errors)} with errors",
        locator=col.locator("whole"),
        confidence=ConfidenceClass.CONFIRMED,
        extractor=extractor,
        data={
            "type": "summary",
            "spans": len(spans),
            "records": records.total,
            "services": services,
            "truncated": records.truncated,
        },
    )
    for r in records:
        http = r.get("http") or {}
        status = http.get("status_code")
        failing = (
            r.get("status") == "ERROR"
            or r.get("exception")
            or (status is not None and status >= 500)
            or r.get("level") in ("ERROR", "FATAL")
        )
        if not failing:
            continue
        exc = r.get("exception") or {}
        parts = [r.get("service") or "?", r.get("name") or r.get("message") or ""]
        if http.get("method") or http.get("route"):
            parts.append(f"{http.get('method') or ''} {http.get('route') or ''}".strip())
        if status is not None:
            parts.append(f"status {status}")
        if exc.get("type"):
            parts.append(f"{exc['type']}: {exc.get('message') or ''}".strip())
        elif r.get("status_message"):
            parts.append(r["status_message"])
        start, end = r.get("start_ms"), r.get("end_ms")
        col.add(
            f"span|{r.get('trace_id')}|{r.get('span_id')}|{start}",
            FactKind.OBSERVED,
            " | ".join(p for p in parts if p),
            locator=col.locator(
                "event",
                event_id=r.get("span_id") or r.get("trace_id"),
                start_ms=max(0, round(start)) if isinstance(start, int | float) else None,
                end_ms=max(0, round(end)) if isinstance(end, int | float) else None,
            ),
            confidence=ConfidenceClass.CONFIRMED,
            extractor=extractor,
            data={
                "type": r.get("signal"),
                "trace_id": r.get("trace_id"),
                "span_id": r.get("span_id"),
                "service": r.get("service"),
                "http": r.get("http"),
                "exception": exc or None,
                "duration_ms": r.get("duration_ms"),
            },
        )


def _sentry(col: _Collector, path: Path) -> None:
    event = parse_sentry_event(path.read_bytes())
    for index, exc in enumerate(event["exceptions"]):
        frame = next(
            (f for f in reversed(exc["frames"]) if f.get("in_app")), exc["frames"][-1] if exc["frames"] else None
        )
        where = f" at {frame['filename']}:{frame['lineno']} ({frame['function']})" if frame else ""
        col.add(
            f"sentry-exc|{index}",
            FactKind.OBSERVED,
            f"{exc['type'] or 'Error'}: {exc['value'] or ''}{where}",
            locator=col.locator("jsonpath", jsonpath=f"$.exception.values[{index}]"),
            confidence=ConfidenceClass.CONFIRMED,
            extractor="bugclone_media.sentry",
            data={
                "type": "exception",
                "exception_type": exc["type"],
                "handled": exc["handled"],
                "top_frame": frame,
                "event_id": event["event_id"],
            },
        )
    if event["message"] and not event["exceptions"]:
        col.add(
            "sentry-message",
            FactKind.OBSERVED,
            event["message"],
            locator=col.locator("jsonpath", jsonpath="$.message"),
            confidence=ConfidenceClass.CONFIRMED,
            extractor="bugclone_media.sentry",
            data={"type": "message", "level": event["level"], "event_id": event["event_id"]},
        )
    for index, crumb in enumerate(event["breadcrumbs"]):
        http = crumb.get("http") or {}
        status = http.get("status_code")
        if (status is not None and status >= 400) or crumb.get("level") in ("error", "fatal"):
            col.add(
                f"sentry-crumb|{index}",
                FactKind.OBSERVED,
                f"{http.get('method') or ''} {http.get('url') or crumb.get('message') or ''} {status or ''}".strip(),
                locator=col.locator("jsonpath", jsonpath=f"$.breadcrumbs.values[{index}]"),
                confidence=ConfidenceClass.CONFIRMED,
                extractor="bugclone_media.sentry",
                data={
                    "type": "breadcrumb",
                    "category": crumb.get("category"),
                    "http": http or None,
                    "timestamp": crumb.get("timestamp"),
                },
            )


def _playwright(col: _Collector, path: Path, limits: UploadLimits) -> None:
    records = parse_playwright_trace(path, limits=limits)
    context = next((r for r in records if r["kind"] == "context"), None)
    actions = [r for r in records if r["kind"] == "action"]
    col.add(
        "pw-summary",
        FactKind.OBSERVED,
        f"Playwright trace ({(context or {}).get('browser') or 'unknown browser'}) with {len(actions)} actions",
        locator=col.locator("whole"),
        confidence=ConfidenceClass.CONFIRMED,
        extractor="bugclone_media.playwright",
        data={"type": "summary", "actions": len(actions), "records": records.total, "truncated": records.truncated},
    )
    for index, r in enumerate(records):
        start = r.get("time_ms")
        start_ms = max(0, round(start)) if isinstance(start, int | float) else None
        if r["kind"] == "action" and r.get("error"):
            selector = (r.get("params") or {}).get("selector")
            text = f"{r['api_name']}{f' {selector}' if selector else ''} failed: {r['error']}"
            event_id = r["call_id"]
            end = r.get("end_ms")
            locator = col.locator(
                "event",
                event_id=event_id,
                start_ms=start_ms,
                end_ms=max(0, round(end)) if isinstance(end, int | float) else None,
            )
            data = {"type": "action_error", "api_name": r["api_name"], "params": r.get("params")}
        elif r["kind"] == "console" and r.get("level") in ("error", "assert"):
            text, locator = (
                f"console {r['level']}: {r['text']}",
                col.locator("event", event_id=f"console-{index}", start_ms=start_ms),
            )
            data = {"type": "console_error", "location": r.get("location")}
        elif r["kind"] == "page_error":
            text, locator = (
                f"page error: {r['message']}",
                col.locator("event", event_id=f"pageerror-{index}", start_ms=start_ms),
            )
            data = {"type": "page_error"}
        elif r["kind"] == "network" and r.get("failed"):
            outcome = f"{r['status'] or 'no response'} {r.get('status_text') or ''}".strip()
            text = f"{r['method']} {r['url_pattern']} -> {outcome}"
            locator = col.locator("event", event_id=f"network-{index}", start_ms=start_ms)
            data = {
                "type": "http_request",
                "status": r["status"],
                "url_pattern": r["url_pattern"],
                "error_fields": r.get("error_fields"),
            }
        else:
            continue
        col.add(
            f"pw|{index}",
            FactKind.OBSERVED,
            text,
            locator=locator,
            confidence=ConfidenceClass.CONFIRMED,
            extractor="bugclone_media.playwright",
            data=data,
        )


def _bundle(col: _Collector, path: Path, media_type: str) -> None:
    if media_type != "application/json":
        col.add(
            "bundle-archive",
            FactKind.MISSING,
            "evidence bundle archive: observations are extracted from its manifest after extraction",
            locator=col.locator("whole"),
            confidence=ConfidenceClass.CONFIRMED,
            extractor="bugclone_media.bundle",
            data={"type": "unsupported_container"},
        )
        return
    bundle = EvidenceBundle.model_validate(load_json(path.read_bytes()))
    for index, event in enumerate(bundle.events):
        failed_network = event.type == "network" and event.status is not None and event.status >= 400
        if not (failed_network or event.type in ("console_error", "error")):
            continue
        text = (
            f"{event.method or ''} {sanitize_url(event.url_pattern or '')} -> {event.status}".strip()
            if failed_network
            else f"{event.type}: {event.error_class or 'error'}"
        )
        col.add(
            f"bundle|{event.event_id}",
            FactKind.OBSERVED,
            text,
            locator=col.locator("event", event_id=event.event_id, start_ms=event.relative_ms),
            confidence=ConfidenceClass.CONFIRMED,
            extractor="bugclone_media.bundle",
            data={"type": event.type, "status": event.status, "error_class": event.error_class, "index": index},
        )


def _corroborate(observations: list[Observation], report_text: str | None) -> None:
    """Mark machine observations that carry a status/error code the report also mentions."""
    if not report_text:
        return
    statements, _ = extract_statements(report_text)
    statuses = {s.data["status"] for s in statements if s.type == "http_status"}
    codes = {str(s.data["code"]) for s in statements if s.type == "error_code"}
    for obs in observations:
        if obs.fact_kind is not FactKind.OBSERVED:
            continue
        tags: list[str] = []
        status = obs.data.get("status") or (obs.data.get("http") or {}).get("status_code")
        if isinstance(status, int) and status in statuses:
            tags.append(f"http_status:{status}")
        blob = " ".join(
            str(v)
            for v in (
                obs.text_sanitized,
                obs.data.get("error_fields"),
                obs.data.get("exception"),
                obs.data.get("exception_type"),
            )
        )
        tags.extend(f"error_code:{code}" for code in sorted(codes) if code in blob)
        if tags:
            obs.data["corroborates_report"] = tags


def extract_observations(
    *,
    case_id: str,
    artifact_id: str,
    role: ArtifactRole,
    path: Path,
    media_type: str,
    report_text: str | None = None,
    limits: UploadLimits | None = None,
) -> list[Observation]:
    """Observations for one validated artifact (guide §6).

    For ``report_text`` artifacts ``report_text`` (when given) replaces reading ``path``. For other
    roles the report text is only used to mark observations that corroborate it
    (``data.corroborates_report``). Roles without symptom evidence (openapi, fixtures, ...) yield ``[]``.
    """
    role = ArtifactRole(role)
    limits = limits or UploadLimits()
    path = Path(path)
    col = _Collector(case_id, artifact_id)
    if role is ArtifactRole.REPORT_TEXT:
        _report_text(col, path, report_text)
        return col.finish()
    handlers = {
        ArtifactRole.SCREENSHOT: lambda: _screenshot(col, path, media_type, limits),
        ArtifactRole.REFERENCE_SCREENSHOT: lambda: _screenshot(col, path, media_type, limits, reference=True),
        ArtifactRole.VIDEO: lambda: _video(col, path, media_type, limits),
        ArtifactRole.PDF: lambda: _pdf(col, path, limits),
        ArtifactRole.HAR: lambda: _har(col, path),
        ArtifactRole.LOG: lambda: _logs(col, path),
        ArtifactRole.OTEL_TRACE: lambda: _spans(col, parse_otlp_json(path.read_bytes()), "bugclone_media.otlp"),
        ArtifactRole.JAEGER_TRACE: lambda: _spans(col, parse_jaeger(path.read_bytes()), "bugclone_media.jaeger"),
        ArtifactRole.SENTRY_EVENT: lambda: _sentry(col, path),
        ArtifactRole.PLAYWRIGHT_TRACE: lambda: _playwright(col, path, limits),
        ArtifactRole.EVIDENCE_BUNDLE: lambda: _bundle(col, path, media_type),
    }
    handler = handlers.get(role)
    if handler is None:
        return []
    handler()
    observations = col.finish()
    _corroborate(observations, report_text)
    return observations
