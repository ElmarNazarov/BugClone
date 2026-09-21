"""Common base models and small shared value objects."""

from __future__ import annotations

from datetime import UTC, datetime
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator


def utcnow() -> datetime:
    return datetime.now(UTC)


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
    """Exact pointer into an evidence artifact (FR-08): page, time range, frame, event, line, bbox, path."""

    artifact_id: str
    kind: Literal["page", "timestamp", "frame", "event", "line", "bbox", "jsonpath", "whole"] = "whole"
    page: int | None = Field(default=None, ge=1)
    start_ms: int | None = Field(default=None, ge=0)
    end_ms: int | None = Field(default=None, ge=0)
    frame_index: int | None = Field(default=None, ge=0)
    event_id: str | None = None
    line: int | None = Field(default=None, ge=1)
    bbox: tuple[float, float, float, float] | None = None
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
