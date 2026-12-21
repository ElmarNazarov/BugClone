# SPDX-License-Identifier: Apache-2.0
"""Stable request fingerprints (prompt hashes) used for audit records and mock replay keys.

The fingerprint covers purpose, prompt version, messages, attachment digests and the schema. It
deliberately excludes ``max_output_tokens`` and ``temperature`` (the structured caller clamps output
tokens to the remaining budget) so that replay fixtures stay stable.
"""

from __future__ import annotations

import base64
import binascii
from typing import Any

from bugclone_domain.canonical import canonical_json, content_hash, sha256_hex
from bugclone_domain.models.llm import ModelAttachment, SanitizedModelRequest


def _attachment_digest(attachment: ModelAttachment) -> dict[str, Any]:
    digest: str | None = None
    if attachment.bytes_b64 is not None:
        try:
            digest = sha256_hex(base64.b64decode(attachment.bytes_b64, validate=True))
        except (binascii.Error, ValueError):
            digest = sha256_hex(attachment.bytes_b64)
    return {
        "artifact_id": attachment.artifact_id,
        "media_type": attachment.media_type,
        "classification": attachment.classification.value,
        "sha256": digest,
    }


def request_fingerprint(request: SanitizedModelRequest, schema: dict[str, Any]) -> str:
    """``sha256:<hex>`` over the canonical JSON of the semantic request content."""
    return content_hash(
        {
            "purpose": request.purpose,
            "prompt_version": request.prompt_version,
            "messages": [{"role": m.role, "content": m.content} for m in request.messages],
            "attachments": [_attachment_digest(a) for a in request.attachments],
            "schema": schema,
        }
    )


def estimate_tokens(text: str) -> int:
    """Cheap deterministic token estimate (~4 characters per token), used for budget reservation."""
    return max(1, (len(text) + 3) // 4)


def estimate_request_tokens(request: SanitizedModelRequest, schema: dict[str, Any]) -> int:
    total = sum(estimate_tokens(m.content) + 4 for m in request.messages)
    total += estimate_tokens(canonical_json(schema))
    # Images are charged a flat conservative estimate per attachment.
    total += 1500 * sum(1 for a in request.attachments if a.bytes_b64)
    return total
