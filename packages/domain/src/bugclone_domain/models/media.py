# SPDX-License-Identifier: Apache-2.0
"""Upload validation outcome shared by the media worker and the API (FR-03, NFR-08, NFR-18, T-02).

``bugclone_media.validate_upload`` inspects a quarantined upload (magic bytes, declared type, size and
decoder limits) before anything parses it. :class:`UploadValidation` is the transport form of that
verdict: ``code`` is the coarse, stable rejection class the API maps to an HTTP status, ``reason_code``
the producer's fine-grained reason (for example ``decoder_timeout`` or ``path_traversal``).
"""

from __future__ import annotations

from typing import Any, Literal

from pydantic import Field, model_validator

from bugclone_domain.enums import ErrorCode
from bugclone_domain.errors import HTTP_STATUS_BY_CODE
from bugclone_domain.models.common import LenientModel

UploadRejectionCode = Literal["invalid", "unsupported_media", "too_large"]

UPLOAD_REJECTION_ERROR_CODES: dict[str, ErrorCode] = {
    "invalid": ErrorCode.VALIDATION_FAILED,
    "unsupported_media": ErrorCode.UNSUPPORTED_MEDIA,
    "too_large": ErrorCode.PAYLOAD_TOO_LARGE,
}


class UploadValidation(LenientModel):
    """Verdict of upload validation. ``reason`` never contains file content, only the cause."""

    ok: bool
    media_type: str = Field(description="Sniffed media type (application/octet-stream when unknown)")
    reason: str | None = None
    metadata: dict[str, Any] = Field(default_factory=dict, description="Structural facts only, no content")
    truncated: bool = Field(default=False, description="Accepted, but the content looks cut off (NFR-18)")
    code: UploadRejectionCode | None = Field(
        default=None,
        description="Rejection class when ok is false: invalid -> 422, unsupported_media -> 415, too_large -> 413",
    )
    reason_code: str | None = Field(default=None, description="Producer-specific fine-grained reason")

    @model_validator(mode="after")
    def _code_matches_ok(self) -> UploadValidation:
        # An accepted upload carries no rejection class; a rejection without one is "invalid" (422).
        if self.ok:
            self.code = None
        elif self.code is None:
            self.code = "invalid"
        return self

    def error_code(self) -> ErrorCode | None:
        """``ErrorCode`` of a rejected upload (``None`` when accepted)."""
        return None if self.code is None else UPLOAD_REJECTION_ERROR_CODES[self.code]

    def http_status(self) -> int | None:
        """HTTP status the API answers a rejected upload with (``None`` when accepted)."""
        error = self.error_code()
        return None if error is None else HTTP_STATUS_BY_CODE[error]
