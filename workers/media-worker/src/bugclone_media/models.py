# SPDX-License-Identifier: Apache-2.0
"""Result models of the media worker."""

from __future__ import annotations

from typing import Any, Literal

from pydantic import BaseModel, Field, model_validator

from bugclone_domain.models.media import UploadRejectionCode, UploadValidation
from bugclone_domain.models.visual import OcrWord as OcrWord  # moved to the domain in contracts 0.11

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
    reason_code: str | None = Field(
        default=None, description="Same fine-grained code as ``code``; the field name of the domain UploadValidation"
    )

    @model_validator(mode="after")
    def _codes(self) -> ValidationReport:
        # Every rejection carries a stable fine-grained code under both names; an acceptance carries none.
        if self.ok:
            self.code = self.reason_code = None
        else:
            fine = self.code or self.reason_code or "invalid"
            self.code = self.reason_code = fine[:64]
        return self

    @property
    def rejection_class(self) -> UploadRejectionCode | None:
        """HTTP class of a rejection: ``unsupported_media`` (415), ``too_large`` (413) or ``invalid`` (422)."""
        return None if self.ok else rejection_class(self.code)

    def to_upload_validation(self) -> UploadValidation:
        """The shared ``bugclone_domain.models.media.UploadValidation`` form (``code`` = HTTP class,
        ``reason_code`` = this report's fine-grained code)."""
        return UploadValidation(
            ok=self.ok,
            media_type=self.media_type,
            reason=self.reason,
            metadata=dict(self.metadata),
            truncated=self.truncated,
            code=self.rejection_class,
            reason_code=self.reason_code,
        )


#: Fine-grained rejection codes answered with ``415 UNSUPPORTED_MEDIA``.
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
#: Fine-grained rejection codes answered with ``413 PAYLOAD_TOO_LARGE`` (size, pixel, page, duration, zip bomb).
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


def rejection_class(code: str | None) -> UploadRejectionCode:
    """HTTP class of a fine-grained rejection code: 415, 413 or (everything else) 422."""
    if code in UNSUPPORTED_MEDIA_CODES:
        return "unsupported_media"
    if code in TOO_LARGE_CODES:
        return "too_large"
    return "invalid"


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
