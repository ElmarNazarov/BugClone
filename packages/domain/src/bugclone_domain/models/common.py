# SPDX-License-Identifier: Apache-2.0
"""Common base models and small shared value objects."""

from __future__ import annotations

from collections.abc import Callable
from datetime import UTC, datetime
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator

#: Sandbox service names (compose service, network alias): lower-case, starts with a letter, max 31 chars.
SERVICE_NAME_PATTERN = r"^[a-z][a-z0-9-]{0,30}$"


def utcnow() -> datetime:
    return datetime.now(UTC)


# ------------------------------------------------------------------------------ additive fields
# A field added to an already published model is serialized only while it differs from its default
# (``Field(exclude_if=...)``). Documents written before the field existed therefore keep their exact
# JSON form: content hashes (``schema_hash``, spec, scope and manifest hashes) stay stable, and strict
# consumers that predate the field (the Rust engine's ``deny_unknown_fields`` structs, strict
# TypeScript mirrors) keep accepting them. The JSON Schemas still list the field with its default, and
# readers fill the default in when the key is absent.


def omit_none(value: object) -> bool:
    """``exclude_if`` predicate of an additive field whose default is ``None``."""
    return value is None


def omit_empty(value: object) -> bool:
    """``exclude_if`` predicate of an additive collection field whose default is empty."""
    return isinstance(value, list | tuple | dict | set | frozenset) and len(value) == 0


def omit_equal(default: object) -> Callable[[object], bool]:
    """``exclude_if`` predicate of an additive scalar field: omitted while it equals ``default``."""

    def _is_default(value: object) -> bool:
        return type(value) is type(default) and value == default

    return _is_default


class StrictModel(BaseModel):
    """Execution specs reject unknown fields (§6.2: unknown fields -> reject in execution spec)."""

    model_config = ConfigDict(extra="forbid", populate_by_name=True, use_enum_values=False)


class LenientModel(BaseModel):
    """Metadata readers may ignore unknown non-executable fields of a compatible minor version."""

    model_config = ConfigDict(extra="ignore", populate_by_name=True)


class Budgets(StrictModel):
    """Per case/run budget (NFR-07). Enforced before every activity start."""

    wall_seconds: int = Field(default=1800, ge=10, le=86_400)
    max_candidates: int = Field(default=100, ge=0, le=100_000)
    max_llm_calls: int = Field(default=20, ge=0, le=10_000)
    max_tokens: int = Field(default=100_000, ge=0, le=100_000_000)
    max_cost_usd: float | None = Field(default=None, ge=0)


class ResourceLimits(StrictModel):
    """Sandbox limits (NFR-06)."""

    cpu_cores: float = Field(default=4.0, gt=0, le=64)
    memory_mib: int = Field(default=8192, ge=128, le=262_144)
    disk_mib: int = Field(default=20_480, ge=256, le=1_048_576)
    pids: int = Field(default=512, ge=16, le=65_536)
    ttl_seconds: int = Field(default=3600, ge=30, le=86_400)


class Locator(StrictModel):
    """Exact pointer into an evidence artifact (FR-08): page, time range, frame, event, line, bbox, path.

    ``bbox`` is ``(x0, y0, x1, y1)``: the left, top, right and bottom edges of the region as fractions
    of the image (or page) width and height, origin at the top-left corner, so a well-formed region has
    ``x0 <= x1`` and ``y0 <= y1``; ``(0, 0, 1, 1)`` is the whole image.
    """

    artifact_id: str
    kind: Literal["page", "timestamp", "frame", "event", "line", "bbox", "jsonpath", "whole"] = "whole"
    page: int | None = Field(default=None, ge=1)
    start_ms: int | None = Field(default=None, ge=0)
    end_ms: int | None = Field(default=None, ge=0)
    frame_index: int | None = Field(default=None, ge=0)
    event_id: str | None = None
    line: int | None = Field(default=None, ge=1)
    bbox: tuple[float, float, float, float] | None = Field(
        default=None,
        description="(x0, y0, x1, y1): left, top, right and bottom edges normalized to [0..1], origin top-left",
    )
    jsonpath: str | None = None

    @field_validator("bbox")
    @classmethod
    def _normalized_bbox(cls, v: tuple[float, float, float, float] | None) -> tuple[float, float, float, float] | None:
        if v is not None and not all(0.0 <= c <= 1.0 for c in v):
            raise ValueError("bbox must be normalized to [0..1]")
        return v


class Usage(StrictModel):
    used: float = 0
    limit: float | None = None


class KeyValue(StrictModel):
    key: str
    value: Any
