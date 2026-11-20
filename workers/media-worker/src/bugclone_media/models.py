"""Result models of the media worker."""

from __future__ import annotations

from typing import Any, Literal

from pydantic import BaseModel, Field

ToolStatus = Literal["OK", "BLOCKED", "FAILED", "TIMEOUT"]


class ValidationReport(BaseModel):
    """Outcome of :func:`bugclone_media.validate_upload` (guide §6, FR-03, NFR-08, NFR-18).

    ``reason`` is a precise human-readable rejection cause, ``code`` its stable machine form.
    ``truncated`` flags content that appears cut off but was accepted (never silent, NFR-18).
    """

    ok: bool
    media_type: str
    reason: str | None = None
    metadata: dict[str, Any] = Field(default_factory=dict)
    truncated: bool = False
    code: str | None = None


class Keyframe(BaseModel):
    index: int
    time_ms: int | None = None
    path: str
    width: int | None = None
    height: int | None = None


class KeyframeResult(BaseModel):
    """Video keyframe extraction (Master §8.2 step 5). ``BLOCKED`` when ffmpeg is unavailable."""

    status: ToolStatus
    frames: list[Keyframe] = Field(default_factory=list)
    truncated: bool = False
    reason: str | None = None
    remediation: str | None = None
    tool_version: str | None = None
    tool_mode: str | None = Field(default=None, description="native binary or the media tools container")


class OcrWord(BaseModel):
    """One recognised word with its normalized ``(x0, y0, x1, y1)`` box (used for region grounding)."""

    text: str
    bbox: tuple[float, float, float, float]
    confidence: float


class OcrLine(BaseModel):
    text_sanitized: str
    confidence: float
    bbox: tuple[float, float, float, float]
    words: int = 0
    word_boxes: list[OcrWord] = Field(
        default_factory=list,
        description="per-word boxes; empty when sanitization changed the line (words would leak raw text)",
    )


class OcrResult(BaseModel):
    """OCR over one image. Text is sanitized by ``bugclone_privacy`` before it leaves this module."""

    status: ToolStatus
    lines: list[OcrLine] = Field(default_factory=list)
    reason: str | None = None
    remediation: str | None = None
    tool_version: str | None = None
    language: str = "eng"
    tool_mode: str | None = Field(default=None, description="native binary or the media tools container")
    width: int | None = Field(default=None, description="pixel width the normalized boxes refer to")
    height: int | None = Field(default=None, description="pixel height the normalized boxes refer to")
