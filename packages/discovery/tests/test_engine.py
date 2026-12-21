# SPDX-License-Identifier: Apache-2.0
"""The exploration engine against the in-process warehouse-crm replica (no Docker).

BD-01/03/04/07/08/11/12/14/15/16/19/22/24, DT-01/03/04/05/08/09/10/11/12/14/15/17/18.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest
import yaml

from bugclone_discovery.appmodel import LoadedApp, load_app
from bugclone_discovery.bench import GroundTruth, bench_spec, run_bench, run_campaign, score_findings
from bugclone_discovery.engine import CampaignResult, EngineConfig
from bugclone_discovery.findings import EngineFinding
from bugclone_discovery.handoff import build_test_plan, derive_oracle, handoff_supported
from bugclone_discovery.recorder import MemoryRecorder
from bugclone_discovery.replicas import OrderSystemReplica, WarehouseReplica
from bugclone_discovery.testing import InProcessSandbox
from bugclone_domain.compile import compile_executable_plan
from bugclone_domain.enums import DiscoveryCapability, DiscoveryStrategy, FindingStatus
from bugclone_domain.errors import UnsupportedError
from bugclone_domain.models.discovery import DiscoveryBudget, DiscoverySpec, InvariantSpec
from bugclone_oracle import DefaultOracleEvaluator

DATA = Path(__file__).resolve().parent / "data"
TRUTH = GroundTruth.load(DATA / "warehouse-crm.ground-truth.json")


def _spec(**extra: Any) -> DiscoverySpec:
    values: dict[str, Any] = {
        "project_id": "p1",
        "source_ref": "src",
        "actor_profiles": ["buyer", "warehouse_operator"],
        "allowed_capabilities": [DiscoveryCapability.REST_CONTRACT, DiscoveryCapability.STORE_OBSERVATION],
        "strategies": ["model_based", "multi_actor", "async_fault", "boundary_values"],
        "budget": DiscoveryBudget(max_episodes=8, max_actions=400),
        "seed": 7,
    }
    values.update(extra)
    return DiscoverySpec(**values)


async def _run(
    app: LoadedApp,
    *,
    spec: DiscoverySpec | None = None,
    recorder: MemoryRecorder | None = None,
    config: EngineConfig | None = None,
    sandbox: InProcessSandbox | None = None,
    **replica: Any,
) -> tuple[CampaignResult, MemoryRecorder, InProcessSandbox]:
    sandbox = sandbox or InProcessSandbox(WarehouseReplica(app, **replica))
    result, rec = await run_campaign(
        app, spec or _spec(), sandbox, campaign_id="c-test", config=config, recorder=recorder
    )
    return result, rec, sandbox


def _by_invariant(findings: list[EngineFinding], status: FindingStatus) -> dict[str, EngineFinding]:
    return {f.violation.invariant_id: f for f in findings if f.status == status}


@pytest.mark.req("BD-01", "BD-07", "BD-11", "BD-12", "BD-16", "DT-01", "DT-04", "DT-08", "DT-09")
async def test_campaign_finds_both_planted_defects_without_being_told(warehouse_app: LoadedApp) -> None:
    result, recorder, sandbox = await _run(warehouse_app)
    assert result.stop_reason == "completed"
    candidates = _by_invariant(result.findings, FindingStatus.CANDIDATE)
    assert {"allocation-lte-order-v1", "shipped-lte-order-v1", "shipment-idempotency-v1"} <= set(candidates)
    overcommit = candidates["allocation-lte-order-v1"]
    assert overcommit.confidence == "strict"
    assert overcommit.violation.operation_id == "confirm_allocation"
    assert overcommit.triage["outcome"] == "MATCHED_FAILURE"
    duplicate = candidates["shipment-idempotency-v1"]
    assert duplicate.violation.operation_id == "shipment_confirmed_event"
    first = duplicate.occurrences[0]
    assert first.episode_seed and first.strategy
    ops = [a.operation_id for a in first.actions]
    assert ops.count("shipment_confirmed_event") >= 2, "the replayed carrier event is part of the evidence"
    assert {"reserve_allocation", "confirm_allocation", "dispatch_shipment"} <= {
        a.operation_id for _, step in recorder.steps for a, _ in step.actions
    }, "IDs from responses are chained through the order -> allocation -> shipment workflow"
    assert all(f.status != FindingStatus.VERIFIED_DEFECT for f in result.findings)
    assert recorder.phases == ["exploring", "triaging"]
    assert len(recorder.checkpoints) == result.episodes_done + 1
    assert sandbox.closed_reason == "discovery campaign completed"


WH_ALLOCATION_ARMS = [
    (["model_based"], 1),
    (["model_based"], 2),
    (["model_based"], 3),
    (["coverage_guided"], 1),
    (["coverage_guided"], 2),
    (["property_based"], 1),
    (["property_based"], 2),
]


@pytest.mark.req("BD-07", "BD-14", "DT-04")
@pytest.mark.parametrize(("strategies", "seed"), WH_ALLOCATION_ARMS)
async def test_one_operator_confirms_an_earlier_reservation_after_a_later_one(
    warehouse_app: LoadedApp, strategies: list[str], seed: int
) -> None:
    """The two-step over-commit needs two outstanding reservations of one order, the later one confirmed
    first: with a single operator account and the default budget, every single-strategy arm reaches it
    (the target of a transition is a sibling it was not yet applied to; some episodes produce a sibling
    before the first child is transitioned)."""
    invariants = [
        i
        for i in warehouse_app.declared_invariants
        if i.invariant_id in ("allocation-lte-order-v1", "shipped-lte-order-v1")
    ]
    spec = _spec(
        actor_profiles=["operator-01", "buyer-01"],
        strategies=strategies,
        budget=DiscoveryBudget(),
        seed=seed,
    )
    result, _ = await run_campaign(
        warehouse_app,
        spec,
        InProcessSandbox(WarehouseReplica(warehouse_app)),
        invariants=invariants,
        campaign_id="c-alloc",
    )
    candidates = _by_invariant(result.findings, FindingStatus.CANDIDATE)
    assert "allocation-lte-order-v1" in candidates, sorted(candidates)
    overcommit = candidates["allocation-lte-order-v1"]
    assert overcommit.confidence == "strict"
    assert overcommit.violation.operation_id == "confirm_allocation"
    assert overcommit.triage["outcome"] == "MATCHED_FAILURE"
    confirmed = [
        a.path for a in overcommit.occurrences[0].actions if a.operation_id == "confirm_allocation" and a.status == 200
    ]
    assert len(set(confirmed)) >= 2, "two different reservations were confirmed"


@pytest.mark.req("BD-15", "BD-22", "DT-14", "DT-18")
@pytest.mark.parametrize(("strategies", "seed"), WH_ALLOCATION_ARMS)
async def test_sibling_ordering_finds_no_overcommit_on_the_fixed_revision(
    warehouse_app: LoadedApp, strategies: list[str], seed: int
) -> None:
    spec = _spec(actor_profiles=["operator-01", "buyer-01"], strategies=strategies, budget=DiscoveryBudget(), seed=seed)
    result, _ = await run_campaign(
        warehouse_app,
        spec,
        InProcessSandbox(WarehouseReplica(warehouse_app, overcommit=False, duplicate_events=False)),
        campaign_id="c-alloc-fixed",
    )
    claims = [
        f
        for f in result.findings
        if f.status in (FindingStatus.CANDIDATE, FindingStatus.NEEDS_ORACLE_REVIEW, FindingStatus.VERIFIED_DEFECT)
        and f.confidence == "strict"
    ]
    assert claims == []


@pytest.mark.req("BD-04", "BD-15", "DT-03")
async def test_role_denials_are_expected_behaviour_not_defects(warehouse_app: LoadedApp) -> None:
    result, _, _ = await _run(warehouse_app)
    expected = _by_invariant(result.findings, FindingStatus.EXPECTED_BEHAVIOR)
    assert "buyer-cannot-allocate-v1" in expected
    assert expected["buyer-cannot-allocate-v1"].violation.http_status == 403
    candidates = [f for f in result.findings if f.status == FindingStatus.CANDIDATE]
    assert all(f.violation.http_status not in (401, 403) for f in candidates)


@pytest.mark.req("BD-15", "BD-22", "DT-14", "DT-18")
async def test_fixed_application_has_no_false_positive_claims(warehouse_app: LoadedApp) -> None:
    result, _, _ = await _run(warehouse_app, overcommit=False, duplicate_events=False)
    claims = [
        f
        for f in result.findings
        if f.status in (FindingStatus.CANDIDATE, FindingStatus.NEEDS_ORACLE_REVIEW, FindingStatus.VERIFIED_DEFECT)
    ]
    assert claims == []
    score = score_findings(result.findings, TRUTH)
    assert score.precision is None and score.recall == 0.0 and score.claims == 0


@pytest.mark.req("BD-03", "DT-11")
async def test_same_seed_reproduces_findings_coverage_and_graph(warehouse_app: LoadedApp) -> None:
    first, rec1, _ = await _run(warehouse_app)
    second, rec2, _ = await _run(warehouse_app)
    assert sorted(f.fingerprint for f in first.findings) == sorted(f.fingerprint for f in second.findings)
    assert rec1.graph() == rec2.graph()
    assert [m.model_dump() for m in first.coverage.metrics] == [m.model_dump() for m in second.coverage.metrics]
    other, rec3, _ = await _run(warehouse_app, spec=_spec(seed=8))
    assert other.stop_reason == "completed"
    assert rec3.graph()["states"], "a different seed still explores"


@pytest.mark.req("BD-14", "DT-11", "DT-17")
async def test_coverage_report_is_honest_about_scope(warehouse_app: LoadedApp) -> None:
    result, _, _ = await _run(warehouse_app)
    metrics = {m.metric_kind: m for m in result.coverage.metrics}
    assert metrics["endpoints"].denominator == 13
    assert metrics["endpoints"].numerator >= 11
    assert metrics["roles"].numerator == 2, "only the campaign's actor profiles act"
    assert metrics["states"].numerator > 3
    assert metrics["branches"].source == "unknown"
    assert any("not proof" in note for note in result.coverage.notes)


@pytest.mark.req("BD-05", "BD-06", "BD-13", "DT-10", "DT-17")
async def test_unsupported_strategies_and_capabilities_are_reported_not_faked(warehouse_app: LoadedApp) -> None:
    spec = _spec(
        strategies=["differential", "ai_guided"],
        allowed_capabilities=["rest_contract", "ui_actions", "fault_scenarios"],
        budget=DiscoveryBudget(max_episodes=2, max_actions=60),
    )
    result, _, _ = await _run(warehouse_app, spec=spec)
    joined = " | ".join(result.unsupported)
    assert "strategy differential" in joined
    assert "strategy ai_guided" in joined
    assert "ui_actions" in joined
    assert "fault_scenarios" in joined
    assert any("store observation is not enabled" in u for u in result.unsupported)
    assert all(f.violation.rule_kind != "store" for f in result.findings)


@pytest.mark.req("BD-08", "BD-09", "DT-05")
async def test_boundary_campaign_distinguishes_rejected_input_from_crashes(warehouse_app: LoadedApp) -> None:
    spec = _spec(strategies=["boundary_values"], budget=DiscoveryBudget(max_episodes=3, max_actions=200))
    result, recorder, _ = await _run(warehouse_app, spec=spec, crash_on={"create_order"})
    bodies = [a.body for _, step in recorder.steps for a, _ in step.actions if a.operation_id == "create_order"]
    assert any(isinstance(b, dict) and b.get("quantity") in (0, -1, 1001, "1") for b in bodies)
    crashes = [f for f in result.findings if f.violation.rule_kind == "no_server_error"]
    assert crashes and crashes[0].status == FindingStatus.CANDIDATE
    assert crashes[0].violation.operation_id == "create_order"
    rejections = [f for f in result.findings if f.violation.rule_kind == "expected_rejection"]
    assert all(f.status == FindingStatus.EXPECTED_BEHAVIOR for f in rejections)


# ------------------------------------------------------------------------------------------ control and budgets
@pytest.mark.req("BD-19", "DT-15")
async def test_pause_and_cancel_stop_between_steps_and_resume_skips_completed_work(warehouse_app: LoadedApp) -> None:
    recorder = MemoryRecorder(signals=["continue"] * 30 + ["pause"])
    paused, recorder, sandbox = await _run(warehouse_app, recorder=recorder)
    assert paused.stop_reason == "paused"
    assert "triaging" not in recorder.phases
    assert sandbox.closed_reason == "discovery campaign paused"
    done_before = set(recorder.progress.completed_episodes)
    plans_before = len(sandbox.plans)
    resumed, recorder, sandbox2 = await _run(warehouse_app, recorder=recorder)
    assert resumed.stop_reason == "completed"
    keys = [e["key"] for e in recorder.episodes]
    assert all(keys.count(k) == 1 for k in done_before), "completed episodes are not re-run"
    assert resumed.episodes_done <= 8
    assert plans_before > 0 and sandbox2.plans

    cancelled, _, _ = await _run(warehouse_app, recorder=MemoryRecorder(signals=["continue"] * 3 + ["cancel"]))
    assert cancelled.stop_reason == "cancelled"
    assert all(f.triage == {} for f in cancelled.findings), "a cancelled campaign is not triaged"


@pytest.mark.req("BD-19", "DT-15")
async def test_action_budget_bounds_the_campaign(warehouse_app: LoadedApp) -> None:
    spec = _spec(budget=DiscoveryBudget(max_episodes=8, max_actions=15))
    result, _, _ = await _run(warehouse_app, spec=spec)
    assert result.stop_reason == "budget_actions"
    assert result.actions_done <= 15 + EngineConfig().max_probes_per_step + 2


@pytest.mark.req("BD-24", "DT-14")
async def test_infrastructure_failures_abort_without_candidates(warehouse_app: LoadedApp) -> None:
    sandbox = InProcessSandbox(WarehouseReplica(warehouse_app), fail_runs=set(range(200)))
    result, _, _ = await _run(warehouse_app, sandbox=sandbox)
    assert result.stop_reason == "infra_failure"
    assert [f for f in result.findings if f.status == FindingStatus.CANDIDATE] == []
    assert all(f.status == FindingStatus.INFRA_ERROR for f in result.findings)


# ------------------------------------------------------------------------------------------ handoff
@pytest.mark.req("BD-17", "BD-24", "DT-06", "DT-13")
async def test_derived_oracle_matches_on_the_defect_and_passes_on_the_fix(warehouse_app: LoadedApp) -> None:
    result, _, _ = await _run(warehouse_app)
    candidates = _by_invariant(result.findings, FindingStatus.CANDIDATE)
    evaluator = DefaultOracleEvaluator()
    # each derived oracle passes on the revision with its own defect fixed (a recorded sequence may pass
    # through the other planted defect, e.g. two confirmed reservations before the duplicated event)
    fixes = {"allocation-lte-order-v1": {"overcommit": False}, "shipment-idempotency-v1": {"duplicate_events": False}}
    for invariant_id, fix in fixes.items():
        payload = candidates[invariant_id].spec_payload()
        assert handoff_supported(payload)
        oracle = derive_oracle(payload)
        assert oracle.reference_failure is not None
        assert oracle.reference_failure.category == "invariant_violation"
        plan = build_test_plan(plan_id=f"discovery-{invariant_id}", case_id="case-1", payload=payload)
        assert plan.fixture_strategy.data_mode == "synthetic_only"
        assert plan.oracle.repetitions >= 3
        assert plan.oracle.negative_control is not None
        assert plan.provenance.planner == "discovery"
        spec, executable = compile_executable_plan(oracle)
        defective = InProcessSandbox(WarehouseReplica(warehouse_app))
        await defective.start()
        bugged = await evaluator.evaluate(spec, await defective.run(executable, label="verify"), None)
        assert bugged.outcome.value == "MATCHED_FAILURE", (invariant_id, bugged.notes)
        fixed = InProcessSandbox(WarehouseReplica(warehouse_app, **fix))
        await fixed.start()
        control = await evaluator.evaluate(spec, await fixed.run(executable, label="control"), None)
        assert control.outcome.value == "PASS", (invariant_id, control.notes)


@pytest.mark.req("BD-15", "BD-17")
async def test_classification_only_findings_are_not_handed_off(warehouse_app: LoadedApp) -> None:
    result, _, _ = await _run(warehouse_app)
    expected = next(f for f in result.findings if f.status == FindingStatus.EXPECTED_BEHAVIOR)
    payload = expected.spec_payload()
    assert not handoff_supported(payload)
    with pytest.raises(UnsupportedError):
        derive_oracle(payload)


# ------------------------------------------------------------------------------------------ benchmark
@pytest.mark.req("BD-22", "DT-18")
async def test_bench_scores_precision_and_recall_on_the_demo(warehouse_app: LoadedApp) -> None:
    report = await run_bench(
        warehouse_app.root,
        TRUTH,
        sandbox_factory=lambda app, campaign_id: InProcessSandbox(WarehouseReplica(app)),
    )
    score = report.score
    assert score.recall == 1.0
    assert score.precision == 1.0
    assert score.found == ["allocation-overcommit", "duplicate-shipment-event"]
    assert score.false_positives == []
    summary = report.summary()
    assert summary["demo"] == "warehouse-crm"
    assert summary["score"]["f1"] == 1.0
    assert bench_spec(warehouse_app).strategies == [
        DiscoveryStrategy.MODEL_BASED,
        DiscoveryStrategy.MULTI_ACTOR,
        DiscoveryStrategy.ASYNC_FAULT,
        DiscoveryStrategy.BOUNDARY_VALUES,
    ]


@pytest.mark.req("BD-22", "DT-18")
@pytest.mark.parametrize("seed", [1, 2, 3, 4, 5])
async def test_bench_is_stable_across_seeds_with_no_false_positives(warehouse_app: LoadedApp, seed: int) -> None:
    spec = bench_spec(warehouse_app, seed=seed)
    bugged, _, _ = await _run(warehouse_app, spec=spec)
    score = score_findings(bugged.findings, TRUTH)
    assert (score.precision, score.recall) == (1.0, 1.0), score
    fixed, _, _ = await _run(warehouse_app, spec=spec, overcommit=False, duplicate_events=False)
    assert score_findings(fixed.findings, TRUTH).claims == 0


@pytest.mark.req("BD-22", "DT-18")
def test_ground_truth_documents_are_validated() -> None:
    from bugclone_domain.errors import ValidationFailedError

    with pytest.raises(ValidationFailedError):
        GroundTruth.from_dict({"demo": "x", "defects": []})
    with pytest.raises(ValidationFailedError):
        GroundTruth.from_dict({"demo": "x", "defects": [{"id": "a"}]})
    defect = TRUTH.defects[1]
    assert defect.matches(invariant_id="builtin-idempotency", operation_id="shipment_confirmed_event")
    assert not defect.matches(invariant_id="builtin-idempotency", operation_id="create_order")


@pytest.mark.req("BD-19", "BD-24", "DT-15")
async def test_failed_provisioning_still_closes_the_sandbox(warehouse_app: LoadedApp) -> None:
    from bugclone_domain.errors import BackendUnavailableError

    class Unhealthy(InProcessSandbox):
        async def start(self) -> None:
            self.runtime_id = "half-provisioned"
            raise BackendUnavailableError("the sandboxed application did not become healthy")

    sandbox = Unhealthy(WarehouseReplica(warehouse_app))
    with pytest.raises(BackendUnavailableError):
        await _run(warehouse_app, sandbox=sandbox)
    assert sandbox.closed_reason is not None


# ------------------------------------------------------------------ demo order system (in-process replica)
ORDER_INVARIANTS = (
    Path(__file__).resolve().parents[3]
    / "benchmarks"
    / "suites"
    / "discovery-bench"
    / "invariants"
    / "order-system.yaml"
)


@pytest.fixture(scope="module")
def order_app() -> LoadedApp:
    return load_app(Path(__file__).resolve().parents[3] / "examples" / "demo-order-system")


async def _order_campaign(app: LoadedApp, strategies: list[str], seed: int, *, overshipment: bool) -> CampaignResult:
    invariants = [
        InvariantSpec.model_validate(item) for item in yaml.safe_load(ORDER_INVARIANTS.read_text(encoding="utf-8"))
    ]
    spec = DiscoverySpec(
        project_id="p1",
        source_ref="src",
        allowed_capabilities=[DiscoveryCapability.REST_CONTRACT, DiscoveryCapability.STORE_OBSERVATION],
        strategies=strategies,
        budget=DiscoveryBudget(),
        seed=seed,
    )
    result, _ = await run_campaign(
        app,
        spec,
        InProcessSandbox(OrderSystemReplica(app, overshipment=overshipment)),
        invariants=invariants,
        campaign_id="c-order",
    )
    return result


@pytest.mark.req("BD-07", "BD-14", "DT-04")
@pytest.mark.parametrize(("strategies", "seed"), [(["model_based"], 1), (["model_based"], 2), (["boundary_values"], 1)])
async def test_a_rejected_step_is_retried_with_its_next_value_before_the_episode_moves_on(
    order_app: LoadedApp, strategies: list[str], seed: int
) -> None:
    """A 409 on a step whose inputs rotate (relational numbers, fixture ids) gets one more attempt in the same
    state with the next value: on the demo order system a second shipment of a partly shipped order is
    retried instead of the episode ending, which reaches the over-shipment with the default budget."""
    result = await _order_campaign(order_app, strategies, seed, overshipment=True)
    candidates = _by_invariant(result.findings, FindingStatus.CANDIDATE)
    assert "order-shipped-lte-ordered-v1" in candidates, sorted(candidates)
    finding = candidates["order-shipped-lte-ordered-v1"]
    assert finding.confidence == "strict" and finding.triage["outcome"] == "MATCHED_FAILURE"
    assert finding.violation.operation_id == "ship_order"


@pytest.mark.req("BD-15", "BD-22", "DT-14", "DT-18")
@pytest.mark.parametrize(("strategies", "seed"), [(["model_based"], 1), (["model_based"], 2), (["boundary_values"], 1)])
async def test_the_fixed_order_system_yields_no_strict_claim(
    order_app: LoadedApp, strategies: list[str], seed: int
) -> None:
    result = await _order_campaign(order_app, strategies, seed, overshipment=False)
    claims = [
        f
        for f in result.findings
        if f.status in (FindingStatus.CANDIDATE, FindingStatus.VERIFIED_DEFECT) and f.confidence == "strict"
    ]
    assert claims == []
