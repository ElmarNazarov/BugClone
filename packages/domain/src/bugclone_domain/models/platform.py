# SPDX-License-Identifier: Apache-2.0
"""Extended platform contracts (§19.4): AdapterProtocol v1 manifest, capability reports, multi-store
fixtures, dependency/event/device profiles and experiment results."""

from __future__ import annotations

from typing import Any, Literal

from pydantic import Field, field_validator, model_validator

from bugclone_domain.enums import SupportLevel
from bugclone_domain.models.common import StrictModel, omit_empty, omit_none
from bugclone_domain.version import ADAPTER_PROTOCOL

AdapterKind = Literal[
    "app", "runtime", "datastore", "browser", "dependency", "device", "llm", "oracle", "integration", "test"
]


class AdapterManifest(StrictModel):
    protocol_version: Literal["bugclone.adapter.v1"] = ADAPTER_PROTOCOL
    kind: AdapterKind
    name: str = Field(pattern=r"^[a-z0-9][a-z0-9_\-\.]{0,63}$")
    version: str
    description: str = ""
    required_host: list[str] = Field(default_factory=list, description="e.g. docker, linux, macos, android-sdk")
    supported_features: list[str] = Field(default_factory=list)
    unsupported_features: list[str] = Field(default_factory=list)
    experimental_features: list[str] = Field(default_factory=list)
    input_schema_ids: list[str] = Field(default_factory=list)
    output_schema_ids: list[str] = Field(default_factory=list)
    required_capabilities: list[str] = Field(default_factory=list)
    resource_estimates: dict[str, Any] = Field(default_factory=dict)
    compatibility: dict[str, str] = Field(default_factory=lambda: {"bugclone": ">=0.9,<2"})
    tested_versions: dict[str, str] = Field(default_factory=dict)
    license_spdx: str = "Apache-2.0"
    digest: str | None = None
    trusted: bool = False


class CapabilityReport(StrictModel):
    component: str
    level: SupportLevel
    detail: str = ""
    remediation: str | None = None
    version: str | None = None


class LifecycleError(StrictModel):
    """Typed adapter lifecycle error (FP-01)."""

    code: Literal[
        "permission_denied",
        "timeout",
        "cancelled",
        "schema_mismatch",
        "partial_prepare",
        "missing_dependency",
        "corrupt_artifact",
        "unsupported",
        "incompatible_version",
    ]
    message: str
    remediation: str | None = None


class StoreSpec(StrictModel):
    store_id: str
    engine: Literal["postgresql", "mysql", "sqlite", "mongodb", "redis"]
    endpoint_ref: str = Field(description="Sandbox service name, never a real endpoint secret")
    schema_hash: str | None = None
    adapter_ref: str
    constraints_profile: str = "default"
    synthetic_seed: int = 0
    logical_entity_map_ref: str | None = None


class StorePlan(StrictModel):
    store_id: str
    engine: str
    payload_ref: str = Field(description="Artifact id / relative path of store-specific fixture")
    format: Literal["sql", "json_documents", "redis_commands", "sqlite_file"]


class FixtureSet(StrictModel):
    fixture_set_id: str
    plans: list[StorePlan]
    identity_map: dict[str, dict[str, str]] = Field(
        default_factory=dict, description="logical entity -> store -> synthetic id"
    )
    seed: int = 0
    reset_strategy: Literal["recreate", "truncate", "restore_snapshot"] = "recreate"
    verification_checks: list[str] = Field(default_factory=list)


class DependencySpec(StrictModel):
    dependency_id: str
    protocol: Literal["http", "websocket", "amqp", "kafka", "redis", "smtp", "payment_stub"]
    adapter_ref: str
    mock_rule_refs: list[str] = Field(default_factory=list)
    egress_allowlist: list[str] = Field(default_factory=list)
    clock_profile: Literal["real", "frozen", "offset"] = "real"
    required_test_network: bool = True


class HttpStubRule(StrictModel):
    """Stateful HTTP virtualization rule (FP-10)."""

    rule_id: str
    method: str
    path: str
    body_matcher: dict[str, Any] | None = None
    state_in: str | None = None
    state_out: str | None = None
    response_status: int = 200
    response_body: Any | None = None
    delay_ms: int = Field(default=0, ge=0, le=60_000)
    fault: Literal["none", "timeout", "rate_limit", "error", "reset"] = "none"
    times: int | None = Field(default=None, ge=1)


class EventStep(StrictModel):
    step_id: str
    action: Literal["publish", "expect", "redeliver", "delay", "drop", "reorder", "restart_consumer"]
    channel: str
    key: str | None = None
    correlation_token: str | None = None
    payload_ref: str | None = None
    payload: Any | None = None
    timeout_ms: int = Field(default=5000, ge=1, le=300_000)


class EventPlan(StrictModel):
    plan_id: str
    dependency_id: str
    steps: list[EventStep]
    expected_partial_order: list[tuple[str, str]] = Field(default_factory=list)
    retry_conditions: list[str] = Field(default_factory=list)
    budget_ms: int = Field(default=60_000, ge=100)


class HttpEventTransport(StrictModel):
    """Event steps delivered over HTTP to a sandbox service (webhook-style dependency).

    ``{channel}`` in the paths is replaced by the step's channel. ``observe_path`` is polled for
    ``expect`` steps; ``None`` means the transport can only publish.
    """

    kind: Literal["http"] = "http"
    service: str
    publish_path: str = "/events/{channel}"
    observe_path: str | None = "/events/{channel}"
    method: Literal["POST", "PUT"] = "POST"

    @field_validator("publish_path", "observe_path")
    @classmethod
    def _service_relative(cls, v: str | None) -> str | None:
        if v is not None and (not v.startswith("/") or v.startswith("//") or "://" in v):
            raise ValueError("event transport paths must be service-relative (starting with '/')")
        return v


class EventPlanBinding(StrictModel):
    """An approved EventPlan bound to the transport that delivers it inside one sandbox (FP-11, FP-12)."""

    plan: EventPlan
    protocol: str = Field(default="http", description="DependencySpec.protocol of the dependency")
    transport: HttpEventTransport | None = None


class DeviceProfile(StrictModel):
    profile_id: str
    platform: Literal["android", "ios", "electron"]
    os_version: str
    image_ref: str | None = None
    prerequisites: list[str] = Field(default_factory=list)
    architecture: str = "x86_64"
    app_identifier: str
    build_recipe: list[str] = Field(default_factory=list)
    locale: str = "en-US"
    timezone: str = "UTC"
    viewport: tuple[int, int] | None = None
    automation_driver: Literal["uiautomator2", "xcuitest", "playwright-electron", "appium"]
    reset_policy: Literal["fresh_snapshot", "reinstall", "wipe_data"] = "fresh_snapshot"


class AttemptSummary(StrictModel):
    attempt: int
    seed: int | None = None
    outcome: str
    duration_ms: int = 0
    evidence_refs: list[str] = Field(default_factory=list)
    parameters: dict[str, Any] = Field(default_factory=dict)


#: Experiment kinds (FP-07, FP-14, FP-15, BD-13). ``version_variant`` was added in 0.11.
ExperimentKind = Literal[
    "flaky_repeat",
    "fault_injection",
    "cross_browser",
    "event_order",
    "fix_compare",
    "differential",
    "version_variant",
]


class ExperimentVariantResult(StrictModel):
    """One arm of a comparative experiment (added in 0.11): a browser engine (``cross_browser``), a source
    revision (``differential``) or a dependency/runtime variant (``version_variant``), plus the
    ``baseline`` arm. ``strict_verdict`` comes only from the verification gate
    (``bugclone_oracle.aggregate_verification``) for this arm; the counts are the statistical view next to
    it. A bug may be specific to one arm (FP-07): arms are judged separately, never pooled.
    """

    name: str = Field(min_length=1, max_length=200, description="baseline, a browser, a revision or a variant")
    kind: Literal["baseline", "browser", "revision", "variant"] = "baseline"
    ref: str | None = Field(default=None, max_length=300, description="Revision ref or variant spec of this arm")
    run_ids: list[str] = Field(default_factory=list)
    match_count: int = Field(default=0, ge=0)
    sample_count: int = Field(default=0, ge=0)
    strict_verdict: str = Field(default="NOT_EVALUATED", description="Verdict value of the gate for this arm")
    negative_control: Literal["PASS", "FAIL", "NOT_RUN"] = "NOT_RUN"
    confidence_interval: tuple[float, float] | None = None
    profile_fingerprint: str | None = Field(default=None, description="Exact browser/runtime profile of the arm")
    blocked_reasons: list[str] = Field(default_factory=list)

    @model_validator(mode="after")
    def _counts(self) -> ExperimentVariantResult:
        if self.match_count > self.sample_count:
            raise ValueError("match_count cannot exceed sample_count")
        return self


class ExperimentResult(StrictModel):
    """Result of an experiment (§19.4). Added in 0.11 (serialized only when set): ``variants`` - per-arm
    results of comparative kinds; ``fault_events_artifact_id`` - the ``bugclone.fault-events.v1`` JSON
    artifact of a fault-injection experiment."""

    experiment_id: str
    case_id: str
    run_ids: list[str] = Field(default_factory=list)
    kind: ExperimentKind
    profile_fingerprint: str
    strict_verdict: str
    attempts: list[AttemptSummary] = Field(default_factory=list)
    match_count: int = 0
    sample_count: int = 0
    confidence_interval: tuple[float, float] | None = None
    parameters: dict[str, Any] = Field(default_factory=dict)
    blocked_reasons: list[str] = Field(default_factory=list)
    cost: dict[str, Any] = Field(default_factory=dict)
    variants: list[ExperimentVariantResult] = Field(
        default_factory=list, description="Per-arm results (added in 0.11)", exclude_if=omit_empty
    )
    fault_events_artifact_id: str | None = Field(
        default=None, description="bugclone.fault-events.v1 artifact (added in 0.11)", exclude_if=omit_none
    )
