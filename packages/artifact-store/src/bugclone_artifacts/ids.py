# SPDX-License-Identifier: Apache-2.0
"""Validation of every value that becomes part of a storage path or object key.

Only ``[A-Za-z0-9][A-Za-z0-9_-]{0,127}`` ids, lowercase SHA-256 hex digests and enum
classifications ever reach the filesystem, so ``..``, separators, drive letters, alternate data
streams and Windows device names (``CON``, ``NUL``, ``COM1``...) are impossible by construction.
"""

from __future__ import annotations

import re

from bugclone_artifacts.errors import InvalidIdentifierError
from bugclone_domain.enums import DataClassification

_SAFE_ID = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_\-]{0,127}$")
_SHA256 = re.compile(r"^[0-9a-f]{64}$")
_MEDIA_TYPE = re.compile(
    r"^[a-z0-9][a-z0-9!#$&^_.+\-]{0,126}/[a-z0-9][a-z0-9!#$&^_.+\-]{0,126}"
    r"(?:\s*;\s*[a-z0-9!#$&^_.+\-]{1,64}=(?:[a-z0-9!#$&^_.+\-]{1,128}|\"[^\"\\\r\n]{0,128}\"))*$"
)
_WINDOWS_DEVICE = re.compile(r"^(?:con|prn|aux|nul|com[0-9¹²³]|lpt[0-9¹²³]|conin\$|conout\$)$", re.IGNORECASE)


def safe_id(value: object, *, field: str) -> str:
    if not isinstance(value, str) or not _SAFE_ID.match(value) or _WINDOWS_DEVICE.match(value):
        raise InvalidIdentifierError(f"invalid {field}", details={"field": field})
    return value


def safe_sha256(value: object) -> str:
    if not isinstance(value, str) or not _SHA256.match(value):
        raise InvalidIdentifierError("invalid sha256 digest", details={"field": "sha256"})
    return value


def safe_media_type(value: object) -> str:
    if not isinstance(value, str):
        raise InvalidIdentifierError("invalid media type", details={"field": "media_type"})
    normalized = value.strip().lower()
    if len(normalized) > 255 or not _MEDIA_TYPE.match(normalized):
        raise InvalidIdentifierError("invalid media type", details={"field": "media_type"})
    return normalized


def safe_classification(value: object) -> DataClassification:
    try:
        return DataClassification(value)
    except ValueError as exc:
        raise InvalidIdentifierError("invalid classification", details={"field": "classification"}) from exc


def blob_key(project_id: str, classification: DataClassification, sha256: str) -> str:
    """Relative, ``/``-separated location of a published blob."""
    return f"projects/{project_id}/{classification.value}/{sha256[:2]}/{sha256}"


def quarantine_key(artifact_id: str) -> str:
    return f"quarantine/{artifact_id}"
