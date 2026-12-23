# SPDX-License-Identifier: Apache-2.0
"""TestPlan / OracleSpec DSL, ExecutionReceipt and OracleResult (§6.4, §6.5, §7.6).

The DSL is typed and closed: only registered action/check kinds exist, no human text is ever
executed as shell or SQL. ``SqlObservation.sql`` must be a single read-only SELECT (validated by
``bugclone_oracle.sqlguard`` before execution) and is executed only against the disposable
sandbox database.

Execution phases of a compiled oracle (see ``bugclone_oracle.compiler``):
  1. ``setup``   - actions whose observations feed ``preconditions``
  2. ``actions`` - the reproduction steps
  3. ``observe`` - actions whose observations feed ``expected``
Requests referenced by preconditions but missing from ``setup`` are auto-added to ``setup``;
requests referenced by ``expected`` and not executed in ``actions`` are auto-added to ``observe``.
ValueRefs resolve against the *latest* observation of a request inside the check's phase scope
(preconditions -> setup; expected -> actions + observe).
"""

from __future__ import annotations

import re
from datetime import datetime
from typing import Annotated, Any, Literal

from pydantic import Field, field_validator, model_validator

from bugclone_domain.canonical import content_hash
from bugclone_domain.enums import OracleOutcome, Verdict
from bugclone_domain.models.common import StrictModel, omit_empty, omit_none
from bugclone_domain.models.faults import DuplicateScenario, FailureScenario, FaultProfile
from bugclone_domain.models.platform import DeviceTarget
from bugclone_domain.version import ORACLE_RESULT_SCHEMA, ORACLE_SCHEMA, RECEIPT_SCHEMA

#: Fault proxies one oracle may declare (one per target service).
MAX_ORACLE_FAULT_PROXIES = 4
CompareOp = Literal["eq", "ne", "lt", "le", "gt", "ge", "contains", "not_contains", "matches"]
BrowserName = Literal["chromium", "firefox", "webkit"]
_JSONPATH_RE = re.compile(r"^\$(\.[A-Za-z_][A-Za-z0-9_\-]*|\[\d+\])*$")


def validate_jsonpath(path: str) -> str:
    """Supported JSONPath subset: ``$``, ``$.a.b``, ``$.items[0].qty``."""
    if not _JSONPATH_RE.match(path):
        raise ValueError(f"unsupported JSONPath {path!r}; allowed subset: $.field.sub[0]")
    return path


# ------------------------------------------------------------------------------- selectors & steps
class Selector(StrictModel):
    """Prefer role/testid (FR-23); text/css are fallbacks inside the approved viewport only."""

    role: str | None = None
    name: str | None = None
    testid: str | None = None
    text: str | None = None
    css: str | None = Field(default=None, max_length=200)
    nth: int | None = Field(default=None, ge=0)

    @model_validator(mode="after")
    def _at_least_one(self) -> Selector:
        if not any([self.role, self.testid, self.text, self.css]):
            raise ValueError("selector needs role, testid, text or css")
        return self


class UiStep(StrictModel):
    action: Literal[
        "goto",
        "click",
        "fill",
        "select",
        "press",
        "check",
        "expect_visible",
        "expect_text",
        "screenshot",
        "wait_for",
    ]
    target: Selector | None = None
    url: str | None = Field(default=None, description="Path relative to the UI service, e.g. /orders/1")
    value: str | None = Field(default=None, max_length=2000)
    timeout_ms: int = Field(default=10_000, ge=100, le=120_000)

    @field_validator("url")
    @classmethod
    def _relative_only(cls, v: str | None) -> str | None:
        if v is not None and (not v.startswith("/") or v.startswith("//")):
            raise ValueError("ui urls must be service-relative paths starting with '/' (no external navigation)")
        return v


# ------------------------------------------------------------------------------- requests & commands
class HttpRequestSpec(StrictModel):
    method: Literal["GET", "POST", "PUT", "PATCH", "DELETE", "HEAD"] = "GET"
    service: str = "api"
    path: str = Field(description="Service-relative path, may contain {var} placeholders")
    operation_id: str | None = None
    query: dict[str, str] = Field(default_factory=dict)
    headers: dict[str, str] = Field(default_factory=dict)
    body: Any | None = None
    body_ref: str | None = None
    actor: str | None = Field(default=None, description="Synthetic account id; credential injected at runtime")
    timeout_ms: int = Field(default=10_000, ge=100, le=120_000)

    @field_validator("path")
    @classmethod
    def _service_relative(cls, v: str) -> str:
        if not v.startswith("/") or v.startswith("//") or "://" in v:
            raise ValueError("request path must be service-relative (starting with '/')")
        return v

    @field_validator("headers")
    @classmethod
    def _no_credentials(cls, v: dict[str, str]) -> dict[str, str]:
        forbidden = {"authorization", "cookie", "proxy-authorization", "x-api-key"}
        bad = [k for k in v if k.lower() in forbidden]
        if bad:
            raise ValueError(f"credential headers are injected at runtime and may not be declared: {bad}")
        return v


class SqlObservation(StrictModel):
    service: str = "db"
    sql: str = Field(max_length=4000)
    params: dict[str, Any] = Field(default_factory=dict)
    max_rows: int = Field(default=200, ge=1, le=10_000)


class ApprovedCommand(StrictModel):
    """Generic command oracle (§6.4): approved argv, timeout, cwd relative to checkout, JSON result."""

    command_id: str
    argv: list[str] = Field(min_length=1)
    service: str = Field(description="Container in which the command runs")
    cwd_relative: str = "."
    timeout_ms: int = Field(default=60_000, ge=100, le=1_800_000)
    expects_json: bool = False

    @field_validator("cwd_relative")
    @classmethod
    def _relative(cls, v: str) -> str:
        if v.startswith("/") or ".." in v.replace("\\", "/").split("/"):
            raise ValueError("cwd must be relative to the checkout without '..'")
        return v


# ------------------------------------------------------------------------------- actions
class HttpAction(StrictModel):
    kind: Literal["http"] = "http"
    request: str
    save_as: str | None = Field(default=None, description="Variable name storing the JSON response")


class UiAction(StrictModel):
    kind: Literal["ui"] = "ui"
    service: str = "web"
    browser: BrowserName = "chromium"
    viewport: tuple[int, int] = (1280, 800)
    actor: str | None = None
    steps: list[UiStep] = Field(min_length=1)


class CommandAction(StrictModel):
    kind: Literal["command"] = "command"
    command: str


class SqlObserveAction(StrictModel):
    kind: Literal["sql_observe"] = "sql_observe"
    observation: str


class WaitAction(StrictModel):
    kind: Literal["wait"] = "wait"
    ms: int = Field(ge=1, le=30_000)


class EventAction(StrictModel):
    kind: Literal["event"] = "event"
    event_plan_ref: str


Action = Annotated[
    HttpAction | UiAction | CommandAction | SqlObserveAction | WaitAction | EventAction,
    Field(discriminator="kind"),
]


# ------------------------------------------------------------------------------- value refs & checks
class ValueRef(StrictModel):
    """Addressable safe value source. Shorthand strings are accepted by :func:`parse_value_ref`."""

    source: Literal["response", "status", "sql", "ui", "command", "var", "literal"]
    ref: str | None = None
    path: str | None = None
    value: Any | None = None

    @field_validator("path")
    @classmethod
    def _path(cls, v: str | None) -> str | None:
        return validate_jsonpath(v) if v is not None else v


def parse_value_ref(value: Any) -> Any:
    """Accept ``"response.get_order.$.shipped"`` / ``"response.get_order.shipped"`` / literals."""
    if isinstance(value, ValueRef) or isinstance(value, dict):
        return value
    if isinstance(value, str):
        m = re.match(r"^(response|sql|command|var)\.([A-Za-z_][A-Za-z0-9_\-]*)(?:\.(.+))?$", value)
        if m:
            source, ref, rest = m.groups()
            path = None
            if rest:
                path = rest if rest.startswith("$") else "$." + rest
            return {"source": source, "ref": ref, "path": path}
        m = re.match(r"^status\.([A-Za-z_][A-Za-z0-9_\-]*)$", value)
        if m:
            return {"source": "status", "ref": m.group(1)}
    return {"source": "literal", "value": value}


class _CheckBase(StrictModel):
    id: str | None = Field(default=None, description="Stable rule id; compiler assigns rule-N when absent")
    description: str | None = None


class HttpStatusCheck(_CheckBase):
    kind: Literal["http_status"] = "http_status"
    request: str
    equals: int | None = None
    one_of: list[int] | None = None


class JsonFieldCheck(_CheckBase):
    kind: Literal["json_field"] = "json_field"
    request: str
    path: str
    equals: Any | None = None
    exists: bool | None = None

    @field_validator("path")
    @classmethod
    def _path(cls, v: str) -> str:
        return validate_jsonpath(v)


class CompareCheck(_CheckBase):
    kind: Literal["compare"] = "compare"
    left: ValueRef
    operator: CompareOp
    right: ValueRef

    # The published schema documents the shorthand forms ``parse_value_ref`` accepts (GAP-01): a value
    # reference object, a ``response.<id>.<path>`` / ``sql.<id>`` / ``status.<id>`` string or a literal.
    @field_validator("left", "right", mode="before", json_schema_input_type=ValueRef | str | int | float | bool | None)
    @classmethod
    def _shorthand(cls, v: Any) -> Any:
        return parse_value_ref(v)


class UiVisibleCheck(_CheckBase):
    kind: Literal["ui_visible"] = "ui_visible"
    target: Selector
    visible: bool = True


class UiTextCheck(_CheckBase):
    kind: Literal["ui_text"] = "ui_text"
    target: Selector
    equals: str | None = None
    contains: str | None = None
    regex: str | None = Field(default=None, max_length=200)


class SqlValueCheck(_CheckBase):
    kind: Literal["sql_value"] = "sql_value"
    observation: str
    path: str = "$[0]"
    operator: CompareOp = "eq"
    value: Any | None = None


class CommandExitCheck(_CheckBase):
    kind: Literal["command_exit"] = "command_exit"
    command: str
    equals: int = 0


class CommandJsonCheck(_CheckBase):
    kind: Literal["command_json"] = "command_json"
    command: str
    path: str
    operator: CompareOp = "eq"
    value: Any | None = None


class NoMarkerCheck(_CheckBase):
    """Asserts a marker (e.g. an exception class name) does NOT appear in logs / response text."""

    kind: Literal["no_marker"] = "no_marker"
    marker: str = Field(min_length=1, max_length=200)
    source: Literal["logs", "response"] = "logs"
    service: str | None = None
    request: str | None = None


Check = Annotated[
    HttpStatusCheck
    | JsonFieldCheck
    | CompareCheck
    | UiVisibleCheck
    | UiTextCheck
    | SqlValueCheck
    | CommandExitCheck
    | CommandJsonCheck
    | NoMarkerCheck,
    Field(discriminator="kind"),
]


# ------------------------------------------------------------------------------- oracle spec
class ReferenceFailure(StrictModel):
    category: Literal[
        "invariant_violation",
        "http_error",
        "exception",
        "ui_state",
        "visual",
        "command_failure",
        "event_order",
        "contract_violation",
    ]
    predicate: str = Field(max_length=500)
    stable_markers: list[str] = Field(default_factory=list)
    operation_id: str | None = None
    http_status: int | None = None
    error_code: str | None = None
    failed_check_ids: list[str] = Field(default_factory=list)


class MatchPolicy(StrictModel):
    require_preconditions: bool = True
    require_same_predicate: bool = True
    require_no_infra_failure: bool = True
    require_same_operation: bool = True
    require_stable_markers: bool = True


class NegativeControl(StrictModel):
    fixture_ref: str = Field(description="'generated:negative' or an artifact id of a known-good fixture")
    expected_outcome: Literal["pass"] = "pass"
    description: str | None = None


class Normalization(StrictModel):
    dynamic_fields: list[str] = Field(default_factory=list, description="JSONPaths whose values are volatile")
    patterns: list[Literal["uuid", "timestamp", "integer_id", "hex_id"]] = Field(default_factory=list)


class OracleSpec(StrictModel):
    schema_version: Literal["bugclone.oracle.v1"] = ORACLE_SCHEMA
    oracle_id: str = Field(pattern=r"^[a-z0-9][a-z0-9_\-]{0,63}$")
    description: str | None = None
    requests: dict[str, HttpRequestSpec] = Field(default_factory=dict)
    sql_observations: dict[str, SqlObservation] = Field(default_factory=dict)
    commands: dict[str, ApprovedCommand] = Field(default_factory=dict)
    variables: dict[str, Any] = Field(default_factory=dict, description="Values for {var} path placeholders")
    setup: list[Action] = Field(default_factory=list)
    preconditions: list[Check] = Field(default_factory=list)
    actions: list[Action] = Field(default_factory=list)
    observe: list[Action] = Field(default_factory=list)
    expected: list[Check] = Field(min_length=1)
    reference_failure: ReferenceFailure
    match: MatchPolicy = Field(default_factory=MatchPolicy)
    negative_control: NegativeControl | None = None
    repetitions: int = Field(default=3, ge=1, le=10)
    normalization: Normalization = Field(default_factory=Normalization)
    symptom_only: bool = Field(
        default=False, description="Explicit human decision that only a visible symptom is checked"
    )
    fault_proxies: list[FaultProfile] = Field(
        default_factory=list,
        description=(
            "Approved FP-14 fault proxies the runner places in front of these sandbox services for every "
            "evaluation of this oracle: reproduction attempts, negative control, offline replay and fix "
            f"verification (at most {MAX_ORACLE_FAULT_PROXIES}, one per service). They are part of the approved "
            "plan; each evaluation starts a new proxy attempt, and the proxy decisions are recorded as "
            "bugclone.fault-events.v1 evidence. Omitted from the wire while empty."
        ),
        exclude_if=omit_empty,
    )

    @field_validator("fault_proxies")
    @classmethod
    def _fault_proxies(cls, value: list[FaultProfile]) -> list[FaultProfile]:
        # Bounds are checked here rather than as maxItems so generated TypeScript stays a plain array.
        if len(value) > MAX_ORACLE_FAULT_PROXIES:
            raise ValueError(f"an oracle declares at most {MAX_ORACLE_FAULT_PROXIES} fault proxies")
        targets = [p.target_service for p in value]
        if len(set(targets)) != len(targets):
            raise ValueError("an oracle declares one fault proxy per target service")
        for p_index, profile in enumerate(value):
            for s_index, scenario in enumerate(profile.scenarios):
                if isinstance(scenario, FailureScenario | DuplicateScenario) and scenario.rate == 0:
                    raise ValueError(
                        f"fault_proxies[{p_index}].scenarios[{s_index}]: a {scenario.kind} scenario with rate 0 "
                        "never applies"
                    )
        return value

    def spec_hash(self) -> str:
        return content_hash(self)


class FixtureStrategy(StrictModel):
    data_mode: str = "synthetic_only"
    root_tables: list[str] = Field(default_factory=list)
    predicates: list[dict[str, Any]] = Field(
        default_factory=list, description="ScopedPredicate objects (bugclone_domain.models.dataset)"
    )
    targets: list[dict[str, Any]] = Field(default_factory=list)
    reference_dataset_artifact_id: str | None = None
    sensitive_columns: list[str] = Field(default_factory=list)


class PlanProvenance(StrictModel):
    planner: Literal["deterministic", "llm", "human", "template", "discovery"] = "deterministic"
    provider: str | None = None
    model: str | None = None
    prompt_version: str | None = None


class TestPlan(StrictModel):
    __test__ = False  # not a pytest class

    plan_id: str
    case_id: str
    oracle: OracleSpec
    app_spec_hash: str | None = None
    fixture_strategy: FixtureStrategy = Field(default_factory=FixtureStrategy)
    missing_inputs: list[str] = Field(default_factory=list)
    hypothesis_ids: list[str] = Field(default_factory=list)
    provenance: PlanProvenance = Field(default_factory=PlanProvenance)
    device: DeviceTarget | None = Field(
        default=None,
        description="Native app target: device profile, pinned case and control builds (FP-18..20; added in 0.14)",
        exclude_if=omit_none,
    )

    def spec_hash(self) -> str:
        return content_hash(self)


class ApprovedTestPlan(StrictModel):
    __test__ = False

    plan: TestPlan
    approval_id: str | None = None
    scope_hash: str


# ------------------------------------------------------------------------------- execution receipt
class HttpObservation(StrictModel):
    phase: Literal["setup", "actions", "observe"]
    request: str
    method: str
    path: str
    operation_id: str | None = None
    status: int | None = None
    headers: dict[str, str] = Field(default_factory=dict)
    json_body: Any | None = None
    text_excerpt: str | None = None
    duration_ms: int = 0
    error: str | None = Field(default=None, description="connection_refused | timeout | dns | policy_denied | ...")


class UiObservation(StrictModel):
    """One executed UI step (browser runner, guide §6).

    Added in 0.9 (serialized only when set): ``value`` - the value the step observed in a form control
    (``fill``/``select``/``check``; password fields are reported as ``[masked]``, bounded like ``text``);
    ``count`` - how many elements matched the step's target (``wait_for`` and expectation steps);
    ``selector`` - the step's target selector as planned, so oracle UI checks can be matched to the
    observation of the step that targeted the same element.
    """

    phase: Literal["setup", "actions", "observe"]
    action_index: int
    step_index: int
    action: str
    ok: bool
    error: str | None = None
    text: str | None = None
    visible: bool | None = None
    url: str | None = None
    screenshot_ref: str | None = None
    browser: str | None = None
    value: str | None = Field(default=None, exclude_if=omit_none)
    count: int | None = Field(default=None, ge=0, exclude_if=omit_none)
    selector: Selector | None = Field(default=None, exclude_if=omit_none)


class SqlObservationResult(StrictModel):
    phase: Literal["setup", "actions", "observe"]
    name: str
    rows: list[dict[str, Any]] = Field(default_factory=list)
    truncated: bool = False
    error: str | None = None


class CommandObservation(StrictModel):
    phase: Literal["setup", "actions", "observe"]
    command: str
    exit_code: int | None = None
    stdout_excerpt: str = ""
    stderr_excerpt: str = ""
    json_body: Any | None = None
    timed_out: bool = False


class InfraStatus(StrictModel):
    target_healthy: bool = True
    runner_ok: bool = True
    timed_out: bool = False
    cancelled: bool = False
    policy_denied: bool = False
    browser_available: bool | None = None
    errors: list[str] = Field(default_factory=list)
    blocked_egress_attempts: int = 0


class ExecutionReceipt(StrictModel):
    """Bounded sandbox output. Untrusted until validated by the collector."""

    schema_version: Literal["bugclone.execution-receipt.v1"] = RECEIPT_SCHEMA
    receipt_id: str
    run_id: str
    runtime_id: str
    candidate_hash: str | None = None
    started_at: datetime
    finished_at: datetime
    infra: InfraStatus = Field(default_factory=InfraStatus)
    http: list[HttpObservation] = Field(default_factory=list)
    ui: list[UiObservation] = Field(default_factory=list)
    sql: list[SqlObservationResult] = Field(default_factory=list)
    commands: list[CommandObservation] = Field(default_factory=list)
    variables: dict[str, Any] = Field(default_factory=dict)
    logs_excerpt: dict[str, str] = Field(default_factory=dict)
    reached_actions: int = 0
    total_actions: int = 0
    truncated: bool = False
    evidence_refs: list[str] = Field(default_factory=list)


# ------------------------------------------------------------------------------- signatures & results
class FailureSignature(StrictModel):
    kind: str
    operation_id: str | None = None
    stable_markers: list[str] = Field(default_factory=list)
    failed_check_ids: list[str] = Field(default_factory=list)
    http_status: int | None = None
    predicate: str | None = None
    error_code: str | None = None

    def normalized(self) -> FailureSignature:
        return self.model_copy(
            update={
                "stable_markers": sorted(set(self.stable_markers)),
                "failed_check_ids": sorted(set(self.failed_check_ids)),
            }
        )

    def signature_id(self) -> str:
        return content_hash(self.normalized())


class ReferenceSignature(StrictModel):
    signature: FailureSignature
    signature_id: str
    provenance: Literal["baseline", "discovery_episode", "declared", "capsule"]
    source_run_id: str | None = None
    source_candidate_hash: str | None = None
    recorded_at: datetime


class AssertionResult(StrictModel):
    id: str
    phase: Literal["precondition", "expected"]
    passed: bool
    expected: Any | None = None
    actual: Any | None = None
    message: str = ""
    evidence_id: str | None = None


class OracleResult(StrictModel):
    schema_version: Literal["bugclone.oracle-result.v1"] = ORACLE_RESULT_SCHEMA
    run_id: str
    candidate_hash: str | None = None
    run_index: int = Field(default=1, ge=0)
    outcome: OracleOutcome
    reference_signature_id: str | None = None
    observed_signature: FailureSignature | None = None
    preconditions_pass: bool = False
    infrastructure_ok: bool = True
    assertions: list[AssertionResult] = Field(default_factory=list)
    duration_ms: int = 0
    evidence_refs: list[str] = Field(default_factory=list)
    normalization_applied: list[str] = Field(default_factory=list)
    notes: list[str] = Field(default_factory=list)
    is_negative_control: bool = False


class VerificationSummary(StrictModel):
    matched_replays: int = 0
    total_replays: int = 0
    negative_control: Literal["PASS", "FAIL", "NOT_RUN"] = "NOT_RUN"
    outcomes: list[OracleOutcome] = Field(default_factory=list)
    verdict: Verdict = Verdict.NOT_EVALUATED
    reasons: list[str] = Field(default_factory=list)
    match_rate: float | None = None
