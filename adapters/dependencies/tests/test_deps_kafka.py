# SPDX-License-Identifier: Apache-2.0
from __future__ import annotations

import asyncio
import contextlib
import uuid
from typing import Any

import pytest

from bugclone_dependencies.event_oracle import EventOracleSpec, ViolationKey, evaluate_events
from bugclone_dependencies.events import EventPlanRunner
from bugclone_dependencies.kafka import (
    CORRELATION_HEADER,
    KafkaAdapter,
    KafkaEventTransport,
    KafkaRecord,
    KafkaTopicSpec,
    ObservedKafkaRecord,
    key_order_violations,
)
from bugclone_domain.enums import OracleOutcome, SupportLevel
from bugclone_domain.errors import PolicyDeniedError
from bugclone_domain.models.platform import EventPlan


@pytest.mark.req("FP-12")
def test_key_order_violations_follow_kafka_semantics() -> None:
    def rec(key: str, partition: int, offset: int) -> ObservedKafkaRecord:
        return ObservedKafkaRecord(topic="t", partition=partition, offset=offset, key=key)

    assert key_order_violations([rec("a", 0, 1), rec("b", 1, 0), rec("a", 0, 2)]) == []
    kinds = {v.kind for v in key_order_violations([rec("a", 0, 1), rec("a", 1, 2)])}
    assert kinds == {"key_split_across_partitions"}
    assert key_order_violations([rec("a", 0, 5), rec("a", 0, 3)])[0].kind == "offset_regression"


@pytest.mark.req("FP-01", "FP-12")
async def test_preflight_blocked_and_namespace_enforced() -> None:
    adapter = KafkaAdapter("127.0.0.1:1", namespace="bc-x.", request_timeout_ms=1500)
    reports = await adapter.preflight()
    assert reports[0].level == SupportLevel.BLOCKED and reports[0].remediation
    with pytest.raises(PolicyDeniedError):
        await adapter.seed("shared-topic", [KafkaRecord(value=1)])
    with pytest.raises(ValueError):
        KafkaAdapter("127.0.0.1:1", namespace="nodot")


@pytest.mark.docker
@pytest.mark.req("FP-12", "FT-09")
async def test_kafka_seed_and_observe_with_offsets(kafka_bootstrap: str) -> None:
    ns = f"bctest-{uuid.uuid4().hex[:8]}."
    topic = f"{ns}orders.events"
    async with KafkaAdapter(kafka_bootstrap, namespace=ns) as kafka:
        assert (await kafka.preflight())[0].level == SupportLevel.SUPPORTED
        await kafka.ensure_topics([KafkaTopicSpec(name=topic, partitions=3)])
        await kafka.ensure_topics([KafkaTopicSpec(name=topic, partitions=3)])  # idempotent
        seeded = await kafka.seed(
            topic,
            [
                KafkaRecord(key="o1", value={"type": "created"}, headers={"h": "1"}, partition=0),
                KafkaRecord(key="o1", value={"type": "paid"}, partition=0),
                KafkaRecord(key="o2", value={"type": "created"}, partition=2),
            ],
        )
        assert [(s.partition, s.offset) for s in seeded] == [(0, 0), (0, 1), (2, 0)]
        assert await kafka.end_offsets(topic) == {0: 2, 1: 0, 2: 1}
        all_records = await kafka.observe(topic, start="beginning", timeout_ms=10_000)
        assert [(r.partition, r.offset, r.key, r.value["type"]) for r in all_records] == [
            (0, 0, "o1", "created"),
            (0, 1, "o1", "paid"),
            (2, 0, "o2", "created"),
        ]
        assert all_records[0].headers == {"h": "1"}
        assert key_order_violations(all_records) == []
        tail = await kafka.observe(topic, start={0: 1, 2: 1}, timeout_ms=10_000)
        assert [(r.partition, r.offset) for r in tail] == [(0, 1)]
        assert await kafka.observe(topic, start="end", timeout_ms=2000) == []
        await kafka.delete_topics([topic])
        await kafka.delete_topics([topic])  # idempotent


class ProjectionService:
    """Fictional order projection. The bugged revision flushes a per-key batch of two events in LIFO order."""

    def __init__(self, bootstrap: str, source: str, sink: str, *, lifo: bool) -> None:
        self.bootstrap, self.source, self.sink, self.lifo = bootstrap, source, sink, lifo
        self.task: asyncio.Task[None] | None = None
        self.ready = asyncio.Event()

    async def run(self) -> None:
        from aiokafka import AIOKafkaConsumer, AIOKafkaProducer
        from aiokafka.structs import TopicPartition

        consumer = AIOKafkaConsumer(bootstrap_servers=self.bootstrap, group_id=None, enable_auto_commit=False)
        producer = AIOKafkaProducer(bootstrap_servers=self.bootstrap, acks="all")
        await consumer.start()
        await producer.start()
        try:
            tps = [TopicPartition(self.source, 0)]
            consumer.assign(tps)
            await consumer.seek_to_end(*tps)
            for tp in tps:
                await consumer.position(tp)
            self.ready.set()
            pending: list[Any] = []
            while True:
                batch = await consumer.getmany(*tps, timeout_ms=100)
                for tp in sorted(batch, key=lambda t: t.partition):
                    pending.extend(batch[tp])
                if not pending or (self.lifo and len(pending) < 2):
                    continue
                ordered = list(reversed(pending)) if self.lifo else pending
                pending = []
                for rec in ordered:
                    await producer.send_and_wait(self.sink, value=rec.value, key=rec.key, headers=list(rec.headers))
        finally:
            await consumer.stop()
            await producer.stop()

    async def __aenter__(self) -> ProjectionService:
        self.task = asyncio.create_task(self.run())
        await asyncio.wait_for(self.ready.wait(), timeout=30)
        return self

    async def __aexit__(self, *exc: object) -> None:
        assert self.task is not None
        self.task.cancel()
        with contextlib.suppress(asyncio.CancelledError):
            await self.task


def status_plan(source: str, sink: str) -> EventPlan:
    return EventPlan.model_validate(
        {
            "plan_id": "kafka-status-order",
            "dependency_id": "kafka",
            "steps": [
                {
                    "step_id": "created",
                    "action": "publish",
                    "channel": source,
                    "key": "o1",
                    "correlation_token": "o1",
                    "payload": {"type": "created"},
                },
                {
                    "step_id": "paid",
                    "action": "publish",
                    "channel": source,
                    "key": "o1",
                    "correlation_token": "o1",
                    "payload": {"type": "paid"},
                },
                {
                    "step_id": "see-created",
                    "action": "expect",
                    "channel": sink,
                    "key": "o1",
                    "payload": {"type": "created"},
                    "timeout_ms": 8000,
                },
                {
                    "step_id": "see-paid",
                    "action": "expect",
                    "channel": sink,
                    "key": "o1",
                    "payload": {"type": "paid"},
                    "timeout_ms": 8000,
                },
            ],
            "expected_partial_order": [["created", "paid"], ["see-created", "see-paid"]],
            "budget_ms": 60_000,
        }
    )


async def run_projection(bootstrap: str, *, lifo: bool) -> tuple[Any, Any]:
    ns = f"bctest-{uuid.uuid4().hex[:8]}."
    source, sink = f"{ns}orders.events", f"{ns}orders.projections"
    async with KafkaAdapter(bootstrap, namespace=ns) as kafka:
        await kafka.ensure_topics([KafkaTopicSpec(name=source), KafkaTopicSpec(name=sink)])
        try:
            async with ProjectionService(bootstrap, source, sink, lifo=lifo):
                plan = status_plan(source, sink)
                record = await EventPlanRunner(KafkaEventTransport(kafka), settle_ms=500).run(plan)
            spec = EventOracleSpec.from_plan(plan, target_violations=[ViolationKey(kind="order", step_id="see-paid")])
            return record, evaluate_events(plan, record, spec)
        finally:
            await kafka.delete_topics([source, sink])


@pytest.mark.docker
@pytest.mark.req("FP-11", "FP-12", "FT-09")
async def test_kafka_ordering_bug_and_negative_control(kafka_bootstrap: str) -> None:
    record, bugged = await run_projection(kafka_bootstrap, lifo=True)
    assert record.infra_errors == [], record.infra_errors
    assert bugged.outcome == OracleOutcome.MATCHED_FAILURE, bugged.violations
    deliveries = [e for e in record.events if e.direction == "delivered"]
    assert [e.payload["type"] for e in deliveries] == ["paid", "created"]
    assert all(e.correlation_token == "o1" for e in deliveries)  # correlation header propagated
    assert [e.metadata["offset"] for e in deliveries] == [0, 1]
    published = [e for e in record.events if e.direction == "published"]
    assert [e.metadata["offset"] for e in published] == [0, 1]

    record, fixed = await run_projection(kafka_bootstrap, lifo=False)
    assert fixed.outcome == OracleOutcome.PASS, fixed.violations
    assert [e.payload["type"] for e in record.events if e.direction == "delivered"] == ["created", "paid"]
    assert CORRELATION_HEADER == "bugclone-correlation"
