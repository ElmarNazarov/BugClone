"""Fault scenarios for the fault proxy (FP-14): latency, errors, resets, timeouts, bandwidth limits,
partitions and duplicate delivery. Profiles are versioned and fingerprinted so that experiment
metadata can be stored in a capsule. Probabilistic faults use a seeded RNG (deterministic for the
same request order)."""

from __future__ import annotations

import random
from dataclasses import dataclass, field
from typing import Any, Literal

from pydantic import Field, field_validator, model_validator

from bugclone_dependencies.matching import MatcherError, PathPattern
from bugclone_domain.canonical import content_hash
from bugclone_domain.models.common import StrictModel

FAULT_PROFILE_SCHEMA = "bugclone.fault-profile.v1"
FaultKindName = Literal["latency", "error", "reset", "timeout", "bandwidth", "partition", "duplicate"]
HTTP_ONLY_KINDS = frozenset({"error", "duplicate"})
CONNECTION_KINDS = frozenset({"reset", "timeout", "partition"})


class FaultSpec(StrictModel):
    """One approved fault. ``direction`` applies to TCP stream faults (latency / bandwidth / reset)."""

    fault_id: str = Field(pattern=r"^[A-Za-z0-9][A-Za-z0-9_\-\.]{0,63}$")
    kind: FaultKindName
    enabled: bool = True
    direction: Literal["upstream", "downstream", "both"] = "both"
    probability: float = Field(default=1.0, ge=0.0, le=1.0)
    latency_ms: int = Field(default=0, ge=0, le=60_000)
    jitter_ms: int = Field(default=0, ge=0, le=60_000)
    bandwidth_bytes_per_s: int | None = Field(default=None, ge=1, le=1_000_000_000)
    error_status: int = Field(default=503, ge=400, le=599)
    error_body: Any | None = None
    reset_after_bytes: int | None = Field(default=None, ge=0)
    partition_mode: Literal["refuse", "blackhole"] = "refuse"
    hold_ms: int = Field(default=30_000, ge=0, le=300_000)
    duplicates: int = Field(default=1, ge=1, le=5)
    match_method: str | None = None
    match_path: str | None = None
    times: int | None = Field(default=None, ge=1)

    @field_validator("match_method")
    @classmethod
    def _method(cls, v: str | None) -> str | None:
        return v.upper() if v else v

    @model_validator(mode="after")
    def _kind_fields(self) -> FaultSpec:
        if self.kind == "latency" and self.latency_ms == 0 and self.jitter_ms == 0:
            raise ValueError("latency fault needs latency_ms or jitter_ms > 0")
        if self.kind == "bandwidth" and self.bandwidth_bytes_per_s is None:
            raise ValueError("bandwidth fault needs bandwidth_bytes_per_s")
        if self.match_path is not None:
            try:
                PathPattern.compile(self.match_path)
            except MatcherError as exc:
                raise ValueError(str(exc)) from exc
        return self

    def applies_to_request(self, method: str, path: str) -> bool:
        if self.match_method and self.match_method != method.upper():
            return False
        return not (self.match_path and PathPattern.compile(self.match_path).match(path) is None)


class FaultProfile(StrictModel):
    schema_version: Literal["bugclone.fault-profile.v1"] = FAULT_PROFILE_SCHEMA
    profile_id: str = "default"
    seed: int = 0
    faults: list[FaultSpec] = Field(default_factory=list)

    @model_validator(mode="after")
    def _unique(self) -> FaultProfile:
        ids = [f.fault_id for f in self.faults]
        if len(ids) != len(set(ids)):
            raise ValueError("duplicate fault ids in profile")
        return self

    def fingerprint(self) -> str:
        return content_hash(self)

    def validate_for_mode(self, mode: Literal["tcp", "http"]) -> None:
        if mode == "tcp":
            bad = [f.fault_id for f in self.faults if f.kind in HTTP_ONLY_KINDS or f.match_method or f.match_path]
            if bad:
                raise ValueError(f"faults {bad} need HTTP awareness and cannot run on a TCP proxy")


@dataclass
class FaultStats:
    applied: dict[str, int] = field(default_factory=dict)
    connections: int = 0
    requests: int = 0
    bytes_upstream: int = 0
    bytes_downstream: int = 0

    def as_dict(self) -> dict[str, Any]:
        return {
            "applied": dict(self.applied),
            "connections": self.connections,
            "requests": self.requests,
            "bytes_upstream": self.bytes_upstream,
            "bytes_downstream": self.bytes_downstream,
        }


class FaultInjector:
    """Decides which faults fire. Mutations happen on the event loop thread only."""

    def __init__(self, profile: FaultProfile | None = None) -> None:
        self.stats = FaultStats()
        self._profile = profile or FaultProfile()
        self._rng = random.Random(self._profile.seed)  # noqa: S311 - deterministic experiment RNG, not crypto
        self._used: dict[str, int] = {}

    @property
    def profile(self) -> FaultProfile:
        return self._profile

    def replace(self, profile: FaultProfile) -> None:
        self._profile = profile
        self._rng = random.Random(profile.seed)  # noqa: S311
        self._used = {}

    def set_enabled(self, fault_id: str, enabled: bool) -> bool:
        faults = []
        found = False
        for f in self._profile.faults:
            if f.fault_id == fault_id:
                found = True
                f = f.model_copy(update={"enabled": enabled})
            faults.append(f)
        if found:
            self._profile = self._profile.model_copy(update={"faults": faults})
        return found

    def active(
        self, kinds: frozenset[str] | set[str] | None = None, *, method: str | None = None, path: str | None = None
    ) -> list[FaultSpec]:
        """Faults that fire now. Probability and ``times`` are consumed for each returned fault."""
        fired: list[FaultSpec] = []
        for f in self._profile.faults:
            if not f.enabled or (kinds is not None and f.kind not in kinds):
                continue
            if method is not None and path is not None and not f.applies_to_request(method, path):
                continue
            if f.times is not None and self._used.get(f.fault_id, 0) >= f.times:
                continue
            if f.probability < 1.0 and self._rng.random() >= f.probability:
                continue
            self._used[f.fault_id] = self._used.get(f.fault_id, 0) + 1
            self.stats.applied[f.fault_id] = self.stats.applied.get(f.fault_id, 0) + 1
            fired.append(f)
        return fired

    def stream_faults(self, direction: Literal["upstream", "downstream"]) -> list[FaultSpec]:
        """Continuous per-chunk faults (latency/bandwidth); not counted against ``times``/probability."""
        return [
            f
            for f in self._profile.faults
            if f.enabled and f.kind in ("latency", "bandwidth") and f.direction in (direction, "both")
        ]

    def latency_s(self, fault: FaultSpec) -> float:
        jitter = self._rng.randint(0, fault.jitter_ms) if fault.jitter_ms else 0
        return (fault.latency_ms + jitter) / 1000

    def partitioned(self) -> FaultSpec | None:
        for f in self._profile.faults:
            if f.enabled and f.kind == "partition" and f.probability >= 1.0 and f.times is None:
                return f
        return None
