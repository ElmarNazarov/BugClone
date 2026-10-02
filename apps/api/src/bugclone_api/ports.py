"""Narrow interfaces to sibling packages that the API uses but does not depend on at install time.

* ``bugclone_artifacts`` (artifact store: filesystem CAS / S3) -> :class:`ArtifactStorePort`
* ``bugclone_media``     (upload validation)                    -> :data:`UploadValidator`
* ``bugclone_privacy``   (secret/PII scanning, redaction)       -> :data:`ContentScanner`, :data:`TextRedactor`

They are imported lazily by :func:`load_default_ports`. When a package is missing the port is ``None``
(or a conservative built-in for text redaction) and the API answers honestly: uploads return
``503 BACKEND_UNAVAILABLE`` without a store, stay ``QUARANTINED`` without a validator, and are marked
``blocked_external`` without a scanner. ``GET /capabilities`` reports each port's state.
"""

from __future__ import annotations

import asyncio
import importlib
import json
import re
from collections.abc import AsyncIterator, Awaitable, Callable
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Literal, Protocol, runtime_checkable

from pydantic import BaseModel, Field

from bugclone_domain.enums import ArtifactRole, DataClassification, SupportLevel
from bugclone_domain.models.platform import CapabilityReport
from bugclone_domain.models.policy import UploadLimits
from bugclone_domain.protocols import ArtifactRef, ArtifactStore

TEXT_SCAN_MAX_BYTES = 8 * 1024 * 1024


@runtime_checkable
class ArtifactStorePort(ArtifactStore, Protocol):
    """``bugclone_domain.protocols.ArtifactStore`` plus the guide §6 helpers the API needs."""

    async def put_bytes(
        self, project_id: str, data: bytes, media_type: str, classification: DataClassification
    ) -> ArtifactRef: ...

    async def read_bytes(self, ref: ArtifactRef) -> bytes: ...

    def local_path(self, ref: ArtifactRef) -> Path | None: ...

    async def delete(self, ref: ArtifactRef) -> bool: ...


class ValidationOutcome(BaseModel):
    """Local mirror of ``bugclone_media.ValidationReport`` (contract gap: not in bugclone_domain)."""

    ok: bool
    media_type: str
    reason: str | None = None
    metadata: dict[str, Any] = Field(default_factory=dict)
    truncated: bool = False
    code: Literal["invalid", "unsupported_media", "too_large"] = "invalid"


class ScanOutcome(BaseModel):
    """Summary of a privacy scan (local mirror of ``bugclone_privacy.ScanResult`` essentials)."""

    scanned: bool
    findings_count: int = 0
    finding_kinds: list[str] = Field(default_factory=list)
    blocked: bool = False
    notes: list[str] = Field(default_factory=list)


UploadValidator = Callable[[Path, str | None, ArtifactRole, UploadLimits], Awaitable[ValidationOutcome]]
ContentScanner = Callable[[Path, str], Awaitable[ScanOutcome]]
TextRedactor = Callable[[str], tuple[str, int]]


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
    """Conservative fallback redactor used only when ``bugclone_privacy`` is not installed.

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
    store: ArtifactStorePort | None = None
    validate_upload: UploadValidator | None = None
    scan_content: ContentScanner | None = None
    redact_text: TextRedactor = builtin_redact_text
    notes: dict[str, str] = field(default_factory=dict)

    def capability_reports(self) -> list[CapabilityReport]:
        def report(component: str, available: bool, ok_detail: str, remediation: str) -> CapabilityReport:
            if available:
                return CapabilityReport(component=component, level=SupportLevel.SUPPORTED, detail=ok_detail)
            return CapabilityReport(
                component=component,
                level=SupportLevel.BLOCKED,
                detail=self.notes.get(component, "not available"),
                remediation=remediation,
            )

        privacy_ok = self.redact_text is not builtin_redact_text
        reports = [
            report(
                "artifact-store",
                self.store is not None,
                "artifact store configured",
                "install bugclone-artifacts (uv sync --all-packages) and check BUGCLONE_ARTIFACT_BACKEND",
            ),
            report(
                "upload-validator",
                self.validate_upload is not None,
                "bugclone_media upload validation",
                "install bugclone-media; uploads stay QUARANTINED until validated",
            ),
            report(
                "privacy-scanner",
                self.scan_content is not None,
                "bugclone_privacy content scanning",
                "install bugclone-privacy; unscanned artifacts are blocked from external use",
            ),
        ]
        if not privacy_ok:
            reports.append(
                CapabilityReport(
                    component="text-redaction",
                    level=SupportLevel.EXPERIMENTAL,
                    detail="built-in regex redactor in use (bugclone_privacy not installed)",
                    remediation="install bugclone-privacy for full secret/PII detection",
                )
            )
        return reports


def _import(name: str) -> Any | None:
    try:
        return importlib.import_module(name)
    except ImportError:
        return None


def _media_validator(module: Any) -> UploadValidator:
    def _to_outcome(report: Any) -> ValidationOutcome:
        data = report.model_dump() if hasattr(report, "model_dump") else dict(report)
        reason = (data.get("reason") or "") if not data.get("ok") else data.get("reason")
        lowered = (reason or "").lower()
        code: Literal["invalid", "unsupported_media", "too_large"] = "invalid"
        if any(word in lowered for word in ("too large", "exceeds", "limit", "too many", "megapixel")):
            code = "too_large"
        elif any(word in lowered for word in ("media type", "mime", "unsupported", "mismatch")):
            code = "unsupported_media"
        return ValidationOutcome(
            ok=bool(data.get("ok")),
            media_type=str(data.get("media_type") or "application/octet-stream"),
            reason=reason,
            metadata=dict(data.get("metadata") or {}),
            truncated=bool(data.get("truncated")),
            code=code,
        )

    async def validate(
        path: Path, declared_media_type: str | None, role: ArtifactRole, limits: UploadLimits
    ) -> ValidationOutcome:
        report = await asyncio.to_thread(
            module.validate_upload, path, declared_media_type=declared_media_type, role=role, limits=limits
        )
        return _to_outcome(report)

    return validate


_TEXT_MEDIA = ("text/", "application/json", "application/x-ndjson", "application/har+json", "application/xml")


def _privacy_scanner(module: Any) -> ContentScanner:
    def _scan(path: Path, media_type: str) -> ScanOutcome:
        if not media_type.startswith(_TEXT_MEDIA) and not media_type.endswith("+json"):
            return ScanOutcome(
                scanned=False,
                blocked=True,
                notes=["binary content is not text-scanned; external use denied until reviewed"],
            )
        size = path.stat().st_size
        if size > TEXT_SCAN_MAX_BYTES:
            return ScanOutcome(scanned=False, blocked=True, notes=["content too large for inline scan"])
        raw = path.read_bytes()
        text = raw.decode("utf-8", errors="replace")
        result: Any
        if "json" in media_type and hasattr(module, "scan_json"):
            try:
                result = module.scan_json(json.loads(text))
            except ValueError:
                result = module.scan_text(text)
        else:
            result = module.scan_text(text)
        findings = list(getattr(result, "findings", []) or [])
        kinds = sorted({str(getattr(f, "kind", "unknown")) for f in findings})
        blocked = bool(getattr(result, "blocked", False)) or bool(findings)
        return ScanOutcome(scanned=True, findings_count=len(findings), finding_kinds=kinds, blocked=blocked)

    async def scan(path: Path, media_type: str) -> ScanOutcome:
        return await asyncio.to_thread(_scan, path, media_type)

    return scan


def _privacy_redactor(module: Any) -> TextRedactor:
    def redact(text: str) -> tuple[str, int]:
        result = module.scan_text(text)
        redacted = getattr(result, "redacted", text)
        return (redacted if isinstance(redacted, str) else text), len(getattr(result, "findings", []) or [])

    return redact


def load_default_ports(settings: Any) -> Ports:
    """Discover sibling packages; every missing one is recorded in ``notes`` (never a fake success)."""
    ports = Ports()
    artifacts = _import("bugclone_artifacts")
    if artifacts is None:
        ports.notes["artifact-store"] = "bugclone_artifacts is not installed"
    else:
        try:
            ports.store = artifacts.make_store(settings)
        except Exception as exc:  # configuration errors must not crash the API; reported via /capabilities
            ports.notes["artifact-store"] = f"artifact store unavailable: {type(exc).__name__}"
    media = _import("bugclone_media")
    if media is None or not hasattr(media, "validate_upload"):
        ports.notes["upload-validator"] = "bugclone_media is not installed"
    else:
        ports.validate_upload = _media_validator(media)
    privacy = _import("bugclone_privacy")
    if privacy is None or not hasattr(privacy, "scan_text"):
        ports.notes["privacy-scanner"] = "bugclone_privacy is not installed"
    else:
        ports.scan_content = _privacy_scanner(privacy)
        ports.redact_text = _privacy_redactor(privacy)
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
