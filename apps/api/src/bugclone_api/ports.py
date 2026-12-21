# SPDX-License-Identifier: Apache-2.0
"""Narrow interfaces to the sibling packages the API delegates to (guide §6).

* ``bugclone_artifacts`` (filesystem CAS / S3, quarantine -> publish)  -> ``protocols.InternalArtifactStore``
* ``bugclone_media``     (upload validation, decoder limits)          -> :data:`UploadValidator`
  (answers ``models.media.UploadValidation``)
* ``bugclone_privacy``   (leak gate, secret/PII redaction)            -> :data:`ContentScanner`,
  :data:`ContentSanitizer`, :data:`TextRedactor`

:func:`load_default_ports` wires the real packages (they are dependencies of ``bugclone-api``). It runs
lazily (first request / lifespan), never at import time. If a package cannot be imported or a backend
cannot be configured, the port stays ``None`` and the API answers honestly: uploads return
``503 BACKEND_UNAVAILABLE`` without a store, stay ``QUARANTINED`` without a validator and are marked
``blocked_external`` without a scanner; ``GET /capabilities`` reports each port's state with remediation.
Tests inject in-memory fakes through ``create_app(..., ports=Ports(...))``.
"""

from __future__ import annotations

import asyncio
import importlib
import json
import re
from collections.abc import AsyncIterator, Awaitable, Callable
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Literal

from pydantic import BaseModel, Field

from bugclone_domain.enums import ArtifactRole, SupportLevel
from bugclone_domain.models.media import UploadValidation
from bugclone_domain.models.platform import CapabilityReport
from bugclone_domain.models.policy import UploadLimits
from bugclone_domain.protocols import InternalArtifactStore

MIB = 1024 * 1024
DEFAULT_SCAN_MAX_BYTES = 32 * MIB
DEFAULT_SANITIZE_MAX_BYTES = 16 * MIB
MAX_SCAN_NOTES = 12


#: Former local protocol; the shared ``bugclone_domain.protocols.InternalArtifactStore`` replaces it.
ArtifactStorePort = InternalArtifactStore


# ----------------------------------------------------------------------------------- validation
RejectionClass = Literal["invalid", "unsupported_media", "too_large"]

#: ``bugclone_media.ValidationReport.code`` values answered with ``415 UNSUPPORTED_MEDIA``.
UNSUPPORTED_MEDIA_CODES = frozenset(
    {
        "unsupported_media",
        "declared_type_mismatch",
        "media_type_not_allowed",
        "unrecognized_format",
        "executable_content",
        "unsupported_image_format",
        "unsupported_video_format",
        "unsupported_compression",
    }
)
#: Codes answered with ``413 PAYLOAD_TOO_LARGE`` (size, pixel, page, duration and zip-bomb limits).
TOO_LARGE_CODES = frozenset(
    {
        "too_large",
        "file_too_large",
        "image_too_large",
        "video_too_long",
        "video_header_too_large",
        "too_many_pages",
        "trace_too_large",
        "too_many_entries",
        "expanded_size_exceeded",
        "compression_ratio_exceeded",
        "decoder_limit",
    }
)


def rejection_class(code: str | None) -> RejectionClass:
    """HTTP class of a validator rejection code: 415, 413 or (everything else) 422."""
    if code in UNSUPPORTED_MEDIA_CODES:
        return "unsupported_media"
    if code in TOO_LARGE_CODES:
        return "too_large"
    return "invalid"


#: Former local mirror of ``bugclone_media.ValidationReport``; the shared ``UploadValidation`` replaces it.
#: ``code`` is the coarse HTTP class (``invalid`` / ``unsupported_media`` / ``too_large``) and ``reason_code``
#: the validator's fine-grained machine code (for example ``compression_ratio_exceeded``).
ValidationOutcome = UploadValidation


def upload_validation(
    *,
    ok: bool,
    media_type: str,
    reason: str | None = None,
    metadata: dict[str, Any] | None = None,
    truncated: bool = False,
    code: str | None = None,
) -> UploadValidation:
    """``UploadValidation`` from a validator answer whose ``code`` may be fine-grained (see :func:`rejection_class`)."""
    return UploadValidation(
        ok=ok,
        media_type=media_type,
        reason=reason,
        metadata=dict(metadata or {}),
        truncated=truncated,
        code=None if ok else rejection_class(code),
        reason_code=code[:64] if code else None,
    )


# ----------------------------------------------------------------------------------- privacy
GateDecision = Literal["PASSED", "NEEDS_REVIEW", "BLOCKED"]


def _gate_decision(gate: str) -> GateDecision:
    """Narrow a privacy gate string; anything unknown is treated as ``BLOCKED``."""
    if gate == "PASSED":
        return "PASSED"
    if gate == "NEEDS_REVIEW":
        return "NEEDS_REVIEW"
    return "BLOCKED"


class ScanOutcome(BaseModel):
    """Summary of a privacy scan (local mirror of the ``bugclone_privacy.PrivacyReport`` essentials).

    Never carries raw excerpts: only finding kinds, counts and notes written by the scanner.
    """

    scanned: bool
    findings_count: int = 0
    finding_kinds: list[str] = Field(default_factory=list)
    blocked: bool = False
    notes: list[str] = Field(default_factory=list)
    gate: GateDecision | None = None


class SanitizedContent(BaseModel):
    """A redacted derivative of an upload (``PROJECT_SANITIZED``), produced by trusted code."""

    data: bytes = Field(repr=False)
    media_type: str
    redaction_count: int = 0
    notes: list[str] = Field(default_factory=list)


UploadValidator = Callable[[Path, str | None, ArtifactRole, UploadLimits], Awaitable[UploadValidation]]
ContentScanner = Callable[[Path, str], Awaitable[ScanOutcome]]
BytesScanner = Callable[[bytes, str], Awaitable[ScanOutcome]]
ContentSanitizer = Callable[[Path, str, ArtifactRole], Awaitable[SanitizedContent | None]]
TextRedactor = Callable[[str], tuple[str, int]]
ToolReporter = Callable[[], list[CapabilityReport]]


# ----------------------------------------------------------------------------------- built-in redactor
_BUILTIN_PATTERNS: tuple[re.Pattern[str], ...] = (
    re.compile(r"-----BEGIN [A-Z ]*PRIVATE KEY-----.*?-----END [A-Z ]*PRIVATE KEY-----", re.DOTALL),
    re.compile(r"(?i)\b(bearer|basic)\s+[A-Za-z0-9._~+/=\-]{8,}"),
    re.compile(r"(?i)\b(password|passwd|pwd|secret|token|api[_\-]?key|access[_\-]?key)\b\s*[:=]\s*\S+"),
    re.compile(r"\b(?:bct|bcx_canary|ghp|gho|ghs|glpat|xox[abp])_[A-Za-z0-9_\-]{8,}"),
    re.compile(r"\bAKIA[0-9A-Z]{16}\b"),
    re.compile(r"\bsk-[A-Za-z0-9]{20,}\b"),
    re.compile(r"\b[a-z][a-z0-9+.\-]*://[^\s:/@]+:[^\s@/]+@"),
    re.compile(r"\b[A-Za-z0-9._%+\-]+@[A-Za-z0-9.\-]+\.[A-Za-z]{2,}\b"),
    re.compile(r"\b(?:\d[ \-]?){13,19}\b"),
)


def builtin_redact_text(text: str) -> tuple[str, int]:
    """Conservative fallback redactor used only when ``bugclone_privacy`` cannot be imported.

    Best effort (regex): credentials, bearer/basic auth, URLs with userinfo, emails, card-like numbers.
    """
    count = 0
    redacted = text
    for pattern in _BUILTIN_PATTERNS:
        redacted, n = pattern.subn("[REDACTED]", redacted)
        count += n
    return redacted, count


# ----------------------------------------------------------------------------------- port bundle
@dataclass
class Ports:
    store: InternalArtifactStore | None = None
    validate_upload: UploadValidator | None = None
    scan_content: ContentScanner | None = None
    #: Secret/privacy scan of in-memory internal outputs (evidence, reports); ``None`` leaves them unscanned.
    scan_bytes: BytesScanner | None = None
    redact_text: TextRedactor = builtin_redact_text
    sanitize_content: ContentSanitizer | None = None
    media_tools: ToolReporter | None = None
    notes: dict[str, str] = field(default_factory=dict)
    details: dict[str, str] = field(default_factory=dict)

    def capability_reports(self) -> list[CapabilityReport]:
        def report(component: str, available: bool, ok_detail: str, remediation: str) -> CapabilityReport:
            if available:
                return CapabilityReport(
                    component=component, level=SupportLevel.SUPPORTED, detail=self.details.get(component, ok_detail)
                )
            return CapabilityReport(
                component=component,
                level=SupportLevel.BLOCKED,
                detail=self.notes.get(component, "not available"),
                remediation=remediation,
            )

        reports = [
            report(
                "artifact-store",
                self.store is not None,
                "artifact store configured",
                "install bugclone-artifacts (uv sync --all-packages); check BUGCLONE_ARTIFACT_BACKEND, BUGCLONE_S3_*",
            ),
            report(
                "upload-validator",
                self.validate_upload is not None,
                "upload validation available",
                "install bugclone-media; until then uploads stay QUARANTINED and are never published",
            ),
            report(
                "privacy-scanner",
                self.scan_content is not None,
                "privacy scanning available",
                "install bugclone-privacy; until then every upload is blocked from external use",
            ),
        ]
        if self.sanitize_content is not None:
            reports.append(
                CapabilityReport(
                    component="upload-sanitizer",
                    level=SupportLevel.SUPPORTED,
                    detail=self.details.get(
                        "upload-sanitizer", "sanitized copies of text, JSON and HAR uploads are produced"
                    ),
                )
            )
        else:
            reports.append(
                CapabilityReport(
                    component="upload-sanitizer",
                    level=SupportLevel.BLOCKED,
                    detail=self.notes.get("upload-sanitizer", "no sanitized copies are produced"),
                    remediation="install bugclone-privacy and bugclone-media to derive sanitized copies of uploads",
                )
            )
        if self.redact_text is builtin_redact_text:
            reports.append(
                CapabilityReport(
                    component="text-redaction",
                    level=SupportLevel.EXPERIMENTAL,
                    detail="built-in regex redactor in use (bugclone_privacy not importable)",
                    remediation="install bugclone-privacy for full secret/PII detection",
                )
            )
        return reports


def _import(name: str) -> Any | None:
    try:
        return importlib.import_module(name)
    except ImportError:
        return None


# ----------------------------------------------------------------------------------- media
def _to_outcome(report: Any) -> UploadValidation:
    data = report.model_dump() if hasattr(report, "model_dump") else dict(report)
    # ``reason_code`` (media worker 0.11) is the fine-grained cause; older reports carry it in ``code``.
    raw_code = data.get("reason_code") or data.get("code")
    return upload_validation(
        ok=bool(data.get("ok")),
        media_type=str(data.get("media_type") or "application/octet-stream"),
        reason=data.get("reason"),
        metadata=dict(data.get("metadata") or {}),
        truncated=bool(data.get("truncated")),
        code=str(raw_code) if raw_code else None,
    )


def media_validator(module: Any, *, isolated: bool = True, timeout_s: float = 120.0) -> UploadValidator:
    """``bugclone_media.validate_upload_isolated`` (separate ``python -I`` process with a wall-clock limit)
    or the in-process ``validate_upload``; the report's ``code`` decides 413 / 415 / 422."""

    async def validate(
        path: Path, declared_media_type: str | None, role: ArtifactRole, limits: UploadLimits
    ) -> UploadValidation:
        if isolated:
            report = await asyncio.to_thread(
                module.validate_upload_isolated,
                path,
                declared_media_type=declared_media_type,
                role=role,
                limits=limits,
                timeout_s=timeout_s,
            )
        else:
            report = await asyncio.to_thread(
                module.validate_upload, path, declared_media_type=declared_media_type, role=role, limits=limits
            )
        return _to_outcome(report)

    return validate


# ----------------------------------------------------------------------------------- privacy
def _clean_notes(notes: list[str]) -> list[str]:
    out: list[str] = []
    for note in notes:
        if note.startswith("Pattern-based best-effort scan"):
            continue  # the constant scope disclaimer; documented in the README instead
        out.append(note[:300])
        if len(out) >= MAX_SCAN_NOTES:
            break
    return out


def privacy_scanner(module: Any, *, max_bytes: int = DEFAULT_SCAN_MAX_BYTES) -> ContentScanner:
    """``bugclone_privacy.leak_gate`` over the upload bytes. Anything but ``PASSED`` blocks external use;
    images, PDFs and video are ``NEEDS_REVIEW`` (pixels cannot be machine-scanned)."""

    def _scan(path: Path, media_type: str) -> ScanOutcome:
        if path.stat().st_size > max_bytes:
            return _too_large(max_bytes)
        return _leak_gate(module, path.read_bytes(), "upload")

    async def scan(path: Path, media_type: str) -> ScanOutcome:
        return await asyncio.to_thread(_scan, path, media_type)

    return scan


def _too_large(max_bytes: int) -> ScanOutcome:
    return ScanOutcome(
        scanned=False,
        blocked=True,
        gate="BLOCKED",
        notes=[f"content larger than {max_bytes // MIB} MiB was not scanned; external use denied"],
    )


def _leak_gate(module: Any, data: bytes, scope: str) -> ScanOutcome:
    report = module.leak_gate({scope: data}, scope=scope)
    gate = str(getattr(report.gate, "value", report.gate))
    counts: dict[str, int] = dict(report.counts_by_kind)
    return ScanOutcome(
        scanned=True,
        findings_count=len(report.findings),
        finding_kinds=sorted(counts),
        blocked=gate != "PASSED",
        notes=_clean_notes(list(report.notes)),
        gate=_gate_decision(gate),
    )


def privacy_bytes_scanner(module: Any, *, max_bytes: int = DEFAULT_SCAN_MAX_BYTES) -> BytesScanner:
    """``bugclone_privacy.leak_gate`` over an internal output held in memory (evidence secret scan, FP-32)."""

    def _scan(data: bytes) -> ScanOutcome:
        if len(data) > max_bytes:
            return _too_large(max_bytes)
        return _leak_gate(module, data, "evidence")

    async def scan(data: bytes, media_type: str) -> ScanOutcome:
        return await asyncio.to_thread(_scan, data)

    return scan


_JSON_TYPES = ("application/json", "application/har+json")
_TEXT_TYPES = (
    "text/",
    "application/x-ndjson",
    "application/yaml",
    "application/x-yaml",
    "application/sql",
    "application/xml",
)


def content_sanitizer(
    privacy: Any, media: Any | None, *, max_bytes: int = DEFAULT_SANITIZE_MAX_BYTES
) -> ContentSanitizer:
    """Redacted copies of textual uploads: HAR via ``bugclone_media.parse_har`` then ``scan_json``;
    JSON via ``scan_json`` (same shape); other text via ``scan_text``. Binary media get no copy."""

    def _sanitize(path: Path, media_type: str, role: ArtifactRole) -> SanitizedContent | None:
        is_json = media_type.startswith(_JSON_TYPES) or media_type.endswith("+json")
        is_text = is_json or media_type.startswith(_TEXT_TYPES)
        if not is_text or path.stat().st_size > max_bytes:
            return None
        raw = path.read_bytes()
        notes: list[str] = []
        if role == ArtifactRole.HAR and media is not None and is_json:
            try:
                sanitized_har, _summaries = media.parse_har(raw)
            except Exception as exc:  # invalid HAR content: fall back to plain JSON redaction
                notes.append(f"HAR normalisation skipped ({type(exc).__name__}); JSON redaction applied")
            else:
                result = privacy.scan_json(sanitized_har)
                data = json.dumps(result.redacted, ensure_ascii=False, sort_keys=True).encode("utf-8")
                notes.append("HAR normalised: query values, cookies, credential headers and bodies removed")
                return SanitizedContent(
                    data=data, media_type="application/json", redaction_count=len(result.findings), notes=notes
                )
        text = raw.decode("utf-8", errors="replace")
        if is_json:
            try:
                parsed = json.loads(text)
            except (ValueError, RecursionError):
                parsed = None
            if parsed is not None:
                result = privacy.scan_json(parsed)
                data = json.dumps(result.redacted, ensure_ascii=False, sort_keys=True).encode("utf-8")
                return SanitizedContent(
                    data=data, media_type="application/json", redaction_count=len(result.findings), notes=notes
                )
        result = privacy.scan_text(text)
        redacted = result.redacted if isinstance(result.redacted, str) else text
        return SanitizedContent(
            data=redacted.encode("utf-8"), media_type=media_type, redaction_count=len(result.findings), notes=notes
        )

    async def sanitize(path: Path, media_type: str, role: ArtifactRole) -> SanitizedContent | None:
        return await asyncio.to_thread(_sanitize, path, media_type, role)

    return sanitize


def privacy_redactor(module: Any) -> TextRedactor:
    def redact(text: str) -> tuple[str, int]:
        result = module.scan_text(text)
        redacted = getattr(result, "redacted", text)
        return (redacted if isinstance(redacted, str) else text), len(getattr(result, "findings", []) or [])

    return redact


# ----------------------------------------------------------------------------------- discovery
def load_default_ports(settings: Any) -> Ports:
    """Wire the sibling packages; every failure is recorded in ``notes`` (never a fake success).

    Called lazily (``AppState.ports``); constructing the filesystem store creates ``{home}/cas``.
    """
    ports = Ports()
    artifacts = _import("bugclone_artifacts")
    if artifacts is None:
        ports.notes["artifact-store"] = "bugclone_artifacts is not installed"
    else:
        try:
            ports.store = artifacts.make_store(settings)
        except Exception as exc:  # configuration errors must not crash the API; reported via /capabilities
            ports.notes["artifact-store"] = f"artifact store unavailable: {type(exc).__name__}"
        else:
            backend = getattr(settings, "artifact_backend", "fs")
            ports.details["artifact-store"] = (
                "S3-compatible content-addressed store (quarantine -> publish)"
                if backend == "s3"
                else "filesystem content-addressed store under {home}/cas (quarantine -> publish)"
            )
    media = _import("bugclone_media")
    if media is None or not hasattr(media, "validate_upload"):
        ports.notes["upload-validator"] = "bugclone_media is not installed"
    else:
        isolated = bool(getattr(settings, "upload_validation_isolated", True)) and hasattr(
            media, "validate_upload_isolated"
        )
        timeout_s = float(getattr(settings, "upload_validation_timeout_seconds", 120.0))
        ports.validate_upload = media_validator(media, isolated=isolated, timeout_s=timeout_s)
        ports.details["upload-validator"] = (
            f"bugclone_media validation in an isolated process (timeout {timeout_s:.0f}s)"
            if isolated
            else "bugclone_media validation in-process (BUGCLONE_UPLOAD_VALIDATION_ISOLATED=false)"
        )
        if hasattr(media, "tool_availability"):
            ports.media_tools = media.tool_availability
    privacy = _import("bugclone_privacy")
    if privacy is None or not hasattr(privacy, "leak_gate"):
        ports.notes["privacy-scanner"] = "bugclone_privacy is not installed"
        ports.notes["upload-sanitizer"] = "bugclone_privacy is not installed"
    else:
        scan_max = int(getattr(settings, "upload_scan_max_mib", DEFAULT_SCAN_MAX_BYTES // MIB)) * MIB
        sanitize_max = int(getattr(settings, "upload_sanitize_max_mib", DEFAULT_SANITIZE_MAX_BYTES // MIB)) * MIB
        ports.scan_content = privacy_scanner(privacy, max_bytes=scan_max)
        ports.scan_bytes = privacy_bytes_scanner(privacy, max_bytes=scan_max)
        ports.redact_text = privacy_redactor(privacy)
        ports.sanitize_content = content_sanitizer(privacy, media, max_bytes=sanitize_max)
        ports.details["privacy-scanner"] = (
            f"bugclone_privacy leak gate on uploads up to {scan_max // MIB} MiB "
            "(images, PDFs and video need a human preview)"
        )
        ports.details["upload-sanitizer"] = (
            f"sanitized PROJECT_SANITIZED copies of text, JSON and HAR uploads up to {sanitize_max // MIB} MiB"
        )
    return ports


async def iter_file(path: Path, chunk_size: int = 1024 * 1024) -> AsyncIterator[bytes]:
    """Async chunk iterator over a local file (feeds ``ArtifactStore.put_quarantined``)."""
    handle = await asyncio.to_thread(path.open, "rb")
    try:
        while True:
            chunk = await asyncio.to_thread(handle.read, chunk_size)
            if not chunk:
                break
            yield chunk
    finally:
        await asyncio.to_thread(handle.close)
