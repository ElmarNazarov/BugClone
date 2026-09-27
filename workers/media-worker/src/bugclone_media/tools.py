"""Detection of optional host tools (ffmpeg, ffprobe, tesseract) and capability reports.

Missing tools are never faked: callers get an honest ``BLOCKED`` result with remediation text.
Override tool locations with ``BUGCLONE_FFMPEG_BIN``, ``BUGCLONE_FFPROBE_BIN`` and
``BUGCLONE_TESSERACT_BIN``.
"""

from __future__ import annotations

import os
import shutil
import subprocess
from dataclasses import dataclass
from functools import lru_cache

from bugclone_domain.enums import SupportLevel
from bugclone_domain.models.platform import CapabilityReport

TOOL_ENV = {"ffmpeg": "BUGCLONE_FFMPEG_BIN", "ffprobe": "BUGCLONE_FFPROBE_BIN", "tesseract": "BUGCLONE_TESSERACT_BIN"}

REMEDIATION = {
    "ffmpeg": (
        "Install FFmpeg >= 5.1 (Windows: `winget install Gyan.FFmpeg`; Debian/Ubuntu: `apt-get install ffmpeg`; "
        "macOS: `brew install ffmpeg`) or set BUGCLONE_FFMPEG_BIN, or run the media worker in its container image. "
        "Until then video keyframe extraction is BLOCKED."
    ),
    "ffprobe": (
        "Install FFmpeg (ships ffprobe) or set BUGCLONE_FFPROBE_BIN. Without it video metadata comes from the "
        "built-in MP4/Matroska/AVI header parser only."
    ),
    "tesseract": (
        "Install Tesseract OCR >= 4 with the 'eng' language data (Windows: UB-Mannheim installer or "
        "`winget install UB-Mannheim.TesseractOCR`; Debian/Ubuntu: `apt-get install tesseract-ocr`; macOS: "
        "`brew install tesseract`) or set BUGCLONE_TESSERACT_BIN. Until then OCR is BLOCKED."
    ),
}

VERSION_TIMEOUT_S = 10


@dataclass(frozen=True)
class ToolInfo:
    name: str
    argv: tuple[str, ...] | None
    version: str | None
    error: str | None = None

    @property
    def available(self) -> bool:
        return self.argv is not None


def resolve_tool(name: str) -> list[str] | None:
    """argv prefix for ``name`` (env override first, then PATH), or ``None`` when absent."""
    override = os.environ.get(TOOL_ENV.get(name, ""), "").strip()
    if override:
        return [override] if os.path.isfile(override) else None
    found = shutil.which(name)
    return [found] if found else None


def _version(argv: list[str], name: str) -> tuple[str | None, str | None]:
    flag = "-version" if name in ("ffmpeg", "ffprobe") else "--version"
    try:
        proc = subprocess.run([*argv, flag], capture_output=True, timeout=VERSION_TIMEOUT_S, check=False)
    except (OSError, subprocess.TimeoutExpired) as exc:
        return None, type(exc).__name__
    output = (proc.stdout or proc.stderr or b"").decode("utf-8", "replace").strip().splitlines()
    if proc.returncode != 0 or not output:
        return None, f"exit code {proc.returncode}"
    return output[0][:200], None


@lru_cache(maxsize=16)
def _probe(name: str, argv_key: tuple[str, ...]) -> ToolInfo:
    if not argv_key:
        return ToolInfo(name=name, argv=None, version=None)
    version, error = _version(list(argv_key), name)
    if error is not None:
        return ToolInfo(name=name, argv=None, version=None, error=error)
    return ToolInfo(name=name, argv=argv_key, version=version)


def tool_info(name: str) -> ToolInfo:
    argv = resolve_tool(name)
    return _probe(name, tuple(argv or ()))


def clear_tool_cache() -> None:
    _probe.cache_clear()


def _python_library(component: str, module: str) -> CapabilityReport:
    try:
        imported = __import__(module)
    except ImportError as exc:  # pragma: no cover - dependency of this package
        return CapabilityReport(
            component=component,
            level=SupportLevel.BLOCKED,
            detail=f"import failed: {type(exc).__name__}",
            remediation=f"reinstall the bugclone-media package dependencies ({module})",
        )
    return CapabilityReport(
        component=component,
        level=SupportLevel.SUPPORTED,
        detail="bundled Python dependency",
        version=str(getattr(imported, "__version__", "")) or None,
    )


def tool_availability() -> list[CapabilityReport]:
    """Capability reports for media tooling (guide §6): ``SUPPORTED`` or honest ``BLOCKED``."""
    reports: list[CapabilityReport] = []
    purposes = {
        "ffmpeg": "video keyframe extraction",
        "ffprobe": "video stream metadata",
        "tesseract": "OCR of screenshots and video frames",
    }
    for name, purpose in purposes.items():
        info = tool_info(name)
        if info.available:
            reports.append(
                CapabilityReport(
                    component=name, level=SupportLevel.SUPPORTED, detail=f"{purpose} available", version=info.version
                )
            )
        else:
            why = f"not found ({TOOL_ENV[name]} or PATH)" if info.error is None else f"not runnable: {info.error}"
            reports.append(
                CapabilityReport(
                    component=name,
                    level=SupportLevel.BLOCKED,
                    detail=f"{name} {why}; {purpose} is unavailable",
                    remediation=REMEDIATION[name],
                )
            )
    reports.append(_python_library("pillow", "PIL"))
    reports.append(_python_library("pypdf", "pypdf"))
    return reports
