# SPDX-License-Identifier: Apache-2.0
from __future__ import annotations

import asyncio
from typing import Any

import pytest

from bugclone_dependencies.event_oracle import (
    EventExpectation,
    EventOracleSpec,
    ViolationKey,
    evaluate_events,
)
from bugclone_dependencies.events import EventPlanRunner, InMemoryBus, InMemoryTransport
from bugclone_domain.enums import OracleOutcome
from bugclone_domain.errors import ValidationFailedError
from bugclone_domain.models.platform import EventPlan


class WarehouseConsumer:
    """Fictional warehouse-crm consumer: handles ``confirm_shipment`` and emits ``shipment_confirmed``.

    The bugged revision processes a re-sent command twice (non-idempotent); the fixed revision
    deduplicates by message id.
    """

    def __init__(self, bus: InMemoryBus, *, idempotent: bool) -> None:
        self.bus = bus
        self.idempotent = idempotent
        self.seen: set[str] = set()
        self.shipped: dict[str, int] = {}
        bus.subscribe("warehouse.commands", self.on_command)

    async def on_command(self, channel: str, env: dict[str, Any]) -> None:
        if self.idempotent and env["message_id"] in self.seen:
            return
        self.seen.add(env["message_id"])
        order = env["payload"]["order_id"]
        self.shipped[order] = self.shipped.get(order, 0) + env["payload"]["quantity"]
        await self.bus.publish(
            "warehouse.events",
            {
                "key": env["key"],
                "correlation_token": env["correlation_token"],
                "message_id": f"evt-{len(self.seen)}-{len(self.shipped)}-{self.shipped[order]}",
                "payload": {"type": "shipment_confirmed", "order_id": order, "shipped_total": self.shipped[order]},
            },
        )


def confirm_shipment_plan() -> EventPlan:
    return EventPlan.model_validate(
        {
            "plan_id": "resent-confirm-shipment",
            "dependency_id": "warehouse-broker",
            "steps": [
                {
                    "step_id": "confirm",
                    "action": "publish",
                    "channel": "warehouse.commands",
                    "key": "order-1",
                    "correlation_token": "ship-1",
                    "payload": {"order_id": "order-1", "quantity": 5},
                },
                {
                    "step_id": "resend",
                    "action": "redeliver",
                    "channel": "warehouse.commands",
                    "correlation_token": "ship-1",
                },
                {
                    "step_id": "confirmed",
                    "action": "expect",
                    "channel": "warehouse.events",
                    "correlation_token": "ship-1",
                    "payload": {"type": "shipment_confirmed"},
                    "timeout_ms": 1000,
                },
            ],
            "expected_partial_order": [["confirm", "confirmed"]],
            "budget_ms": 10_000,
        }
    )


TARGET = [ViolationKey(kind="duplicate", step_id="confirmed")]


async def run_plan(plan: EventPlan, bus: InMemoryBus, **kwargs: Any):  # type: ignore[no-untyped-def]
    return await EventPlanRunner(InMemoryTransport(bus), settle_ms=50, **kwargs).run(plan)


@pytest.mark.req("FP-11", "FP-12", "FT-09")
async def test_resent_confirm_shipment_processed_twice_matches_declared_bug() -> None:
    bus = InMemoryBus()
    app = WarehouseConsumer(bus, idempotent=False)
    plan = confirm_shipment_plan()
    record = await run_plan(plan, bus)
    assert app.shipped["order-1"] == 10  # the planted defect: 5 shipped twice
    published = [e for e in record.events if e.direction == "published"]
    assert [e.redelivered for e in published] == [False, True]
    assert published[0].message_id == published[1].message_id  # unchanged re-send
    result = evaluate_events(plan, record, EventOracleSpec.from_plan(plan, target_violations=TARGET))
    assert result.outcome == OracleOutcome.MATCHED_FAILURE
    assert [v.kind for v in result.violations] == ["duplicate"]
    assert result.matched_counts == {"confirmed": 2}
    assert result.signature is not None and result.signature.kind == "event_order"
    assert result.signature.stable_markers == ["duplicate:confirmed"]


@pytest.mark.req("FP-11", "FP-12", "FT-09")
async def test_idempotent_consumer_is_the_negative_control() -> None:
    bus = InMemoryBus()
    app = WarehouseConsumer(bus, idempotent=True)
    plan = confirm_shipment_plan()
    record = await run_plan(plan, bus)
    assert app.shipped["order-1"] == 5
    result = evaluate_events(plan, record, EventOracleSpec.from_plan(plan, target_violations=TARGET))
    assert result.outcome == OracleOutcome.PASS
    assert result.violations == [] and all(a.passed for a in result.assertions)


@pytest.mark.req("FP-11", "FT-10")
async def test_missing_delivery_is_a_different_failure_not_a_match() -> None:
    bus = InMemoryBus()  # no consumer at all: nothing is ever confirmed
    plan = confirm_shipment_plan()
    record = await run_plan(plan, bus)
    result = evaluate_events(plan, record, EventOracleSpec.from_plan(plan, target_violations=TARGET))
    assert result.outcome == OracleOutcome.DIFFERENT_FAILURE
    assert {v.kind for v in result.violations} == {"missing"}
    assert any("differ from the declared target" in n for n in result.notes)
    step = next(s for s in record.steps if s.step_id == "confirmed")
    assert step.ok is False and step.error == "no matching delivery within timeout"


@pytest.mark.req("FP-11", "FT-10")
async def test_no_declared_target_is_inconclusive_with_reusable_signature() -> None:
    bus = InMemoryBus()
    WarehouseConsumer(bus, idempotent=False)
    plan = confirm_shipment_plan()
    result = evaluate_events(plan, await run_plan(plan, bus))
    assert result.outcome == OracleOutcome.INCONCLUSIVE
    assert result.signature is not None and result.signature.stable_markers == ["duplicate:confirmed"]


def order_plan(*, reorder: bool) -> EventPlan:
    steps: list[dict[str, Any]] = []
    if reorder:
        steps.append({"step_id": "swap", "action": "reorder", "channel": "orders.status", "payload": {"count": 2}})
    steps += [
        {
            "step_id": "paid",
            "action": "publish",
            "channel": "orders.status",
            "key": "o1",
            "payload": {"status": "paid"},
        },
        {
            "step_id": "shipped",
            "action": "publish",
            "channel": "orders.status",
            "key": "o1",
            "payload": {"status": "shipped"},
        },
        {
            "step_id": "see-paid",
            "action": "expect",
            "channel": "ui.feed",
            "key": "o1",
            "payload": {"status": "paid"},
            "timeout_ms": 500,
        },
        {
            "step_id": "see-shipped",
            "action": "expect",
            "channel": "ui.feed",
            "key": "o1",
            "payload": {"status": "shipped"},
            "timeout_ms": 500,
        },
    ]
    return EventPlan.model_validate(
        {
            "plan_id": "status-order",
            "dependency_id": "ws",
            "steps": steps,
            "expected_partial_order": [["see-paid", "see-shipped"]],
        }
    )


def forwarder(bus: InMemoryBus) -> None:
    async def forward(channel: str, env: dict[str, Any]) -> None:
        await bus.publish("ui.feed", {**env, "message_id": None})

    bus.subscribe("orders.status", forward)


@pytest.mark.req("FP-11", "FP-14", "FT-10")
async def test_partial_order_detects_reordered_delivery() -> None:
    bus = InMemoryBus()
    forwarder(bus)
    ok = evaluate_events(order_plan(reorder=False), await run_plan(order_plan(reorder=False), bus))
    assert ok.outcome == OracleOutcome.PASS
    plan = order_plan(reorder=True)
    record = await run_plan(plan, bus)
    published = [e.payload["status"] for e in record.events if e.direction == "published"]
    assert published == ["shipped", "paid"]
    spec = EventOracleSpec.from_plan(plan, target_violations=[ViolationKey(kind="order", step_id="see-shipped")])
    result = evaluate_events(plan, record, spec)
    assert result.outcome == OracleOutcome.MATCHED_FAILURE
    assert [v.kind for v in result.violations] == ["order"]


@pytest.mark.req("FP-11", "FP-14", "FT-10")
async def test_drop_produces_non_delivery_and_late_delivery_is_flagged() -> None:
    bus = InMemoryBus()
    forwarder(bus)
    plan = EventPlan.model_validate(
        {
            "plan_id": "drop",
            "dependency_id": "ws",
            "steps": [
                {"step_id": "d", "action": "drop", "channel": "orders.status"},
                {
                    "step_id": "p",
                    "action": "publish",
                    "channel": "orders.status",
                    "key": "o1",
                    "payload": {"status": "paid"},
                },
                {"step_id": "e", "action": "expect", "channel": "ui.feed", "key": "o1", "timeout_ms": 200},
            ],
        }
    )
    record = await run_plan(plan, bus)
    assert [e.direction for e in record.events] == ["dropped"]
    result = evaluate_events(plan, record)
    assert [v.kind for v in result.violations] == ["missing"]

    async def slow_forward(channel: str, env: dict[str, Any]) -> None:
        async def later() -> None:
            await asyncio.sleep(0.3)
            await bus.publish("ui.late", env)

        asyncio.get_running_loop().create_task(later())

    bus.subscribe("orders.slow", slow_forward)
    late_plan = EventPlan.model_validate(
        {
            "plan_id": "late",
            "dependency_id": "ws",
            "steps": [
                {"step_id": "p", "action": "publish", "channel": "orders.slow", "payload": {"x": 1}},
                {"step_id": "e", "action": "expect", "channel": "ui.late", "timeout_ms": 100},
                {"step_id": "wait", "action": "delay", "channel": "ui.late", "timeout_ms": 400},
            ],
        }
    )
    late = evaluate_events(late_plan, await run_plan(late_plan, bus))
    assert [v.kind for v in late.violations] == ["late"]


@pytest.mark.req("FP-11", "FT-10")
async def test_retry_condition_tokens_and_unexpected_deliveries() -> None:
    bus = InMemoryBus()
    WarehouseConsumer(bus, idempotent=False)
    plan = confirm_shipment_plan().model_copy(update={"retry_conditions": ["allow_duplicates:confirmed"]})
    record = await run_plan(plan, bus)
    assert evaluate_events(plan, record).outcome == OracleOutcome.PASS
    at_most = confirm_shipment_plan().model_copy(update={"retry_conditions": ["at_most:confirmed=1"]})
    assert evaluate_events(at_most, record).violations[0].kind == "duplicate"
    with pytest.raises(ValidationFailedError):
        EventOracleSpec.from_plan(confirm_shipment_plan().model_copy(update={"retry_conditions": ["retry_forever"]}))
    with pytest.raises(ValidationFailedError):
        EventOracleSpec.from_plan(confirm_shipment_plan().model_copy(update={"retry_conditions": ["optional:confirm"]}))
    strict = EventOracleSpec.from_plan(
        confirm_shipment_plan(),
        forbid_unexpected=True,
        overrides={
            "confirmed": EventExpectation(step_id="confirmed", max_count=None, payload_subset={"shipped_total": 5})
        },
    )
    result = evaluate_events(confirm_shipment_plan(), record, strict)
    assert {v.kind for v in result.violations} == {"unexpected"}


@pytest.mark.req("FP-11", "FT-10")
async def test_payload_mismatch_and_infra_failures() -> None:
    bus = InMemoryBus()
    WarehouseConsumer(bus, idempotent=True)
    plan = confirm_shipment_plan()
    wrong = plan.model_copy(
        update={"steps": [*plan.steps[:2], plan.steps[2].model_copy(update={"payload": {"type": "shipment_rejected"}})]}
    )
    result = evaluate_events(wrong, await run_plan(wrong, bus))
    assert [v.kind for v in result.violations] == ["payload_mismatch"]

    restart = EventPlan.model_validate(
        {
            "plan_id": "restart",
            "dependency_id": "x",
            "steps": [{"step_id": "r", "action": "restart_consumer", "channel": "warehouse.commands"}],
        }
    )
    rec = await run_plan(restart, bus)
    assert evaluate_events(restart, rec).outcome == OracleOutcome.INFRA_ERROR
    restarted: list[str] = []

    async def hook(channel: str) -> None:
        restarted.append(channel)

    rec = await run_plan(restart, bus, on_restart_consumer=hook)
    assert restarted == ["warehouse.commands"] and evaluate_events(restart, rec).outcome == OracleOutcome.PASS


@pytest.mark.req("FP-11", "FT-10")
async def test_budget_exceeded_is_timeout_never_a_match() -> None:
    bus = InMemoryBus()
    plan = EventPlan.model_validate(
        {
            "plan_id": "budget",
            "dependency_id": "x",
            "budget_ms": 150,
            "steps": [
                {"step_id": "wait", "action": "delay", "channel": "c", "timeout_ms": 2000},
                {"step_id": "e", "action": "expect", "channel": "c", "timeout_ms": 100},
            ],
        }
    )
    record = await run_plan(plan, bus)
    assert record.budget_exceeded
    spec = EventOracleSpec.from_plan(plan, target_violations=[ViolationKey(kind="missing", step_id="e")])
    assert evaluate_events(plan, record, spec).outcome == OracleOutcome.TIMEOUT


@pytest.mark.req("FP-11")
async def test_payload_ref_resolution() -> None:
    bus = InMemoryBus()
    got: list[Any] = []

    async def sink(channel: str, env: dict[str, Any]) -> None:
        got.append(env["payload"])

    bus.subscribe("in", sink)
    plan = EventPlan.model_validate(
        {
            "plan_id": "ref",
            "dependency_id": "x",
            "steps": [{"step_id": "p", "action": "publish", "channel": "in", "payload_ref": "fixtures/evt-1.json"}],
        }
    )
    await run_plan(plan, bus, payload_resolver=lambda ref: {"ref": ref, "synthetic": True})
    assert got == [{"ref": "fixtures/evt-1.json", "synthetic": True}]
    unresolved = await run_plan(plan, bus)
    assert unresolved.infra_errors == ["plan error: payload_ref used without a payload resolver"]
