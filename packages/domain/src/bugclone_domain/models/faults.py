# SPDX-License-Identifier: Apache-2.0
"""Approved fault scenarios (FP-14, BD-12; added in 0.11).

A :class:`FaultProfile` declares *which* controlled faults a fault-injection experiment (or a discovery
``async_fault`` episode) may apply to one sandbox service: delay, failure, retry, duplicate delivery and
reorder, each bounded and only where the protocol semantics allow it. It is typed and validated here so
that the API, the experiment executor, the runner and the capsule all agree on the same document, and it
is fingerprinted (:meth:`FaultProfile.fingerprint`) so a capsule can record exactly what was applied.

Placement: the trusted runner puts a fault proxy in front of ``target_service`` inside the sandbox
network (callers reach the proxy under the service's name). ``direction`` selects the leg a delay or a
failure acts on: ``inbound`` - before the request reaches the service (the service never sees it);
``outbound`` (default) - on the response leg, after the service processed the request (the caller sees
the failure after the side effect: the retry / duplicate-processing class of defects). Duplicate and
reorder always act on requests. Probabilistic choices use a RNG seeded with ``seed``, so the same request
order gives the same faults. The proxy never leaves the sandbox network.

:class:`FaultEvent` records each decision for evidence (``bugclone.fault-events.v1``): sequence, time,
scenario, method and path (query string removed) or byte count, and the action. Never headers, bodies or
credentials.

``bugclone_dependencies.faults.FaultProfile`` (``bugclone.fault-profile.v1``) is the fault proxy's
lower-level runtime configuration; the dependency adapter compiles this declaration into it.
"""

from __future__ import annotations

from typing import Annotated, Literal

from pydantic import Field, field_validator, model_validator

from bugclone_domain.canonical import content_hash
from bugclone_domain.models.common import SERVICE_NAME_PATTERN, StrictModel
from bugclone_domain.version import FAULT_EVENTS_SCHEMA

HttpMethod = Literal["GET", "HEAD", "OPTIONS", "POST", "PUT", "PATCH", "DELETE"]
#: RFC 9110 idempotent methods: the default set a duplicate-delivery scenario may repeat.
IDEMPOTENT_METHODS: tuple[HttpMethod, ...] = ("GET", "HEAD", "OPTIONS", "PUT", "DELETE")
FailureMode = Literal["reset", "http_503", "timeout"]
FaultScenarioKind = Literal["delay", "failure", "retry", "duplicate", "reorder"]
#: Path prefix of a request scenario: service-relative, no query or fragment (``..`` segments are rejected).
PATH_PREFIX_PATTERN = r"^/[A-Za-z0-9._~!$&'()*+,;=:@%/\-]{0,500}$"
MAX_SCENARIOS = 16


def _unique_methods(methods: list[HttpMethod]) -> list[HttpMethod]:
    if len(set(methods)) != len(methods):
        raise ValueError("methods must not repeat")
    return methods


def _default_duplicate_methods() -> list[HttpMethod]:
    return ["GET", "PUT", "DELETE"]


def _no_traversal(value: str | None) -> str | None:
    if value is not None and ".." in value.split("/"):
        raise ValueError("path_prefix must not contain '..' segments")
    return value


class DelayScenario(StrictModel):
    """Delay matching traffic by ``delay_ms`` plus a seeded uniform jitter in ``[0, jitter_ms]``."""

    kind: Literal["delay"] = "delay"
    delay_ms: int = Field(ge=1, le=60_000)
    jitter_ms: int = Field(default=0, ge=0, le=60_000)
    methods: list[HttpMethod] = Field(default_factory=list, description="Empty = every method (HTTP only)")
    path_prefix: str | None = Field(default=None, pattern=PATH_PREFIX_PATTERN, description="HTTP only")

    @field_validator("methods")
    @classmethod
    def _distinct_methods(cls, value: list[HttpMethod]) -> list[HttpMethod]:
        return _unique_methods(value)

    @field_validator("path_prefix")
    @classmethod
    def _plain_prefix(cls, value: str | None) -> str | None:
        return _no_traversal(value)


class FailureScenario(StrictModel):
    """Fail a seeded fraction ``rate`` of matching requests: connection reset, HTTP 503 or a timeout
    (the proxy holds the request until the caller gives up, bounded by the sandbox TTL)."""

    kind: Literal["failure"] = "failure"
    mode: FailureMode
    rate: float = Field(ge=0.0, le=1.0)
    methods: list[HttpMethod] = Field(default_factory=list, description="Empty = every method (HTTP only)")
    path_prefix: str | None = Field(default=None, pattern=PATH_PREFIX_PATTERN, description="HTTP only")

    @field_validator("methods")
    @classmethod
    def _distinct_methods(cls, value: list[HttpMethod]) -> list[HttpMethod]:
        return _unique_methods(value)

    @field_validator("path_prefix")
    @classmethod
    def _plain_prefix(cls, value: str | None) -> str | None:
        return _no_traversal(value)


class RetryScenario(StrictModel):
    """Fail the first ``fail_first_n`` matching requests of each method + path with ``mode``, then let them
    through: exercises the caller's retry policy deterministically (HTTP only)."""

    kind: Literal["retry"] = "retry"
    fail_first_n: int = Field(ge=1, le=10)
    mode: FailureMode = "http_503"
    methods: list[HttpMethod] = Field(default_factory=list, description="Empty = every method")
    path_prefix: str | None = Field(default=None, pattern=PATH_PREFIX_PATTERN)

    @field_validator("methods")
    @classmethod
    def _distinct_methods(cls, value: list[HttpMethod]) -> list[HttpMethod]:
        return _unique_methods(value)

    @field_validator("path_prefix")
    @classmethod
    def _plain_prefix(cls, value: str | None) -> str | None:
        return _no_traversal(value)


class DuplicateScenario(StrictModel):
    """Deliver a seeded fraction ``rate`` of matching requests twice (HTTP only).

    Only the listed methods are duplicated; the default is the idempotent ``GET``/``PUT``/``DELETE``.
    Listing ``POST`` or ``PATCH`` is an explicit statement that the protocol allows redelivery (for
    example an at-least-once event webhook) and is part of what the approval reviews.
    """

    kind: Literal["duplicate"] = "duplicate"
    rate: float = Field(ge=0.0, le=1.0)
    only_methods: list[HttpMethod] = Field(
        default_factory=_default_duplicate_methods, description="Methods that may be redelivered (at least one)"
    )
    path_prefix: str | None = Field(default=None, pattern=PATH_PREFIX_PATTERN)

    @field_validator("only_methods")
    @classmethod
    def _distinct_methods(cls, value: list[HttpMethod]) -> list[HttpMethod]:
        if not value:
            raise ValueError("only_methods needs at least one method")
        return _unique_methods(value)

    @field_validator("path_prefix")
    @classmethod
    def _plain_prefix(cls, value: str | None) -> str | None:
        return _no_traversal(value)


class ReorderScenario(StrictModel):
    """Collect up to ``window`` concurrent matching requests (waiting at most ``hold_ms``) and forward them
    in a seeded permutation (HTTP only). Sequential traffic is never reordered."""

    kind: Literal["reorder"] = "reorder"
    window: int = Field(ge=2, le=16)
    hold_ms: int = Field(default=250, ge=1, le=10_000)
    methods: list[HttpMethod] = Field(default_factory=list, description="Empty = every method")
    path_prefix: str | None = Field(default=None, pattern=PATH_PREFIX_PATTERN)

    @field_validator("methods")
    @classmethod
    def _distinct_methods(cls, value: list[HttpMethod]) -> list[HttpMethod]:
        return _unique_methods(value)

    @field_validator("path_prefix")
    @classmethod
    def _plain_prefix(cls, value: str | None) -> str | None:
        return _no_traversal(value)


FaultScenario = Annotated[
    DelayScenario | FailureScenario | RetryScenario | DuplicateScenario | ReorderScenario,
    Field(discriminator="kind"),
]


class FaultProfile(StrictModel):
    """The approved fault scenarios for one sandbox service (FP-14). See the module docstring."""

    target_service: str = Field(pattern=SERVICE_NAME_PATTERN, description="Sandbox service behind the fault proxy")
    port: int | None = Field(default=None, ge=1, le=65535, description="Service port; null = its internal_port")
    protocol: Literal["http", "tcp"] = Field(
        default="http", description="tcp: only delay and failure (reset/timeout), without method/path filters"
    )
    direction: Literal["inbound", "outbound"] = "outbound"
    scenarios: list[FaultScenario] = Field(description=f"1..{MAX_SCENARIOS} scenarios, applied in order")
    seed: int = Field(default=0, ge=0, le=2**63 - 1)
    max_events: int = Field(default=1000, ge=1, le=100_000, description="Recorded FaultEvents per attempt (bound)")

    @field_validator("scenarios")
    @classmethod
    def _scenario_count(cls, value: list[FaultScenario]) -> list[FaultScenario]:
        # Bounds are checked here rather than as minItems/maxItems so generated TypeScript stays a plain array.
        if not 1 <= len(value) <= MAX_SCENARIOS:
            raise ValueError(f"a fault profile needs 1..{MAX_SCENARIOS} scenarios")
        return value

    @model_validator(mode="after")
    def _protocol_semantics(self) -> FaultProfile:
        if self.protocol == "tcp":
            for index, scenario in enumerate(self.scenarios):
                if not isinstance(scenario, DelayScenario | FailureScenario):
                    raise ValueError(f"scenarios[{index}]: {scenario.kind} needs HTTP awareness (protocol=http)")
                if isinstance(scenario, FailureScenario) and scenario.mode == "http_503":
                    raise ValueError(f"scenarios[{index}]: http_503 needs protocol=http")
                if scenario.methods or scenario.path_prefix is not None:
                    raise ValueError(f"scenarios[{index}]: method/path filters need protocol=http")
        return self

    def fingerprint(self) -> str:
        """``sha256:`` of the canonical JSON form (recorded in experiment results and capsules)."""
        return content_hash(self)


FaultAction = Literal["delayed", "failed", "reset", "timed_out", "duplicated", "reordered", "passed"]


class FaultEvent(StrictModel):
    """One decision of the fault proxy (evidence; no headers, bodies or credentials)."""

    seq: int = Field(ge=0, description="0-based order of the decision within the attempt")
    at_ms: int = Field(ge=0, description="Milliseconds since the attempt started")
    scenario: FaultScenarioKind
    scenario_index: int = Field(ge=0, lt=MAX_SCENARIOS, description="Index into FaultProfile.scenarios")
    action: FaultAction
    attempt: int | None = Field(default=None, ge=1, description="Experiment attempt the event belongs to")
    method: HttpMethod | None = None
    path: str | None = Field(default=None, max_length=500, description="Request path without query or fragment")
    status: int | None = Field(default=None, ge=100, le=599, description="Status returned to the caller, if any")
    bytes: int | None = Field(default=None, ge=0, description="TCP payload bytes affected (protocol=tcp)")
    delay_ms: int | None = Field(default=None, ge=0)

    @field_validator("path")
    @classmethod
    def _plain_path(cls, value: str | None) -> str | None:
        if value is not None and (not value.startswith("/") or "?" in value or "#" in value):
            raise ValueError("path must be service-relative without query string or fragment")
        return value


class FaultEventLog(StrictModel):
    """The fault events of one experiment (``bugclone.fault-events.v1``), stored as a JSON artifact and,
    for packaged experiments, as a capsule evidence file."""

    schema_version: Literal["bugclone.fault-events.v1"] = FAULT_EVENTS_SCHEMA
    profile_fingerprint: str = Field(pattern=r"^sha256:[0-9a-f]{64}$")
    events: list[FaultEvent] = Field(default_factory=list)
    dropped: int = Field(default=0, ge=0, description="Events beyond FaultProfile.max_events (not recorded)")
    truncated: bool = False

    @model_validator(mode="after")
    def _ordered(self) -> FaultEventLog:
        seqs = [(e.attempt or 0, e.seq) for e in self.events]
        if seqs != sorted(seqs) or len(set(seqs)) != len(seqs):
            raise ValueError("events must be ordered by (attempt, seq) without duplicates")
        if self.dropped and not self.truncated:
            raise ValueError("dropped events imply truncated=true")
        return self
