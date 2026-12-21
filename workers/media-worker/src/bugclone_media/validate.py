# SPDX-License-Identifier: Apache-2.0
"""Upload validation per artifact role and limits (FR-03, NFR-08, NFR-18, T-02, TH-06).

``validate_upload`` never raises for bad content: it returns a ``ValidationReport`` whose ``reason``
states exactly what is wrong (wrong type, corrupt, truncated, over a limit). ``validate_upload_isolated``
runs the same checks in a child process with a wall-clock timeout (decoder time limit).
"""

from __future__ import annotations

import json
import subprocess
import sys
from collections.abc import Callable
from pathlib import Path
from typing import Any

import yaml

from bugclone_domain.enums import ArtifactRole
from bugclone_domain.models.evidence import EvidenceBundle
from bugclone_domain.models.policy import UploadLimits
from bugclone_media.archive import inspect_tar, inspect_zip
from bugclone_media.errors import MediaRejectedError, UnsafeArchiveError
from bugclone_media.images import inspect_image
from bugclone_media.models import ValidationReport
from bugclone_media.parsers.common import ParsedRecords, load_json, load_json_lines
from bugclone_media.parsers.har import parse_har
from bugclone_media.parsers.logs import parse_log
from bugclone_media.parsers.playwright import parse_playwright_trace
from bugclone_media.parsers.sentry import parse_sentry_event
from bugclone_media.parsers.traces import parse_jaeger, parse_otlp_json
from bugclone_media.pdf import inspect_pdf
from bugclone_media.sniff import (
    EXECUTABLE_TYPES,
    OCTET_STREAM,
    SNIFF_BYTES,
    is_textual,
    normalize_media_type,
    sniff_media_type,
)
from bugclone_media.video import probe_video

MIB = 1024 * 1024
MAX_YAML_ALIASES = 100
DEFAULT_ISOLATION_TIMEOUT_S = 120

IMAGES = frozenset({"image/png", "image/jpeg", "image/webp"})
VIDEOS = frozenset({"video/mp4", "video/webm", "video/quicktime", "video/x-matroska"})
TEXT = frozenset({"text/plain", "text/markdown"})
JSON = frozenset({"application/json"})
NDJSON = frozenset({"application/x-ndjson"})
YAML = frozenset({"application/yaml"})
ZIP = frozenset({"application/zip"})
TARS = frozenset({"application/x-tar", "application/gzip"})

ROLE_MEDIA_TYPES: dict[ArtifactRole, frozenset[str]] = {
    ArtifactRole.SCREENSHOT: IMAGES,
    ArtifactRole.REFERENCE_SCREENSHOT: IMAGES,
    ArtifactRole.VIDEO: VIDEOS,
    ArtifactRole.REPORT_TEXT: TEXT,
    ArtifactRole.PDF: frozenset({"application/pdf"}),
    ArtifactRole.HAR: JSON,
    ArtifactRole.LOG: TEXT | JSON | NDJSON | frozenset({"application/gzip", "text/csv"}),
    ArtifactRole.OTEL_TRACE: JSON | NDJSON | frozenset({"application/gzip"}),
    ArtifactRole.PLAYWRIGHT_TRACE: ZIP,
    ArtifactRole.SENTRY_EVENT: JSON | NDJSON | frozenset({"text/plain"}),
    ArtifactRole.JAEGER_TRACE: JSON,
    ArtifactRole.EVIDENCE_BUNDLE: JSON | ZIP,
    ArtifactRole.OPENAPI: JSON | YAML,
    ArtifactRole.SCHEMA_DUMP: frozenset({"application/sql", "text/plain"}) | JSON | YAML,
    ArtifactRole.REFERENCE_DATASET: JSON
    | NDJSON
    | frozenset({"text/csv", "text/plain", "application/x-sqlite3"})
    | ZIP,
    ArtifactRole.FIXTURE: JSON | NDJSON | YAML | frozenset({"text/csv", "text/plain", "application/sql"}) | ZIP,
    ArtifactRole.SOURCE_SNAPSHOT: ZIP | TARS,
    ArtifactRole.PATCH: frozenset({"text/x-diff", "text/plain"}),
    ArtifactRole.SPEC: JSON | YAML | TEXT,
    ArtifactRole.RECEIPT: JSON,
    ArtifactRole.REPORT: JSON | TEXT | frozenset({"text/html", "application/pdf"}),
    ArtifactRole.CAPSULE: ZIP | TARS,
    # Masked DOM snapshots of the capture extension (HTML, never rendered) or JSON element dumps (FP-09).
    ArtifactRole.DOM_SNAPSHOT: JSON | frozenset({"text/html"}),
    ArtifactRole.NETWORK_LOG: JSON | NDJSON,
}
#: Types never accepted, whatever the role (active content and executables).
ALWAYS_REJECTED = EXECUTABLE_TYPES | frozenset({"image/svg+xml"})
_GENERIC_DECLARED = frozenset({OCTET_STREAM, "binary/octet-stream", "application/unknown", "application/x-empty"})


def allowed_media_types(role: ArtifactRole) -> frozenset[str] | None:
    """Accepted types for ``role``; ``None`` means any recognized, non-executable type (``other``)."""
    return ROLE_MEDIA_TYPES.get(ArtifactRole(role))


def _reject(
    code: str, reason: str, media_type: str, metadata: dict[str, Any], *, truncated: bool = False
) -> ValidationReport:
    return ValidationReport(
        ok=False, media_type=media_type, reason=reason, metadata=metadata, truncated=truncated, code=code
    )


def _resolve_type(sniffed: str, declared: str | None, allowed: frozenset[str] | None) -> tuple[str, str | None]:
    """Final media type and an optional mismatch reason. Bytes win; textual refinements are allowed."""
    if declared is None or declared in _GENERIC_DECLARED or declared == sniffed:
        return sniffed, None
    if is_textual(sniffed) and is_textual(declared):
        if sniffed == "text/plain" and (allowed is None or declared in allowed):
            return declared, None  # e.g. CSV or Markdown cannot be told apart from plain text by bytes
        if declared == "text/plain" or declared.startswith("text/"):
            return sniffed, None  # JSON/YAML declared as text: content decides
        if sniffed in ("application/json", "application/x-ndjson") and declared in (
            "application/json",
            "application/x-ndjson",
        ):
            return sniffed, None
    if sniffed in ("video/x-matroska", "video/webm") and declared in ("video/webm", "video/x-matroska"):
        return sniffed, None
    if {sniffed, declared} == {"video/mp4", "video/quicktime"}:
        return sniffed, None
    return sniffed, f"declared type {declared} does not match the content ({sniffed})"


def _yaml_check(path: Path) -> dict[str, Any]:
    aliases = 0
    try:
        with path.open("rb") as fh:
            for event in yaml.parse(fh, Loader=yaml.SafeLoader):
                if isinstance(event, yaml.AliasEvent):
                    aliases += 1
                    if aliases > MAX_YAML_ALIASES:
                        raise MediaRejectedError("yaml_alias_limit", f"YAML uses more than {MAX_YAML_ALIASES} aliases")
        with path.open("rb") as fh:
            doc = yaml.safe_load(fh)
    except yaml.YAMLError as exc:
        mark = getattr(exc, "problem_mark", None)
        where = f" (line {mark.line + 1}, column {mark.column + 1})" if mark is not None else ""
        raise MediaRejectedError("invalid_yaml", f"not valid YAML{where}") from exc
    return {"top_level": type(doc).__name__}


def _json_doc(path: Path, code: str) -> Any:
    return load_json(path.read_bytes(), code=code)


def _records_meta(records: ParsedRecords, label: str) -> dict[str, Any]:
    return {f"{label}_count": records.total, "parsed_count": len(records), "records_truncated": records.truncated}


def _check_openapi(path: Path, media_type: str) -> dict[str, Any]:
    if media_type == "application/yaml":
        _yaml_check(path)
        with path.open("rb") as fh:
            doc = yaml.safe_load(fh)
    else:
        doc = _json_doc(path, "invalid_openapi")
    if not isinstance(doc, dict) or not (doc.get("openapi") or doc.get("swagger")):
        raise MediaRejectedError("invalid_openapi", "document has no 'openapi' or 'swagger' version field")
    if not isinstance(doc.get("paths", {}), dict):
        raise MediaRejectedError("invalid_openapi", "'paths' must be an object")
    return {"openapi_version": str(doc.get("openapi") or doc.get("swagger"))[:16], "paths": len(doc.get("paths") or {})}


def _check_evidence_bundle(path: Path, media_type: str, limits: UploadLimits) -> dict[str, Any]:
    if media_type == "application/zip":
        inventory = inspect_zip(path, limits=limits, allow_nested=True)
        manifest = [
            n
            for n in inventory.names()
            if n.rsplit("/", 1)[-1] in (".bugclone-evidence.json", "bugclone-evidence.json")
        ]
        if not manifest:
            raise MediaRejectedError(
                "invalid_evidence_bundle", "bundle archive has no .bugclone-evidence.json manifest"
            )
        return {"entries": inventory.file_count, "expanded_bytes": inventory.total_size}
    doc = _json_doc(path, "invalid_evidence_bundle")
    try:
        bundle = EvidenceBundle.model_validate(doc)
    except ValueError as exc:
        errors = getattr(exc, "errors", lambda: [])()
        where = ".".join(str(p) for p in errors[0]["loc"]) if errors else "document"
        raise MediaRejectedError(
            "invalid_evidence_bundle", f"evidence bundle does not match the schema at '{where}'"
        ) from exc
    return {"events": len(bundle.events), "artifacts": len(bundle.artifacts), "schema_version": bundle.schema_version}


def _text_meta(path: Path, *, require_utf8: bool) -> dict[str, Any]:
    raw = path.read_bytes()
    text = raw.decode("utf-8-sig", "replace")
    replaced = text.count("�")
    if require_utf8 and replaced:
        raise MediaRejectedError("invalid_encoding", "text is not valid UTF-8")
    return {
        "lines": text.count("\n") + (0 if text.endswith("\n") or not text else 1),
        "invalid_utf8_sequences": replaced,
    }


def _deep_check(path: Path, role: ArtifactRole, media_type: str, limits: UploadLimits) -> tuple[dict[str, Any], bool]:
    """Format-specific structural validation. Returns (metadata, truncated)."""
    if media_type.startswith("image/"):
        return inspect_image(path, limits=limits), False
    if media_type.startswith("video/"):
        meta = probe_video(path, media_type)
        duration = meta.get("duration_s")
        if duration is not None and duration > limits.max_video_seconds:
            raise MediaRejectedError(
                "video_too_long",
                f"video is {duration:.1f}s long; limit is {limits.max_video_seconds}s",
                metadata={"duration_s": duration},
            )
        if duration is None:
            meta["duration_note"] = "container does not record a duration; sampling is bounded by max_video_seconds"
        return meta, bool(meta.get("truncated"))
    if media_type == "application/pdf":
        meta = inspect_pdf(path, max_pages=limits.max_pdf_pages)
        return meta, bool(meta.get("truncated"))
    if media_type == "application/zip":
        if role is ArtifactRole.PLAYWRIGHT_TRACE:
            records = parse_playwright_trace(path, limits=limits)
            return _records_meta(records, "event"), records.truncated
        if role is ArtifactRole.EVIDENCE_BUNDLE:
            return _check_evidence_bundle(path, media_type, limits), False
        inventory = inspect_zip(path, limits=limits, allow_nested=True)
        return {"entries": inventory.file_count, "expanded_bytes": inventory.total_size}, False
    if media_type in ("application/x-tar", "application/gzip") and role in (
        ArtifactRole.SOURCE_SNAPSHOT,
        ArtifactRole.CAPSULE,
    ):
        inventory = inspect_tar(path, limits=limits)
        return {"entries": inventory.file_count, "expanded_bytes": inventory.total_size}, False
    checkers: dict[ArtifactRole, Callable[[], tuple[dict[str, Any], bool]]] = {
        ArtifactRole.HAR: lambda: _har_meta(path),
        ArtifactRole.OTEL_TRACE: lambda: _records_result(parse_otlp_json(path.read_bytes()), "record"),
        ArtifactRole.JAEGER_TRACE: lambda: _records_result(parse_jaeger(path.read_bytes()), "span"),
        ArtifactRole.LOG: lambda: _records_result(parse_log(path.read_bytes()), "record"),
        ArtifactRole.SENTRY_EVENT: lambda: _sentry_meta(path),
        ArtifactRole.OPENAPI: lambda: (_check_openapi(path, media_type), False),
        ArtifactRole.EVIDENCE_BUNDLE: lambda: (_check_evidence_bundle(path, media_type, limits), False),
    }
    if role in checkers:
        return checkers[role]()
    if media_type == "application/yaml":
        return _yaml_check(path), False
    if media_type in ("application/json",):
        doc = _json_doc(path, "invalid_json")
        return {"top_level": type(doc).__name__}, False
    if media_type == "application/x-ndjson":
        return {"records": len(load_json_lines(path.read_bytes()))}, False
    if media_type == "application/x-sqlite3":
        return {"format": "sqlite3"}, False
    if is_textual(media_type):
        return _text_meta(path, require_utf8=role in (ArtifactRole.REPORT_TEXT, ArtifactRole.PATCH)), False
    return {}, False


def _records_result(records: ParsedRecords, label: str) -> tuple[dict[str, Any], bool]:
    if records.total == 0:
        raise MediaRejectedError("empty_content", "no records were found in the file")
    return _records_meta(records, label), records.truncated


def _har_meta(path: Path) -> tuple[dict[str, Any], bool]:
    sanitized, summaries = parse_har(path.read_bytes())
    info = sanitized["log"]["_bugclone"]
    return {
        "entries": info["entries_total"],
        "failed_requests": sum(1 for s in summaries if s["failed"]),
        "pages": len(sanitized["log"]["pages"]),
    }, bool(info["truncated"])


def _sentry_meta(path: Path) -> tuple[dict[str, Any], bool]:
    event = parse_sentry_event(path.read_bytes())
    return {
        "exceptions": len(event["exceptions"]),
        "breadcrumbs": len(event["breadcrumbs"]),
        "platform": event["platform"],
    }, False


def validate_upload(
    path: Path,
    *,
    declared_media_type: str | None,
    role: ArtifactRole,
    limits: UploadLimits,
    filename: str | None = None,
) -> ValidationReport:
    """Check one quarantined upload (guide §6). Content is sniffed; the declared type must agree."""
    path = Path(path)
    role = ArtifactRole(role)
    declared = normalize_media_type(declared_media_type)
    name_hint = filename or path.name
    metadata: dict[str, Any] = {"role": role.value, "declared_media_type": declared}
    try:
        size = path.stat().st_size
    except OSError:
        return _reject("unreadable", "the uploaded file cannot be read", declared or OCTET_STREAM, metadata)
    metadata["size_bytes"] = size
    if size == 0:
        return _reject("empty_file", "the uploaded file is empty", "application/x-empty", metadata)
    limit = limits.max_file_mib * MIB
    if size > limit:
        return _reject(
            "file_too_large",
            f"file is {size / MIB:.1f} MiB; limit is {limits.max_file_mib} MiB",
            declared or OCTET_STREAM,
            metadata,
        )
    with path.open("rb") as fh:
        head = fh.read(SNIFF_BYTES)
    sniffed = sniff_media_type(head, name_hint)
    metadata["sniffed_media_type"] = sniffed
    if sniffed in ALWAYS_REJECTED:
        return _reject("executable_content", f"{sniffed} content is never accepted", sniffed, metadata)
    allowed = allowed_media_types(role)
    media_type, mismatch = _resolve_type(sniffed, declared, allowed)
    if mismatch:
        return _reject("declared_type_mismatch", mismatch, sniffed, metadata)
    if sniffed == OCTET_STREAM:
        return _reject("unrecognized_format", "the file format is not recognized", media_type, metadata)
    if allowed is not None and media_type not in allowed:
        return _reject(
            "media_type_not_allowed",
            f"role '{role.value}' accepts {', '.join(sorted(allowed))}; the content is {media_type}",
            media_type,
            metadata,
        )
    try:
        details, truncated = _deep_check(path, role, media_type, limits)
    except UnsafeArchiveError as exc:
        return _reject(
            exc.reason_code,
            str(exc),
            media_type,
            {**metadata, **{k: v for k, v in exc.details.items() if k != "reason_code"}},
        )
    except MediaRejectedError as exc:
        return _reject(exc.reason_code, str(exc), media_type, {**metadata, **exc.metadata})
    except MemoryError:
        return _reject("decoder_limit", "decoding exceeded the memory budget", media_type, metadata)
    except RecursionError:
        return _reject("json_too_deep", "content nesting exceeds the parser limit", media_type, metadata)
    metadata.update(details)
    return ValidationReport(ok=True, media_type=media_type, metadata=metadata, truncated=truncated)


def validate_upload_isolated(
    path: Path,
    *,
    declared_media_type: str | None,
    role: ArtifactRole,
    limits: UploadLimits,
    filename: str | None = None,
    timeout_s: float = DEFAULT_ISOLATION_TIMEOUT_S,
) -> ValidationReport:
    """Run :func:`validate_upload` in a separate Python process with a wall-clock limit, so a
    pathological decoder input cannot hang or crash the worker (TH-06: limits before decoder)."""
    argv = [
        sys.executable, "-I", "-m", "bugclone_media", "validate", str(Path(path).resolve()),
        "--role", ArtifactRole(role).value, "--limits-json", limits.model_dump_json(),
    ]  # fmt: skip
    if declared_media_type:
        argv += ["--declared", declared_media_type]
    if filename:
        argv += ["--filename", filename]
    try:
        proc = subprocess.run(argv, capture_output=True, timeout=timeout_s, check=False)
    except subprocess.TimeoutExpired:
        return _reject(
            "decoder_timeout",
            f"validation exceeded {timeout_s:.0f}s and was stopped",
            normalize_media_type(declared_media_type) or OCTET_STREAM,
            {"role": ArtifactRole(role).value},
        )
    try:
        return ValidationReport.model_validate(json.loads(proc.stdout.decode("utf-8")))
    except (ValueError, UnicodeDecodeError):
        return _reject(
            "validator_crashed",
            f"the validation process failed (exit code {proc.returncode})",
            normalize_media_type(declared_media_type) or OCTET_STREAM,
            {"role": ArtifactRole(role).value},
        )
