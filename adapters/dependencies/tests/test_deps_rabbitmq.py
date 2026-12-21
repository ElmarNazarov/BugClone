# SPDX-License-Identifier: Apache-2.0
from __future__ import annotations

import asyncio
import json
import uuid
from typing import Any

import pytest
from pydantic import ValidationError

from bugclone_dependencies.event_oracle import EventOracleSpec, ViolationKey, evaluate_events
from bugclone_dependencies.events import EventPlanRunner
from bugclone_dependencies.rabbitmq import (
    AmqpMessage,
    AmqpTopology,
    RabbitMqAdapter,
    RabbitMqEventTransport,
)
from bugclone_domain.enums import OracleOutcome, SupportLevel
from bugclone_domain.errors import PolicyDeniedError
from bugclone_domain.models.platform import EventPlan


def topology(ns: str) -> AmqpTopology:
    return AmqpTopology.model_validate(
        {
            "namespace": ns,
            "exchanges": [{"name": f"{ns}warehouse", "type": "direct"}],
            "queues": [{"name": f"{ns}commands"}, {"name": f"{ns}events-observer"}],
            "bindings": [
                {"exchange": f"{ns}warehouse", "queue": f"{ns}commands", "routing_key": "confirm_shipment"},
                {"exchange": f"{ns}warehouse", "queue": f"{ns}events-observer", "routing_key": "shipment_confirmed"},
            ],
        }
    )


@pytest.mark.req("FP-12")
def test_topology_must_stay_inside_namespace() -> None:
    with pytest.raises(ValidationError):
        AmqpTopology.model_validate({"namespace": "bc-a.", "queues": [{"name": "orders"}]})
    with pytest.raises(ValidationError):
        AmqpTopology.model_validate(
            {
                "namespace": "bc-a.",
                "queues": [{"name": "bc-a.q"}],
                "bindings": [{"exchange": "amq.direct", "queue": "bc-a.q"}],
            }
        )
    with pytest.raises(ValueError):
        RabbitMqAdapter("amqp://u:p@127.0.0.1:1/", namespace="no-dot")


@pytest.mark.req("FP-01", "FP-12")
async def test_preflight_blocked_without_broker() -> None:
    adapter = RabbitMqAdapter("amqp://u:p@127.0.0.1:1/", namespace="bc-x.", connect_timeout_s=1)
    reports = await adapter.preflight()
    assert reports[0].level == SupportLevel.BLOCKED
    assert "u:p" not in reports[0].detail and reports[0].remediation


class ShipmentService:
    """Fictional warehouse service consuming confirm_shipment commands over RabbitMQ."""

    def __init__(self, adapter: RabbitMqAdapter, ns: str, *, idempotent: bool) -> None:
        self.adapter = adapter
        self.ns = ns
        self.idempotent = idempotent
        self.seen: set[str] = set()
        self.tag: str | None = None
        self.queue: Any = None

    async def start(self) -> None:
        import aio_pika

        self.queue = await self.adapter.channel.get_queue(f"{self.ns}commands")
        exchange = await self.adapter.channel.get_exchange(f"{self.ns}warehouse")

        async def on_message(message: Any) -> None:
            async with message.process():
                if self.idempotent and message.message_id in self.seen:
                    return
                self.seen.add(message.message_id)
                cmd = json.loads(message.body)
                event = {"type": "shipment_confirmed", "order_id": cmd["order_id"]}
                await exchange.publish(
                    aio_pika.Message(
                        json.dumps(event).encode(),
                        correlation_id=message.correlation_id,
                        message_id=str(uuid.uuid4()),
                        content_type="application/json",
                    ),
                    routing_key="shipment_confirmed",
                )

        self.tag = await self.queue.consume(on_message)

    async def stop(self) -> None:
        if self.tag:
            await self.queue.cancel(self.tag)


def resend_plan() -> EventPlan:
    return EventPlan.model_validate(
        {
            "plan_id": "rabbit-resent-confirm",
            "dependency_id": "rabbitmq",
            "steps": [
                {
                    "step_id": "confirm",
                    "action": "publish",
                    "channel": "commands",
                    "key": "order-1",
                    "correlation_token": "ship-1",
                    "payload": {"order_id": "order-1", "quantity": 5},
                },
                {"step_id": "resend", "action": "redeliver", "channel": "commands", "correlation_token": "ship-1"},
                {
                    "step_id": "confirmed",
                    "action": "expect",
                    "channel": "events",
                    "correlation_token": "ship-1",
                    "payload": {"type": "shipment_confirmed"},
                    "timeout_ms": 3000,
                },
            ],
            "expected_partial_order": [["confirm", "confirmed"]],
            "budget_ms": 30_000,
        }
    )


@pytest.mark.docker
@pytest.mark.req("FP-12", "FT-09")
async def test_rabbitmq_seed_observe_redelivered_and_teardown(amqp_url: str) -> None:
    ns = f"bctest-{uuid.uuid4().hex[:8]}."
    topo = topology(ns)
    async with RabbitMqAdapter(amqp_url, namespace=ns) as rabbit:
        reports = await rabbit.preflight()
        assert reports[0].level == SupportLevel.SUPPORTED and (reports[0].version or "").startswith("4.0")
        await rabbit.declare(topo)
        ids = await rabbit.seed(
            f"{ns}warehouse",
            [
                AmqpMessage(routing_key="confirm_shipment", body={"n": 1}, message_id="m1", correlation_id="c1"),
                AmqpMessage(routing_key="confirm_shipment", body={"n": 2}, message_id="m2", headers={"x-tenant": "t1"}),
            ],
        )
        assert ids == ["m1", "m2"]
        peek = await rabbit.observe(f"{ns}commands", max_messages=2, timeout_ms=3000, requeue=True)
        assert [m.body for m in peek] == [{"n": 1}, {"n": 2}] and not any(m.redelivered for m in peek)
        again = await rabbit.observe(f"{ns}commands", max_messages=2, timeout_ms=3000)
        assert [m.message_id for m in again] == ["m1", "m2"]
        assert all(m.redelivered for m in again)  # broker semantics: requeued messages are flagged
        assert again[1].headers == {"x-tenant": "t1"} and again[0].correlation_id == "c1"
        assert await rabbit.observe(f"{ns}commands", timeout_ms=300) == []
        with pytest.raises(PolicyDeniedError):
            await rabbit.seed("amq.direct", [AmqpMessage(routing_key="x", body={})])
        with pytest.raises(PolicyDeniedError):
            await rabbit.observe("some-shared-queue")
        await rabbit.teardown(topo)
        await rabbit.teardown(topo)  # idempotent


async def run_scenario(amqp_url: str, *, idempotent: bool) -> tuple[Any, Any]:
    ns = f"bctest-{uuid.uuid4().hex[:8]}."
    topo = topology(ns)
    async with RabbitMqAdapter(amqp_url, namespace=ns) as rabbit:
        await rabbit.declare(topo)
        app_conn = RabbitMqAdapter(amqp_url, namespace=ns)
        await app_conn.connect()
        service = ShipmentService(app_conn, ns, idempotent=idempotent)
        await service.start()
        try:
            transport = RabbitMqEventTransport(
                rabbit,
                publish_routes={"commands": (f"{ns}warehouse", "confirm_shipment")},
                observe_queues={"events": f"{ns}events-observer"},
            )
            plan = resend_plan()
            record = await EventPlanRunner(transport, settle_ms=800).run(plan)
            spec = EventOracleSpec.from_plan(
                plan, target_violations=[ViolationKey(kind="duplicate", step_id="confirmed")]
            )
            return record, evaluate_events(plan, record, spec)
        finally:
            await service.stop()
            await app_conn.close()
            await rabbit.teardown(topo)


@pytest.mark.docker
@pytest.mark.req("FP-11", "FP-12", "FT-09")
async def test_rabbitmq_duplicate_processing_bug_and_negative_control(amqp_url: str) -> None:
    record, bugged = await run_scenario(amqp_url, idempotent=False)
    assert record.infra_errors == []
    assert bugged.outcome == OracleOutcome.MATCHED_FAILURE
    assert bugged.matched_counts == {"confirmed": 2}
    deliveries = [e for e in record.events if e.direction == "delivered"]
    assert {e.correlation_token for e in deliveries} == {"ship-1"}
    record, fixed = await run_scenario(amqp_url, idempotent=True)
    assert fixed.outcome == OracleOutcome.PASS and fixed.matched_counts == {"confirmed": 1}
    await asyncio.sleep(0)
