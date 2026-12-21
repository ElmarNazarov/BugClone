# SPDX-License-Identifier: Apache-2.0
"""Fault scenarios for the fault proxy (FP-14): latency, errors, resets, timeouts, bandwidth limits,
partitions and duplicate delivery. Profiles are versioned and fingerprinted so that experiment
metadata can be stored in a capsule. Probabilistic faults use a seeded RNG (deterministic for the
same request order).

``bugclone.fault-profile.v1`` is also the runtime configuration of the sandbox fault proxy
(:mod:`bugclone_dependencies.sandbox_proxy`). :func:`compile_fault_profile` compiles an approved domain
``FaultProfile`` (contracts 0.11) into it, using additive fields that older documents never set
(``phase``, ``match_methods``, ``match_path_prefix``, ``retry``/``reorder`` kinds, ``scenario_index``,
``protocol``, ``max_events``, ``source_fingerprint``). Such *sandbox* profiles run only on the sandbox
proxy; the in-process :class:`~bugclone_dependencies.fault_proxy.TcpFaultProxy` /
``HttpFaultProxy`` refuse them."""

from __future__ import annotations

import random
from dataclasses import dataclass, field
from typing import Any, Literal

from pydantic import Field, field_validator, model_validator

from bugclone_dependencies.matching import MatcherError, PathPattern
from bugclone_domain.canonical import content_hash
from bugclone_domain.models.common import StrictModel, omit_empty, omit_none

FAULT_PROFILE_SCHEMA = "bugclone.fault-profile.v1"
FaultKindName = Literal[
    "latency", "error", "reset", "timeout", "bandwidth", "partition", "duplicate", "retry", "reorder"
]
HTTP_ONLY_KINDS = frozenset({"error", "duplicate", "retry", "reorder"})
CONNECTION_KINDS = frozenset({"reset", "timeout", "partition"})
SANDBOX_ONLY_KINDS = frozenset({"retry", "reorder"})
SANDBOX_METHODS = ("GET", "HEAD", "OPTIONS", "POST", "PUT", "PATCH", "DELETE")
_PATH_PREFIX = r"^/[A-Za-z0-9._~!$&'()*+,;=:@%/\-]{0,499}$"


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
    # --- sandbox proxy fields (compiled from a domain FaultProfile; omitted when unset)
    phase: Literal["request", "response"] | None = Field(
        default=None, description="request: before the service sees it; response: on the way back", exclude_if=omit_none
    )
    match_methods: list[Literal["GET", "HEAD", "OPTIONS", "POST", "PUT", "PATCH", "DELETE"]] = Field(
        default_factory=list, exclude_if=omit_empty
    )
    match_path_prefix: str | None = Field(default=None, pattern=_PATH_PREFIX, exclude_if=omit_none)
    fail_first_n: int | None = Field(default=None, ge=1, le=10, exclude_if=omit_none)
    retry_mode: Literal["reset", "http_503", "timeout"] | None = Field(default=None, exclude_if=omit_none)
    window: int | None = Field(default=None, ge=2, le=16, exclude_if=omit_none)
    scenario: Literal["delay", "failure", "retry", "duplicate", "reorder"] | None = Field(
        default=None, description="Domain scenario kind this fault was compiled from", exclude_if=omit_none
    )
    scenario_index: int | None = Field(default=None, ge=0, le=15, exclude_if=omit_none)

    @field_validator("match_method")
    @classmethod
    def _method(cls, v: str | None) -> str | None:
        return v.upper() if v else v

    @property
    def sandbox_only(self) -> bool:
        return (
            self.kind in SANDBOX_ONLY_KINDS
            or any(
                value is not None
                for value in (self.phase, self.match_path_prefix, self.fail_first_n, self.retry_mode, self.window)
            )
            or bool(self.match_methods)
        )

    @model_validator(mode="after")
    def _kind_fields(self) -> FaultSpec:
        if self.kind == "latency" and self.latency_ms == 0 and self.jitter_ms == 0:
            raise ValueError("latency fault needs latency_ms or jitter_ms > 0")
        if self.kind == "bandwidth" and self.bandwidth_bytes_per_s is None:
            raise ValueError("bandwidth fault needs bandwidth_bytes_per_s")
        if self.kind == "retry" and (self.fail_first_n is None or self.retry_mode is None):
            raise ValueError("retry fault needs fail_first_n and retry_mode")
        if self.kind == "reorder" and self.window is None:
            raise ValueError("reorder fault needs window")
        if self.match_path_prefix is not None and ".." in self.match_path_prefix.split("/"):
            raise ValueError("match_path_prefix may not contain '..' segments")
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
    # --- sandbox proxy fields (omitted when unset, so older documents keep their fingerprint)
    protocol: Literal["http", "tcp"] | None = Field(default=None, exclude_if=omit_none)
    max_events: int | None = Field(default=None, ge=1, le=100_000, exclude_if=omit_none)
    source_fingerprint: str | None = Field(
        default=None,
        pattern=r"^sha256:[0-9a-f]{64}$",
        description="Fingerprint of the approved domain FaultProfile this document was compiled from",
        exclude_if=omit_none,
    )

    @model_validator(mode="after")
    def _unique(self) -> FaultProfile:
        ids = [f.fault_id for f in self.faults]
        if len(ids) != len(set(ids)):
            raise ValueError("duplicate fault ids in profile")
        return self

    def fingerprint(self) -> str:
        return content_hash(self)

    @property
    def sandbox_only(self) -> bool:
        """True for a compiled sandbox profile (it runs on the sandbox fault proxy only)."""
        return (
            any(f.sandbox_only for f in self.faults)
            or self.protocol is not None
            or self.max_events is not None
            or self.source_fingerprint is not None
        )

    def validate_for_mode(self, mode: Literal["tcp", "http"]) -> None:
        if self.sandbox_only:
            raise ValueError(
                "this profile was compiled for the sandbox fault proxy (bugclone_dependencies.sandbox_proxy)"
            )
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


def compile_fault_profile(declared: Any) -> FaultProfile:
    """Compile an approved domain ``FaultProfile`` (or its JSON mapping) into the sandbox proxy's
    ``bugclone.fault-profile.v1`` runtime document.

    ``direction`` becomes the ``phase`` of delay, failure and retry faults (``inbound`` -> ``request``,
    ``outbound`` -> ``response``); duplicate and reorder always act on requests. Each fault keeps the
    domain scenario kind and index so that proxy decisions map back to ``FaultEvent``s."""
    from bugclone_domain.models.faults import FaultProfile as DeclaredProfile

    profile = declared if isinstance(declared, DeclaredProfile) else DeclaredProfile.model_validate(declared)
    phase: Literal["request", "response"] = "request" if profile.direction == "inbound" else "response"
    faults: list[FaultSpec] = []
    for index, scenario in enumerate(profile.scenarios):
        common: dict[str, Any] = {
            "fault_id": f"s{index}-{scenario.kind}",
            "scenario": scenario.kind,
            "scenario_index": index,
            "match_path_prefix": scenario.path_prefix,
        }
        if scenario.kind == "delay":
            spec = FaultSpec(
                kind="latency",
                latency_ms=scenario.delay_ms,
                jitter_ms=scenario.jitter_ms,
                phase=phase,
                match_methods=list(scenario.methods),
                **common,
            )
        elif scenario.kind == "failure":
            kind = {"reset": "reset", "http_503": "error", "timeout": "timeout"}[scenario.mode]
            spec = FaultSpec(
                kind=kind,
                probability=scenario.rate,
                error_status=503,
                phase=phase,
                match_methods=list(scenario.methods),
                **common,
            )
        elif scenario.kind == "retry":
            spec = FaultSpec(
                kind="retry",
                fail_first_n=scenario.fail_first_n,
                retry_mode=scenario.mode,
                phase=phase,
                match_methods=list(scenario.methods),
                **common,
            )
        elif scenario.kind == "duplicate":
            spec = FaultSpec(
                kind="duplicate",
                probability=scenario.rate,
                duplicates=1,
                phase="request",
                match_methods=list(scenario.only_methods),
                **common,
            )
        else:
            spec = FaultSpec(
                kind="reorder",
                window=scenario.window,
                hold_ms=scenario.hold_ms,
                phase="request",
                match_methods=list(scenario.methods),
                **common,
            )
        faults.append(spec)
    return FaultProfile(
        profile_id=profile.target_service,
        seed=profile.seed,
        faults=faults,
        protocol=profile.protocol,
        max_events=profile.max_events,
        source_fingerprint=profile.fingerprint(),
    )
