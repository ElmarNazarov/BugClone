# SPDX-License-Identifier: Apache-2.0
"""Deterministic sandbox resource names (guide §6 sandbox rules)."""

from __future__ import annotations

import re
from datetime import UTC, datetime

_HEX = re.compile(r"[^0-9a-f]")


def runtime8(runtime_id: str) -> str:
    """Short, collision-resistant runtime tag.

    Runtime ids are UUIDv7 whose leading bits are a millisecond timestamp, so the *trailing* random
    hex digits are used (two sandboxes created in the same minute must not share a project name).
    """
    digits = _HEX.sub("", runtime_id.lower())
    if len(digits) < 8:
        raise ValueError("runtime id must contain at least 8 hex digits")
    return digits[-8:]


def project_name(runtime_id: str) -> str:
    """Compose project ``bc-<runtime8>``."""
    return f"bc-{runtime8(runtime_id)}"


def network_name(runtime_id: str) -> str:
    """Internal sandbox network ``bc-<runtime8>-net``."""
    return f"{project_name(runtime_id)}-net"


def built_image_tag(runtime_id: str, service: str) -> str:
    """Local tag of an image built from the snapshot for one sandbox service."""
    return f"bc-{runtime8(runtime_id)}-{service}:sandbox"


def namespace_name(runtime_id: str) -> str:
    """Kubernetes namespace of a cluster-profile sandbox."""
    return f"bc-{runtime8(runtime_id)}"


def epoch_seconds(moment: datetime) -> int:
    if moment.tzinfo is None:
        moment = moment.replace(tzinfo=UTC)
    return int(moment.timestamp())


def from_epoch_seconds(value: str | int) -> datetime:
    return datetime.fromtimestamp(int(value), tz=UTC)
