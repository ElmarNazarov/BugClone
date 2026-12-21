# SPDX-License-Identifier: Apache-2.0
"""Action policy gate, built-in invariants, classification/dedup, coverage, budgets and cron schedules.

BD-04/09/10/14/15/19/21, DT-02/03/07/11/12/15.
"""

from __future__ import annotations

from datetime import UTC, datetime
from typing import Any

import pytest

from bugclone_discovery.actions import ANONYMOUS, ActionValidator
from bugclone_discovery.appmodel import LoadedApp
from bugclone_discovery.budget import BudgetTracker
from bugclone_discovery.coverage import CoverageTracker, coverage_key, status_class
from bugclone_discovery.findings import FindingBook, Occurrence, RecordedRequest, classify, fingerprint
from bugclone_discovery.invariants import InvariantSet, Violation, check_response, mine_numeric_relations
from bugclone_discovery.schedules import CronSchedule, next_run
from bugclone_domain.enums import ActionKind, DiscoveryCapability, FindingStatus, InvariantProvenance
from bugclone_domain.errors import PolicyDeniedError, ValidationFailedError
from bugclone_domain.models.discovery import ActionSpec, DiscoveryBudget, DiscoverySpec, InvariantSpec
from bugclone_domain.models.oracle import HttpObservation

ALL_RULES = frozenset(
    {"no_server_error", "undeclared_status", "input_validation", "response_schema", "authz_disclosure", "list_totals"}
)


def _spec(**extra: Any) -> DiscoverySpec:
    values: dict[str, Any] = {
        "project_id": "p1",
        "source_ref": "src",
        "actor_profiles": ["buyer", "warehouse_operator"],
        "allowed_capabilities": [DiscoveryCapability.REST_CONTRACT],
    }
    values.update(extra)
    return DiscoverySpec(**values)


def _rest(actor: str, op: str, **inputs: Any) -> ActionSpec:
    return ActionSpec(action_id="a1", actor_id=actor, kind=ActionKind.REST, target_handle=f"rest:{op}", inputs=inputs)


# ------------------------------------------------------------------------------------------ action policy
@pytest.mark.req("BD-04", "BD-24", "DT-02")
@pytest.mark.security
def test_action_validator_denies_unknown_targets_actors_and_injected_inputs(warehouse_app: LoadedApp) -> None:
    validator = ActionValidator(warehouse_app.model, _spec())
    ok = _rest("operator-01", "reserve_allocation", path="/orders/3015/allocations", body={"quantity": 2})
    assert validator.validate(ok) is ok
    assert validator.actors_for_role("buyer") == ["buyer-01", "buyer-02"]
    assert validator.allowed_roles() == ["buyer", "warehouse_operator"]
    denied = [
        _rest("operator-01", "drop_tables"),
        _rest("root", "get_order", path="/orders/1"),
        _rest("test-admin-01", "list_accounts"),
        _rest("operator-01", "get_order", path="https://evil.example.test/orders/1"),
        _rest("operator-01", "get_order", path="/warehouses/1/stock"),
        _rest("operator-01", "create_order", body={"note": "x; DROP TABLE sales_orders"}),
        _rest("operator-01", "create_order", body={"note": "$(curl -s http://x)"}),
        _rest("operator-01", "get_order", path="/orders/1", headers={"Authorization": "Bearer stolen"}),
        _rest(ANONYMOUS, "list_orders"),
        ActionSpec(action_id="f", actor_id="operator-01", kind=ActionKind.FAULT, target_handle="rest:get_order"),
        ActionSpec(action_id="u", actor_id="operator-01", kind=ActionKind.NAVIGATE, target_handle="ui:/orders"),
        ActionSpec(action_id="e", actor_id="operator-01", kind=ActionKind.EVENT, target_handle="rest:get_order"),
        ActionSpec(
            action_id="r",
            actor_id="operator-01",
            kind=ActionKind.REST,
            target_handle="rest:get_me",
            input_ref="Free Text!",
        ),
    ]
    for action in denied:
        with pytest.raises(PolicyDeniedError):
            validator.validate(action)
    assert validator.validate(_rest(ANONYMOUS, "health")).actor_id == ANONYMOUS


@pytest.mark.req("BD-04", "DT-02")
@pytest.mark.security
def test_operation_allowlist_and_disabled_rest_capability_are_enforced(warehouse_app: LoadedApp) -> None:
    narrow = ActionValidator(warehouse_app.model, _spec(allowed_operations=["get_order"]))
    narrow.validate(_rest("operator-01", "get_order", path="/orders/1"))
    with pytest.raises(PolicyDeniedError):
        narrow.validate(_rest("operator-01", "list_orders"))
    no_rest = ActionValidator(warehouse_app.model, _spec(allowed_capabilities=[DiscoveryCapability.STORE_OBSERVATION]))
    with pytest.raises(PolicyDeniedError):
        no_rest.validate(_rest("operator-01", "get_order", path="/orders/1"))
    oversized = _rest("operator-01", "create_order", body={"blob": "a" * 20_000})
    with pytest.raises(PolicyDeniedError):
        narrow.validate(oversized)


# ------------------------------------------------------------------------------------------ built-in rules
def _obs(status: int, body: Any, op: str = "get_order") -> HttpObservation:
    return HttpObservation(
        phase="actions", request="r1", method="GET", path="/orders/1", operation_id=op, status=status, json_body=body
    )


@pytest.mark.req("BD-15", "DT-03")
def test_documented_rejections_are_expected_behaviour_and_5xx_is_a_candidate(warehouse_app: LoadedApp) -> None:
    model = warehouse_app.model
    reserve = model.operations["reserve_allocation"]
    denied = check_response(
        reserve,
        _obs(409, {"error": {"code": "ORDER_NOT_OPEN", "message": "order is not open"}}, "reserve_allocation"),
        model,
        builtins=ALL_RULES,
        request_valid=True,
    )
    assert [v.rule_kind for v in denied] == ["expected_rejection"]
    assert classify(denied[0]) == (FindingStatus.EXPECTED_BEHAVIOR, "observation")
    crash = check_response(
        reserve, _obs(500, None, "reserve_allocation"), model, builtins=ALL_RULES, request_valid=True
    )
    assert [v.rule_kind for v in crash] == ["no_server_error"]
    assert classify(crash[0]) == (FindingStatus.CANDIDATE, "strict")
    accepted_invalid = check_response(
        reserve,
        _obs(201, {"id": 1}, "reserve_allocation"),
        model,
        builtins=frozenset({"input_validation"}),
        request_valid=False,
    )
    assert [v.rule_kind for v in accepted_invalid] == ["input_validation"]


@pytest.mark.req("BD-15", "DT-02")
@pytest.mark.security
def test_denials_that_leak_resource_fields_are_flagged(warehouse_app: LoadedApp) -> None:
    model = warehouse_app.model
    get_order = model.operations["get_order"]
    leak = check_response(
        get_order,
        _obs(404, {"error": {"code": "ORDER_NOT_FOUND"}, "buyer_id": "buyer-02", "order_quantity": 3}),
        model,
        builtins=ALL_RULES,
        request_valid=True,
    )
    disclosure = [v for v in leak if v.rule_kind == "authz_disclosure"]
    assert disclosure and disclosure[0].severity == "critical"
    assert set(disclosure[0].details["fields"]) >= {"buyer_id", "order_quantity"}


@pytest.mark.req("BD-10", "DT-07")
def test_unapproved_or_ai_proposed_rules_never_produce_strict_candidates(warehouse_app: LoadedApp) -> None:
    declared = {i.invariant_id: i for i in warehouse_app.declared_invariants}
    approved = declared["allocation-lte-order-v1"]
    assert approved.supports_strict_verification()
    ai = approved.model_copy(update={"provenance": InvariantProvenance.AI_PROPOSED})
    proposed = approved.model_copy(update={"invariant_id": "proposed-rule", "review_status": "PROPOSED"})
    invariants = InvariantSet.build([ai, proposed], warehouse_app.model, warehouse_app.dataset_schema)
    probes = {p.invariant.invariant_id: p for p in invariants.store_probes}
    assert not probes["allocation-lte-order-v1"].invariant.supports_strict_verification()
    assert not probes["proposed-rule"].invariant.supports_strict_verification()
    mined = mine_numeric_relations(warehouse_app.model.tables, warehouse_app.model.fixture_rows)
    assert mined, "numeric relations are inferred from the reference fixture"
    assert all(not m.supports_strict_verification() for m in mined)
    assert all(m.provenance == InvariantProvenance.AI_PROPOSED for m in mined)
    without_store = InvariantSet.build(
        [approved], warehouse_app.model, warehouse_app.dataset_schema, store_enabled=False
    )
    assert without_store.store_probes == []
    assert any("store observation is not enabled" in u for u in without_store.unsupported)


def _violation(**extra: Any) -> Violation:
    values: dict[str, Any] = {
        "rule_kind": "store",
        "invariant_id": "allocation-lte-order-v1",
        "invariant_version": 1,
        "strict_capable": True,
        "severity": "high",
        "predicate": "allocated_quantity <= order_quantity",
        "expected": "0 violations",
        "actual": "1 violation",
        "operation_id": "confirm_allocation",
    }
    values.update(extra)
    return Violation(**values)


def _occurrence(step: int) -> Occurrence:
    request = RecordedRequest(
        name=f"s{step}",
        operation_id="confirm_allocation",
        method="POST",
        path="/allocations/1/confirm",
        actor="operator-01",
        body=None,
        query={},
        status=200,
        step=step,
    )
    return Occurrence(
        episode_key="ep-0001-model_based",
        episode_seed=1,
        strategy="model_based",
        step=step,
        actions=[request],
        trigger_step=step,
    )


@pytest.mark.req("BD-15", "BD-16", "DT-12")
def test_finding_book_groups_duplicates_and_separates_distinct_signatures() -> None:
    book = FindingBook()
    first, created = book.record(_violation(), _occurrence(1))
    assert created
    for step in range(2, 30):
        same, created = book.record(_violation(actual=f"{step} violations"), _occurrence(step))
        assert not created
        assert same is first
    assert first.occurrence_count == 29
    assert len(first.occurrences) <= 20, "in-memory occurrences are capped; the count is not"
    other_rule, created = book.record(_violation(invariant_id="shipped-lte-order-v1"), _occurrence(3))
    assert created
    other_version, created = book.record(_violation(invariant_version=2), _occurrence(4))
    assert created
    assert len({first.fingerprint, other_rule.fingerprint, other_version.fingerprint}) == 3
    assert fingerprint(_violation(actual="different text")) == first.fingerprint
    payload = first.spec_payload()
    assert payload["first_occurrence"]["actions"][0]["operation_id"] == "confirm_allocation"
    assert payload["invariant_id"] == "allocation-lte-order-v1"


# ------------------------------------------------------------------------------------------ coverage + budget
@pytest.mark.req("BD-14", "DT-11")
def test_coverage_report_has_denominators_and_reports_unknown_source_coverage(warehouse_app: LoadedApp) -> None:
    tracker = CoverageTracker(warehouse_app.model)
    assert status_class(201) == "2xx" and status_class(None) == "none"
    assert coverage_key("get_order", "buyer", 404) == "get_order|buyer|4xx"
    assert tracker.hit("get_order", "buyer", 200)
    assert not tracker.hit("get_order", "buyer", 200)
    assert tracker.hit("get_order", "buyer", 404)
    tracker.add_state("s1")
    tracker.add_transition("s0", "s1", "rest:get_order", "buyer-01")
    report = tracker.report("c1")
    metrics = {m.metric_kind: m for m in report.metrics}
    assert metrics["endpoints"].numerator == 1
    assert metrics["endpoints"].denominator == 13
    assert metrics["roles"].numerator == 1
    assert metrics["branches"].source == "unknown"
    assert any("not proof" in n for n in report.notes)
    assert any("lines/branches" in u for u in report.unsupported)
    assert any(u.startswith("endpoint ") for u in report.unvisited)


@pytest.mark.req("BD-19", "DT-15")
def test_budget_tracker_stops_on_each_limit() -> None:
    now = {"t": 100.0}
    tracker = BudgetTracker(DiscoveryBudget(max_actions=5, max_episodes=2, max_wall_seconds=60), clock=lambda: now["t"])
    assert tracker.exhausted() is None
    tracker.charge_actions(5)
    assert tracker.exhausted() == "budget_actions"
    tracker.actions_used = 0
    tracker.episodes_used = 2
    assert tracker.exhausted() == "budget_episodes"
    tracker.episodes_used = 0
    now["t"] = 161.0
    assert tracker.exhausted() == "budget_wall_time"
    assert tracker.remaining_seconds() == 0.0
    resumed = BudgetTracker(DiscoveryBudget(max_wall_seconds=60), clock=lambda: now["t"], elapsed_offset=59.0)
    now["t"] += 2
    assert resumed.exhausted() == "budget_wall_time", "elapsed time survives a resume"


# ------------------------------------------------------------------------------------------ schedules
@pytest.mark.req("BD-21", "DT-16")
def test_cron_schedules_compute_next_runs_and_reject_invalid_expressions() -> None:
    start = datetime(2026, 4, 20, 1, 30, tzinfo=UTC)
    assert next_run("0 2 * * *", start) == datetime(2026, 4, 20, 2, 0, tzinfo=UTC)
    assert next_run("*/15 * * * *", start) == datetime(2026, 4, 20, 1, 45, tzinfo=UTC)
    weekly = CronSchedule.parse("30 6 * * 1")
    monday = weekly.next_after(start)
    assert monday.weekday() == 0 and (monday.hour, monday.minute) == (6, 30)
    assert CronSchedule.parse("0 0 * * 7").next_after(start).weekday() == 6
    assert CronSchedule.parse("0 9-17/4 1,15 * *").next_after(start) == datetime(2026, 5, 1, 9, 0, tzinfo=UTC)
    assert next_run("0 0 29 2 *", datetime(2097, 3, 1, tzinfo=UTC)) == datetime(2104, 2, 29, tzinfo=UTC)
    for bad in ("61 * * * *", "* * *", "0 25 * * *", "a b c d e", "*/0 * * * *", "0 0 31 2 *"):
        with pytest.raises(ValidationFailedError):
            next_run(bad, start)


@pytest.mark.req("BD-10")
def test_invariant_spec_examples_round_trip(warehouse_app: LoadedApp) -> None:
    for spec in warehouse_app.declared_invariants:
        assert InvariantSpec.model_validate(spec.model_dump(mode="json")) == spec
