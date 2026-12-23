# SPDX-License-Identifier: Apache-2.0
"""Extended platform contracts (§19.4): AdapterProtocol v1 manifest, capability reports, multi-store
fixtures, dependency/event/device profiles and experiment results."""

from __future__ import annotations

import re
from typing import Any, Literal

from pydantic import Field, field_validator, model_validator

from bugclone_domain.enums import SupportLevel
from bugclone_domain.models.common import StrictModel, omit_empty, omit_none
from bugclone_domain.version import ADAPTER_PROTOCOL, COMPOSITE_BARRIER_SCHEMA, LOGICAL_ENTITY_MAP_SCHEMA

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


# ---------------------------------------------------------------------------- composite datasets (FP-06)
_STORE_ID = r"^[A-Za-z0-9][A-Za-z0-9_\-\.]{0,63}$"
_ENTITY_NAME = r"^[a-z][a-z0-9_]{0,63}$"
LOGICAL_IDENTITY_RE = re.compile(r"^[a-z][a-z0-9_]{0,63}:[A-Za-z0-9][A-Za-z0-9_\-\.]{0,127}$")
REDIS_KEY_FIELD = "$key"


class EntityBinding(StrictModel):
    """Where one logical entity lives in one datastore (FP-06)."""

    store_id: str = Field(pattern=_STORE_ID)
    locator: str = Field(
        min_length=1,
        max_length=256,
        description="Table ('schema.table' or 'table'), collection, or Redis key template with one '{id}'",
    )
    key_field: str = Field(
        min_length=1,
        max_length=128,
        description="Column or field holding the store-native synthetic id; '$key' for a Redis key template",
    )

    @model_validator(mode="after")
    def _redis_template(self) -> EntityBinding:
        if self.key_field == REDIS_KEY_FIELD and self.locator.count("{id}") != 1:
            raise ValueError("a '$key' binding needs a key template with exactly one '{id}' placeholder")
        return self


def _redis_template_parts(template: str) -> tuple[str, str]:
    if template.count("{id}") != 1:
        raise ValueError("a Redis key template needs exactly one '{id}' placeholder")
    prefix, suffix = template.split("{id}")
    return prefix, suffix


def _glob_escape(text: str) -> str:
    return "".join("\\" + c if c in "*?[]\\" else c for c in text)


def redis_key_glob(template: str) -> str:
    """``SCAN MATCH`` pattern of a Redis key template: glob characters escaped, ``{id}`` becomes ``*``."""
    prefix, suffix = _redis_template_parts(template)
    return _glob_escape(prefix) + "*" + _glob_escape(suffix)


def redis_key_id(template: str, key: str) -> str | None:
    """The store-native id a key holds under ``template`` (``None`` when the key does not fit it)."""
    prefix, suffix = _redis_template_parts(template)
    if len(key) <= len(prefix) + len(suffix) or not key.startswith(prefix) or not key.endswith(suffix):
        return None
    return key[len(prefix) : len(key) - len(suffix)]


class LogicalEntity(StrictModel):
    name: str = Field(pattern=_ENTITY_NAME)
    description: str = ""
    bindings: list[EntityBinding] = Field(min_length=1)

    @model_validator(mode="after")
    def _one_binding_per_store(self) -> LogicalEntity:
        stores = [b.store_id for b in self.bindings]
        if len(stores) != len(set(stores)):
            raise ValueError(f"entity {self.name!r} binds the same store twice")
        return self


class CrossStoreReference(StrictModel):
    """A field in one store holding the store-native id of an entity bound in another store."""

    store_id: str = Field(pattern=_STORE_ID)
    locator: str = Field(min_length=1, max_length=256)
    field: str = Field(min_length=1, max_length=128)
    target_entity: str = Field(pattern=_ENTITY_NAME)
    target_store_id: str = Field(pattern=_STORE_ID)
    nullable: bool = False


class LogicalEntityMap(StrictModel):
    """Shared logical entity map of a composite multi-store dataset (FP-06, Master §19.4)."""

    schema_version: Literal["bugclone.logical-entity-map.v1"] = LOGICAL_ENTITY_MAP_SCHEMA
    map_id: str = Field(pattern=_STORE_ID)
    stores: list[str] = Field(min_length=2, description="Store ids (StoreSpec.store_id) the map spans")
    entities: list[LogicalEntity] = Field(min_length=1)
    references: list[CrossStoreReference] = Field(default_factory=list)

    @model_validator(mode="after")
    def _closed(self) -> LogicalEntityMap:
        if len(self.stores) != len(set(self.stores)):
            raise ValueError("duplicate store ids in the logical entity map")
        names = [e.name for e in self.entities]
        if len(names) != len(set(names)):
            raise ValueError("duplicate entity names in the logical entity map")
        declared = set(self.stores)
        for entity in self.entities:
            unknown = sorted({b.store_id for b in entity.bindings} - declared)
            if unknown:
                raise ValueError(f"entity {entity.name!r} binds undeclared store(s): {', '.join(unknown)}")
        bound = {b.store_id for e in self.entities for b in e.bindings}
        unused = sorted(declared - bound)
        if unused:
            raise ValueError(f"store(s) without any entity binding: {', '.join(unused)}")
        for ref in self.references:
            if ref.store_id not in declared:
                raise ValueError(f"reference from undeclared store {ref.store_id!r}")
            if ref.store_id == ref.target_store_id:
                raise ValueError("a cross-store reference must point to another store")
            if self.binding(ref.target_entity, ref.target_store_id) is None:
                raise ValueError(
                    f"reference target {ref.target_entity!r} has no binding in store {ref.target_store_id!r}"
                )
        return self

    def entity(self, name: str) -> LogicalEntity | None:
        return next((e for e in self.entities if e.name == name), None)

    def binding(self, entity: str, store_id: str) -> EntityBinding | None:
        found = self.entity(entity)
        if found is None:
            return None
        return next((b for b in found.bindings if b.store_id == store_id), None)


class FixtureProvenance(StrictModel):
    """Where a composite fixture came from; only synthetic data is accepted (FP-06, Constitution)."""

    source: Literal["synthetic"] = "synthetic"
    generator: str = Field(min_length=1, max_length=128)
    generator_version: str = Field(min_length=1, max_length=64)
    seed: int = 0
    schema_hashes: dict[str, str] = Field(default_factory=dict, description="store id -> schema hash")


class StorePlan(StrictModel):
    store_id: str
    engine: str
    payload_ref: str = Field(description="Artifact id / relative path of store-specific fixture")
    format: Literal["sql", "json_documents", "redis_commands", "sqlite_file"]


class FixtureSet(StrictModel):
    fixture_set_id: str
    plans: list[StorePlan]
    identity_map: dict[str, dict[str, str]] = Field(
        default_factory=dict,
        description="logical identity '<entity>:<logical_id>' -> store id -> store-native synthetic id",
    )
    seed: int = 0
    reset_strategy: Literal["recreate", "truncate", "restore_snapshot"] = "recreate"
    verification_checks: list[str] = Field(default_factory=list)
    logical_entity_map_ref: str | None = Field(
        default=None, description="LogicalEntityMap.map_id of a composite dataset (added in 0.12)", exclude_if=omit_none
    )
    provenance: FixtureProvenance | None = Field(
        default=None, description="Synthetic provenance (added in 0.12)", exclude_if=omit_none
    )
    seed_versions: dict[str, str] = Field(
        default_factory=dict, description="store id -> seed/generator version (added in 0.12)", exclude_if=omit_empty
    )


ConsistencyCode = Literal[
    "missing_identity",
    "unmapped_record",
    "duplicate_identity",
    "dangling_reference",
    "reset_failed",
    "load_failed",
    "observe_failed",
    "application_started",
]


class ConsistencyFinding(StrictModel):
    """One violation found by the composite consistency check; samples hold synthetic ids only."""

    code: ConsistencyCode
    store_id: str
    entity: str | None = None
    locator: str | None = None
    field: str | None = None
    count: int = Field(default=1, ge=1)
    sample_ids: list[str] = Field(default_factory=list, max_length=5)
    error_type: str | None = Field(default=None, description="Exception class name; never its message")


class StoreLoadReceipt(StrictModel):
    store_id: str
    engine: str
    reset: bool = False
    loaded: bool = False
    records: int = Field(default=0, ge=0, description="Records observed under the map's bindings")


class CompositeBarrierReport(StrictModel):
    """Outcome of one composite restore behind the load barrier (FP-06, FT-04)."""

    schema_version: Literal["bugclone.composite-barrier.v1"] = COMPOSITE_BARRIER_SCHEMA
    fixture_set_id: str
    map_id: str
    generation: int = Field(ge=1)
    state: Literal["released", "failed"]
    barrier_digest: str = Field(description="sha256 of the canonical fixture set, map and store order")
    stores: list[StoreLoadReceipt] = Field(default_factory=list)
    findings: list[ConsistencyFinding] = Field(default_factory=list)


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


_BUILD_PATH = re.compile(r"^[A-Za-z0-9_][A-Za-z0-9_.\-]{0,127}(/[A-Za-z0-9_][A-Za-z0-9_.\-]{0,127}){0,15}$")


def _relative_build_path(value: str) -> str:
    if len(value) > 512 or not _BUILD_PATH.match(value) or any(part == ".." for part in value.split("/")):
        raise ValueError("build paths are relative POSIX paths without '..' (segments: letters, digits, '._-')")
    return value


class DeviceBuild(StrictModel):
    """An owner-provided build on the device host (FP-18..20, added in 0.14).

    Builds are not uploaded: they stay on the device worker under its build root and the plan pins them by
    content digest, so the approval covers exactly the bytes that are installed. The worker refuses a build
    whose digest differs before it starts a device."""

    path: str = Field(
        description="APK file, Electron app directory or iOS build products directory, relative to the build root"
    )
    sha256: str = Field(
        pattern=r"^sha256:[0-9a-f]{64}$", description="Content digest (bugclone_devices.target.build_digest)"
    )
    app_bundle: str | None = Field(
        default=None, description="iOS: the .app inside the products directory", exclude_if=omit_none
    )
    xctestrun: str | None = Field(
        default=None, description="iOS: the .xctestrun file inside the products directory", exclude_if=omit_none
    )

    @field_validator("path", "app_bundle", "xctestrun")
    @classmethod
    def _relative(cls, v: str | None) -> str | None:
        return None if v is None else _relative_build_path(v)


class DeviceTarget(StrictModel):
    """Where an approved oracle plan runs when the application is a native app (FP-18..20, added in 0.14).

    ``case_build`` is the build the report is about; ``control_build`` is the known-good build of the same
    app, executed once with the same oracle as the negative control (FR-25)."""

    profile: DeviceProfile
    case_build: DeviceBuild
    control_build: DeviceBuild
    driver: Literal["oracle_ui", "xcuitest"] = Field(
        default="oracle_ui",
        description="oracle_ui: the oracle's UI steps drive the device; xcuitest: the owner's XCUITest bundle runs "
        "and its observations feed the oracle's command checks (iOS)",
    )

    @model_validator(mode="after")
    def _driver_fits(self) -> DeviceTarget:
        if self.driver == "xcuitest":
            if self.profile.platform != "ios":
                raise ValueError("driver xcuitest is only available for iOS profiles")
            for name, build in (("case_build", self.case_build), ("control_build", self.control_build)):
                if not build.app_bundle or not build.xctestrun:
                    raise ValueError(f"{name}: an xcuitest build names its app_bundle and xctestrun")
        return self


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
