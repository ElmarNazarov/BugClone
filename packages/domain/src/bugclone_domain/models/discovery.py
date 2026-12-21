# SPDX-License-Identifier: Apache-2.0
"""Autonomous Discovery contracts (§21.6): DiscoverySpec, ActionSpec, InvariantSpec, findings, coverage."""

from __future__ import annotations

from datetime import datetime
from typing import Any, Literal

from pydantic import Field

from bugclone_domain.canonical import content_hash
from bugclone_domain.enums import (
    ActionKind,
    DiscoveryCapability,
    DiscoveryStrategy,
    FindingStatus,
    InvariantProvenance,
    InvariantReviewStatus,
)
from bugclone_domain.models.common import StrictModel
from bugclone_domain.models.dataset import ScopedPredicate
from bugclone_domain.models.oracle import Check, HttpRequestSpec


class DiscoveryBudget(StrictModel):
    max_wall_seconds: int = Field(default=1800, ge=10, le=86_400)
    max_actions: int = Field(default=100, ge=1, le=100_000)
    max_episodes: int = Field(default=10, ge=1, le=10_000)
    max_parallel_sessions: int = Field(default=2, ge=1, le=64)
    max_llm_calls: int = Field(default=10, ge=0, le=10_000)
    max_storage_mib: int = Field(default=256, ge=1, le=1_048_576)


class DiscoverySpec(StrictModel):
    version: Literal[1] = 1
    mode: Literal["autonomous_discovery"] = "autonomous_discovery"
    project_id: str
    source_ref: str = Field(description="Source id or authorized commit reference")
    profile: str = Field(default="compose-pg-chromium", description="Certified discovery profile id")
    policy_ref: str = "synthetic-lab-default"
    actor_profiles: list[str] = Field(default_factory=list)
    allowed_capabilities: list[DiscoveryCapability] = Field(default_factory=lambda: [DiscoveryCapability.REST_CONTRACT])
    invariants: list[str] = Field(default_factory=list, description="invariant ids (latest approved version)")
    strategies: list[DiscoveryStrategy] = Field(default_factory=lambda: [DiscoveryStrategy.MODEL_BASED])
    budget: DiscoveryBudget = Field(default_factory=DiscoveryBudget)
    seed: int = 0
    allowed_routes: list[str] = Field(default_factory=list)
    allowed_operations: list[str] = Field(default_factory=list)
    app_spec_ref: str | None = None
    base_fixture_ref: str | None = None

    def spec_hash(self) -> str:
        return content_hash(self)


class ActorProfile(StrictModel):
    actor_id: str = Field(pattern=r"^[a-z][a-z0-9_\-]{0,31}$")
    role: str
    credential_ref: str = Field(description="Reference to a synthetic test credential, never the secret")
    allowed_actions: list[ActionKind] = Field(default_factory=list)
    allowed_operations: list[str] = Field(default_factory=list)


class ActionSpec(StrictModel):
    action_id: str
    actor_id: str
    kind: ActionKind
    target_handle: str = Field(description="Handle from the discovered/approved capability registry")
    inputs: dict[str, Any] = Field(default_factory=dict)
    input_ref: str | None = None
    preconditions: list[str] = Field(default_factory=list)
    timeout_ms: int = Field(default=10_000, ge=100, le=120_000)
    rationale: str | None = None


class Capability(StrictModel):
    """One entry of the capability registry built from OpenAPI / UI semantic tree / fixtures."""

    handle: str
    kind: Literal["rest_operation", "ui_route", "ui_control", "event", "store_view"]
    operation_id: str | None = None
    request: HttpRequestSpec | None = None
    route: str | None = None
    role_applicability: list[str] = Field(default_factory=list)
    produces: list[str] = Field(default_factory=list, description="resource types whose ids this creates")
    consumes: list[str] = Field(default_factory=list, description="resource types whose ids this needs")
    observed: bool = False
    input_schema: dict[str, Any] | None = None


class InvariantSpec(StrictModel):
    invariant_id: str = Field(pattern=r"^[a-z0-9][a-z0-9_\-]{0,63}$")
    version: int = Field(default=1, ge=1)
    provenance: InvariantProvenance
    review_status: InvariantReviewStatus = InvariantReviewStatus.PROPOSED
    scope: Literal["ui", "api", "store", "event"]
    description: str = ""
    observation_requests: dict[str, HttpRequestSpec] = Field(default_factory=dict)
    checks: list[Check] = Field(default_factory=list, description="API/UI checks over observations")
    store_predicates: list[ScopedPredicate] = Field(default_factory=list, description="read-only store checks")
    tolerance: float | None = None
    time_window_ms: int | None = None
    severity: Literal["low", "medium", "high", "critical"] = "medium"
    negative_control_recipe: str | None = None

    def supports_strict_verification(self) -> bool:
        """Only trusted approved contract/test or human-approved rules may support VERIFIED_DEFECT."""
        approved = self.review_status == InvariantReviewStatus.APPROVED
        return approved and self.provenance != InvariantProvenance.AI_PROPOSED


class StateSignature(StrictModel):
    state_hash: str
    route: str | None = None
    role: str | None = None
    controls: list[str] = Field(default_factory=list)
    app_state: dict[str, Any] = Field(default_factory=dict)


class TransitionRecord(StrictModel):
    from_state: str
    to_state: str
    action_kind: ActionKind
    action_handle: str
    actor_id: str
    observed: bool = True


class FindingSpec(StrictModel):
    finding_id: str
    campaign_id: str
    fingerprint: str
    invariant_id: str | None = None
    invariant_version: int | None = None
    status: FindingStatus
    expected: str
    actual: str
    first_episode_id: str | None = None
    occurrence_count: int = 1
    actions: list[ActionSpec] = Field(default_factory=list)
    seed: int | None = None
    case_id: str | None = None
    capsule_id: str | None = None
    duplicate_of: str | None = None
    confidence: Literal["strict", "statistical", "observation"] = "observation"
    evidence_refs: list[str] = Field(default_factory=list)
    first_seen_at: datetime | None = None
    last_seen_at: datetime | None = None


class CoverageMetric(StrictModel):
    metric_kind: Literal["states", "transitions", "actions", "roles", "routes", "endpoints", "branches", "lines"]
    numerator: int = Field(ge=0)
    denominator: int | None = Field(default=None, ge=0, description="None when the universe is unknown")
    source: Literal["semantic_runner", "openapi", "ui_tree", "instrumentation", "unknown"] = "semantic_runner"
    universe_version: str = "1"
    exclusions: list[str] = Field(default_factory=list)


class CoverageReport(StrictModel):
    campaign_id: str
    metrics: list[CoverageMetric] = Field(default_factory=list)
    unvisited: list[str] = Field(default_factory=list)
    unsupported: list[str] = Field(default_factory=list)
    notes: list[str] = Field(default_factory=lambda: ["DOM/HTTP coverage is not code coverage"])
