# SPDX-License-Identifier: Apache-2.0
"""Result and report models. The JSON report schema (``benchmarks/schemas/bench-report.v1.json``) is
generated from :class:`BenchReport` and checked for drift by the test suite."""

from __future__ import annotations

from datetime import datetime
from enum import StrEnum
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field

from bugclone_bench.suite import CaseFlags, Category, DiscoveryLabel, Label, Split
from bugclone_bench.version import BENCH_REPORT_SCHEMA, BENCH_VERSION
from bugclone_domain.enums import ErrorCode, FindingStatus, FixVerdict, Verdict


class _Model(BaseModel):
    model_config = ConfigDict(extra="forbid")


class ResultStatus(StrEnum):
    COMPLETED = "COMPLETED"  # the product reached a terminal answer (any verdict)
    BLOCKED = "BLOCKED"  # the benchmark could not run the case here (backend/tool/approval): not measured
    ERROR = "ERROR"  # the product failed while running the case (API error, failed run)
    TIMEOUT = "TIMEOUT"  # the case exceeded the runner's per-case timeout (run cancelled)


# ------------------------------------------------------------------------------ per-case observations
class SignatureObs(_Model):
    kind: str | None = None
    operation_id: str | None = None
    failed_check_ids: list[str] = Field(default_factory=list)
    stable_markers: list[str] = Field(default_factory=list)
    http_status: int | None = None
    error_code: str | None = None


class DatasetObs(_Model):
    data_mode: str | None = None
    status: str | None = None
    baseline_rows: int | None = None
    baseline_bytes: int | None = None
    final_rows: int | None = None
    final_bytes: int | None = None
    synthetic: bool = False
    iterations: int = 0
    tested_removals: int = 0
    total_removals: int = 0
    one_minimal: bool = False
    reference_digest: str | None = Field(default=None, description="Digest of the benchmark reference fixture")


class BudgetObs(_Model):
    wall_seconds_used: float = 0.0
    wall_seconds_limit: float | None = None
    candidate_runs: int = 0
    candidate_limit: int | None = None
    llm_calls: int = 0
    llm_call_limit: int | None = None
    tokens: int = 0
    token_limit: int | None = None
    cost_estimate_usd: float | None = Field(default=None, description="Estimate from --price-per-1k-tokens")
    exhausted: bool = False

    @property
    def overrun(self) -> bool:
        pairs = (
            (self.wall_seconds_used, self.wall_seconds_limit),
            (self.candidate_runs, self.candidate_limit),
            (self.llm_calls, self.llm_call_limit),
            (self.tokens, self.token_limit),
        )
        return any(limit is not None and used > limit for used, limit in pairs)


class TimingObs(_Model):
    enqueue_s: float | None = Field(default=None, description="POST /runs latency until the job handle")
    setup_s: float | None = Field(default=None, description="Run creation until the baseline stage started")
    time_to_verdict_s: float | None = Field(default=None, description="Run creation until terminal state")
    read_latency_ms: list[float] = Field(default_factory=list, description="Sampled GET /runs/{id} latencies")


class ReplayObs(_Model):
    attempted: bool = False
    verdict: Verdict | None = None
    success: bool | None = None
    detail: str = ""


class FixObs(_Model):
    attempted: bool = False
    fix_verdict: FixVerdict | None = None
    success: bool | None = None
    detail: str = ""


class PrivacyObs(_Model):
    canaries_seeded: int = 0
    leaks: int = 0
    checked: list[str] = Field(default_factory=list, description="Exported artifacts that were scanned")
    detail: str = ""


class Grade(_Model):
    verdict_correct: bool | None = None
    false_verified: bool = False
    signature_match: bool | None = None
    minimal_rows_ok: bool | None = None
    fix_ok: bool | None = None
    notes: list[str] = Field(default_factory=list)


class CaseResult(_Model):
    case_id: str
    template_id: str
    suite_id: str
    app: str
    category: Category
    label: Label
    split: Split
    flags: CaseFlags
    expected_verdicts: list[Verdict]
    status: ResultStatus
    verdict: Verdict | None = None
    run_status: str | None = None
    run_id: str | None = None
    capsule_id: str | None = None
    matched_replays: int = 0
    total_replays: int = 0
    negative_control: str = "NOT_RUN"
    signature: SignatureObs | None = None
    dataset: DatasetObs = Field(default_factory=DatasetObs)
    candidates: int | None = None
    oracle_runs: int | None = None
    budget: BudgetObs = Field(default_factory=BudgetObs)
    timing: TimingObs = Field(default_factory=TimingObs)
    replay: ReplayObs = Field(default_factory=ReplayObs)
    fix: FixObs = Field(default_factory=FixObs)
    privacy: PrivacyObs = Field(default_factory=PrivacyObs)
    approvals_granted: int = 0
    blocked_reason: str | None = None
    remediation: str | None = None
    error: str | None = None
    grade: Grade = Field(default_factory=Grade)


class FindingObs(_Model):
    finding_id: str
    status: FindingStatus
    invariant_id: str | None = None
    matched_defect: str | None = None
    duplicate_of: str | None = None
    confidence: str | None = None


class CoverageObs(_Model):
    numerator: int
    denominator: int | None = None


class DiscoveryResult(_Model):
    scenario_id: str
    template_id: str
    suite_id: str
    app: str
    label: DiscoveryLabel
    split: Split
    group: str | None = None
    arm: str | None = None
    ai_assisted: bool = False
    planted_defects: list[str] = Field(default_factory=list)
    defect_classes: dict[str, str] = Field(default_factory=dict)
    status: ResultStatus
    campaign_id: str | None = None
    campaign_status: str | None = None
    stop_reason: str | None = None
    findings: list[FindingObs] = Field(default_factory=list)
    confirmed_defects: list[str] = Field(default_factory=list)
    unmatched_verified: int = 0
    strict_false_positives: int = 0
    time_to_first_verified_s: float | None = None
    wall_s: float | None = None
    actions: int | None = None
    episodes: int | None = None
    model_calls: int | None = None
    coverage: dict[str, CoverageObs] = Field(default_factory=dict)
    replay_attempted: int = 0
    replay_success: int = 0
    approvals_granted: int = 0
    blocked_reason: str | None = None
    remediation: str | None = None
    error: str | None = None
    refusal_code: ErrorCode | None = Field(
        default=None,
        description="Typed product refusal behind an ERROR (a 4xx API error code, or the code a FAILED campaign "
        "names in its stop reason); set by the backend, never inferred from free text",
    )
    refusal: str | None = Field(
        default=None,
        description="The typed refusal accepted as the answer of an infra scenario that expects INFRA_ERROR",
    )


class MicroBenchResult(_Model):
    name: str
    status: Literal["OK", "BLOCKED", "ERROR", "DISAGREEMENT"]
    quick: bool = False
    metrics: dict[str, float] = Field(default_factory=dict)
    details: dict[str, Any] = Field(default_factory=dict)
    reason: str | None = None
    remediation: str | None = None


# ------------------------------------------------------------------------------ metrics
class Rate(_Model):
    numerator: int = 0
    denominator: int = 0
    value: float | None = None
    ci_low: float | None = Field(default=None, description="Wilson 95% interval")
    ci_high: float | None = None


class Distribution(_Model):
    count: int = 0
    min: float | None = None
    p25: float | None = None
    median: float | None = None
    p75: float | None = None
    p95: float | None = None
    max: float | None = None
    mean: float | None = None
    total: float | None = None


class GroupMetrics(_Model):
    cases: int = 0
    positives: int = 0
    verified: Rate = Field(default_factory=Rate)
    false_verified: int = 0
    blocked: int = 0


class ReproductionMetrics(_Model):
    cases_total: int = 0
    completed: int = 0
    blocked: int = 0
    errored: int = 0
    timed_out: int = 0
    eligible_positive: int = 0
    reproduction_rate: Rate = Field(default_factory=Rate)
    verified_rate: Rate = Field(default_factory=Rate)
    verified_rate_holdout: Rate = Field(default_factory=Rate)
    false_verified: Rate = Field(default_factory=Rate)
    false_verified_by_label: dict[str, Rate] = Field(default_factory=dict)
    flaky_detection: Rate = Field(default_factory=Rate)
    flaky_verified: int = 0
    infra_classification: Rate = Field(default_factory=Rate)
    needs_input_accuracy: Rate = Field(default_factory=Rate)
    verdict_accuracy: Rate = Field(default_factory=Rate)
    signature_accuracy: Rate = Field(default_factory=Rate)
    minimal_rows_accuracy: Rate = Field(default_factory=Rate)
    time_to_verified_s: Distribution = Field(default_factory=Distribution)
    time_to_verdict_s: Distribution = Field(default_factory=Distribution)
    setup_s: Distribution = Field(default_factory=Distribution)
    enqueue_s: Distribution = Field(default_factory=Distribution)
    enqueue_within_2s: Rate = Field(default_factory=Rate)
    api_read_latency_ms: Distribution = Field(default_factory=Distribution)
    reduction_ratio_rows: Distribution = Field(default_factory=Distribution)
    reduction_ratio_bytes: Distribution = Field(default_factory=Distribution)
    reduction_ratio_small_trigger: Distribution = Field(default_factory=Distribution)
    minimality_coverage: Distribution = Field(default_factory=Distribution)
    candidates_per_case: Distribution = Field(default_factory=Distribution)
    oracle_runs_per_case: Distribution = Field(default_factory=Distribution)
    synthetic_share: Rate = Field(default_factory=Rate)
    fresh_replay: Rate = Field(default_factory=Rate)
    fresh_replay_curated: Rate = Field(default_factory=Rate)
    fix_verification: Rate = Field(default_factory=Rate)
    canaries_seeded: int = 0
    canary_leaks: int = 0
    llm_calls: Distribution = Field(default_factory=Distribution)
    tokens: Distribution = Field(default_factory=Distribution)
    cost_estimate_usd_total: float | None = Field(default=None, description="Estimate, not a measured price")
    budget_exhausted: int = 0
    budget_overrun: int = 0
    approvals_granted: int = 0
    blocked_rate: Rate = Field(default_factory=Rate)
    not_enough_evidence_rate: Rate = Field(default_factory=Rate)
    per_category: dict[str, GroupMetrics] = Field(default_factory=dict)
    per_app: dict[str, GroupMetrics] = Field(default_factory=dict)


class ArmMetrics(_Model):
    scenarios: int = 0
    recall: Rate = Field(default_factory=Rate)
    time_to_first_verified_s: Distribution = Field(default_factory=Distribution)
    actions: Distribution = Field(default_factory=Distribution)
    coverage_states: Distribution = Field(default_factory=Distribution)
    coverage_transitions: Distribution = Field(default_factory=Distribution)


class DiscoveryMetrics(_Model):
    scenarios_total: int = 0
    completed: int = 0
    blocked: int = 0
    errored: int = 0
    timed_out: int = 0
    eligible_defects: int = 0
    recall: Rate = Field(default_factory=Rate)
    recall_holdout: Rate = Field(default_factory=Rate)
    precision: Rate = Field(default_factory=Rate)
    strict_false_positives: int = 0
    negative_scenarios_with_false_positive: Rate = Field(default_factory=Rate)
    unmatched_verified: int = 0
    duplicate_rate: Rate = Field(default_factory=Rate)
    candidate_to_confirmation: Rate = Field(default_factory=Rate)
    expected_behavior_accuracy: Rate = Field(default_factory=Rate)
    time_to_first_verified_s: Distribution = Field(default_factory=Distribution)
    wall_s: Distribution = Field(default_factory=Distribution)
    actions: Distribution = Field(default_factory=Distribution)
    episodes: Distribution = Field(default_factory=Distribution)
    model_calls: Distribution = Field(default_factory=Distribution)
    replay_rate: Rate = Field(default_factory=Rate)
    recall_by_class: dict[str, Rate] = Field(default_factory=dict)
    arms: dict[str, dict[str, ArmMetrics]] = Field(default_factory=dict)
    approvals_granted: int = 0


# ------------------------------------------------------------------------------ gates / regressions
class GateStatus(StrEnum):
    PASS = "PASS"
    FAIL = "FAIL"
    NOT_MEASURED = "NOT_MEASURED"
    INFORMATIONAL = "INFORMATIONAL"


class GateResult(_Model):
    id: str
    title: str
    reference: str
    scope: Literal["core", "full", "discovery", "nfr"]
    mandatory: bool = True
    comparator: Literal[">=", "<=", "=="]
    threshold: float
    value: float | None = None
    status: GateStatus
    detail: str = ""


class RegressionItem(_Model):
    metric: str
    direction: Literal["higher_is_better", "lower_is_better"]
    baseline: float | None = None
    current: float | None = None
    delta: float | None = None
    tolerance: float
    relative: bool = False
    status: Literal["OK", "REGRESSION", "IMPROVED", "NO_BASELINE", "NOT_MEASURED"]


class RegressionSection(_Model):
    baseline_path: str
    baseline_generated_at: datetime | None = None
    items: list[RegressionItem] = Field(default_factory=list)

    @property
    def regressions(self) -> list[RegressionItem]:
        return [i for i in self.items if i.status == "REGRESSION"]


# ------------------------------------------------------------------------------ report
class EnvironmentInfo(_Model):
    os: str
    platform: str
    machine: str
    python: str
    cpu_count: int | None = None
    memory_bytes: int | None = None
    backend: str
    api_url: str | None = Field(default=None, description="Scheme://host:port only")
    model_provider: str | None = None
    model: str | None = None
    cache_state: Literal["cold", "warm", "unknown"] = "unknown"
    git_commit: str | None = None
    docker_server: str | None = None
    tool_version: str
    bench_version: str = BENCH_VERSION


class SuiteSummary(_Model):
    suite_id: str
    kind: Literal["reproduction", "discovery"]
    version: str
    locked: bool
    dataset_license: str
    total: int
    selected: int
    positive: int
    negative: int
    holdout: int
    by_label: dict[str, int] = Field(default_factory=dict)


class Selection(_Model):
    suites: list[str] = Field(default_factory=list)
    split: Literal["all", "core", "holdout"] = "all"
    case_patterns: list[str] = Field(default_factory=list)
    apps: list[str] = Field(default_factory=list)
    limit: int | None = None
    complete: bool = True


class ReproductionSection(_Model):
    cases: list[CaseResult] = Field(default_factory=list)
    metrics: ReproductionMetrics = Field(default_factory=ReproductionMetrics)


class DiscoverySection(_Model):
    scenarios: list[DiscoveryResult] = Field(default_factory=list)
    metrics: DiscoveryMetrics = Field(default_factory=DiscoveryMetrics)


class BenchReport(_Model):
    schema_version: Literal["bugclone.bench-report.v1"] = BENCH_REPORT_SCHEMA
    run_label: str
    seed: int
    generated_at: datetime
    started_at: datetime
    finished_at: datetime
    simulated: bool = Field(
        default=False, description="True only for test backends; a simulated report is never a measurement"
    )
    environment: EnvironmentInfo
    selection: Selection = Field(default_factory=Selection)
    suites: list[SuiteSummary] = Field(default_factory=list)
    reproduction: ReproductionSection | None = None
    discovery: DiscoverySection | None = None
    micro: list[MicroBenchResult] = Field(default_factory=list)
    gates: list[GateResult] = Field(default_factory=list)
    overall: Literal["PASS", "FAIL", "INCOMPLETE"] = "INCOMPLETE"
    regressions: RegressionSection | None = None
    limitations: list[str] = Field(default_factory=list)
