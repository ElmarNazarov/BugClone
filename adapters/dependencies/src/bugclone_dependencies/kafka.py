# SPDX-License-Identifier: Apache-2.0
"""Kafka dependency adapter (FP-12, FT-09) on aiokafka.

* Topics are isolated by namespace prefix and created / deleted explicitly.
* ``seed`` produces with ``acks=all`` + idempotence, one record at a time, and returns the assigned
  ``(partition, offset)`` of every record, so oracles can reason about broker order.
* ``observe`` reads with manual partition assignment (no consumer group, no commits) from explicit
  offsets, ``beginning`` or ``end``, and stops at the end offsets snapshot or ``timeout_ms``.
* Ordering is only guaranteed per partition: :func:`key_order_violations` checks per-key order exactly
  under those semantics. No exactly-once promise is made for the application under test.
"""

from __future__ import annotations

import asyncio
import contextlib
import itertools
import json
import time
from collections.abc import Sequence
from typing import Any, Literal

from pydantic import Field

from bugclone_dependencies.events import EventLog
from bugclone_domain.enums import SupportLevel
from bugclone_domain.errors import BackendUnavailableError, PolicyDeniedError
from bugclone_domain.models.common import StrictModel
from bugclone_domain.models.platform import CapabilityReport

CORRELATION_HEADER = "bugclone-correlation"
MESSAGE_ID_HEADER = "bugclone-message-id"
_TOPIC_ALREADY_EXISTS = 36
_UNKNOWN_TOPIC = 3


class KafkaTopicSpec(StrictModel):
    name: str = Field(pattern=r"^[A-Za-z0-9._\-]{1,249}$")
    partitions: int = Field(default=1, ge=1, le=1000)
    replication_factor: int = Field(default=1, ge=1, le=10)
    configs: dict[str, str] = Field(default_factory=dict)


class KafkaRecord(StrictModel):
    key: str | None = None
    value: Any | None = None
    headers: dict[str, str] = Field(default_factory=dict)
    partition: int | None = Field(default=None, ge=0)
    timestamp_ms: int | None = Field(default=None, ge=0)


class SeededRecord(StrictModel):
    topic: str
    partition: int
    offset: int
    key: str | None = None


class ObservedKafkaRecord(StrictModel):
    topic: str
    partition: int
    offset: int
    key: str | None = None
    value: Any | None = None
    headers: dict[str, str] = Field(default_factory=dict)
    timestamp_ms: int | None = None


class OrderViolation(StrictModel):
    key: str
    kind: Literal["key_split_across_partitions", "offset_regression"]
    detail: str


def _encode(value: Any) -> bytes | None:
    if value is None:
        return None
    if isinstance(value, bytes):
        return value
    return json.dumps(value, ensure_ascii=False, separators=(",", ":")).encode("utf-8")


def _decode(data: bytes | None) -> Any:
    if data is None:
        return None
    try:
        text = data.decode("utf-8")
    except UnicodeDecodeError:
        return {"$binary_bytes": len(data)}
    try:
        return json.loads(text)
    except ValueError:
        return text


def _headers(raw: Sequence[tuple[str, bytes]] | None) -> dict[str, str]:
    return {
        k: (v.decode("utf-8", errors="replace") if isinstance(v, bytes | bytearray) else str(v)) for k, v in raw or []
    }


def key_order_violations(records: Sequence[ObservedKafkaRecord]) -> list[OrderViolation]:
    """Per-key ordering under Kafka semantics: a key must stay in one partition and its offsets must increase
    in observation order."""
    out: list[OrderViolation] = []
    by_key: dict[str, list[ObservedKafkaRecord]] = {}
    for r in records:
        if r.key is not None:
            by_key.setdefault(r.key, []).append(r)
    for key, items in sorted(by_key.items()):
        parts = {r.partition for r in items}
        if len(parts) > 1:
            out.append(
                OrderViolation(
                    key=key, kind="key_split_across_partitions", detail=f"key spread over partitions {sorted(parts)}"
                )
            )
            continue
        offsets = [r.offset for r in items]
        if any(b <= a for a, b in itertools.pairwise(offsets)):
            out.append(
                OrderViolation(key=key, kind="offset_regression", detail="offsets not increasing in observed order")
            )
    return out


class KafkaAdapter:
    def __init__(
        self,
        bootstrap_servers: str,
        *,
        namespace: str,
        client_id: str = "bugclone-kafka-adapter",
        request_timeout_ms: int = 15_000,
    ) -> None:
        if not namespace.endswith("."):
            raise ValueError("namespace must end with '.' (e.g. 'bc-1a2b3c4d.')")
        self._bootstrap = bootstrap_servers
        self.namespace = namespace
        self._client_id = client_id
        self._timeout_ms = request_timeout_ms
        self._producer: Any | None = None

    def check_topic(self, topic: str) -> None:
        if not topic.startswith(self.namespace):
            raise PolicyDeniedError("topic outside the adapter namespace", details={"reason": "namespace"})

    async def _admin(self) -> Any:
        from aiokafka.admin import AIOKafkaAdminClient

        admin = AIOKafkaAdminClient(
            bootstrap_servers=self._bootstrap, client_id=self._client_id, request_timeout_ms=self._timeout_ms
        )
        await admin.start()
        return admin

    async def producer(self) -> Any:
        from aiokafka import AIOKafkaProducer

        if self._producer is None:
            producer = AIOKafkaProducer(
                bootstrap_servers=self._bootstrap,
                client_id=self._client_id,
                acks="all",
                enable_idempotence=True,
                request_timeout_ms=self._timeout_ms,
            )
            await producer.start()
            self._producer = producer
        return self._producer

    async def close(self) -> None:
        if self._producer is not None:
            await self._producer.stop()
            self._producer = None

    async def __aenter__(self) -> KafkaAdapter:
        return self

    async def __aexit__(self, *exc: object) -> None:
        await self.close()

    async def preflight(self) -> list[CapabilityReport]:
        try:
            admin = await self._admin()
        except Exception as exc:
            return [
                CapabilityReport(
                    component="kafka",
                    level=SupportLevel.BLOCKED,
                    detail=f"kafka not reachable ({type(exc).__name__})",
                    remediation="start the sandbox broker (pinned image apache/kafka:3.9.0, KRaft single node)",
                )
            ]
        try:
            cluster = await admin.describe_cluster()
        finally:
            await admin.close()
        brokers = len(cluster.get("brokers", [])) if isinstance(cluster, dict) else 0
        return [
            CapabilityReport(
                component="kafka",
                level=SupportLevel.SUPPORTED,
                detail=f"{brokers} broker(s); per-partition ordering, seed/observe with offsets (tested: 3.9.0)",
            )
        ]

    async def ensure_topics(self, specs: Sequence[KafkaTopicSpec], *, wait_s: float = 15.0) -> None:
        from aiokafka.admin import NewTopic

        for s in specs:
            self.check_topic(s.name)
        admin = await self._admin()
        try:
            resp = await admin.create_topics(
                [NewTopic(s.name, s.partitions, s.replication_factor, topic_configs=dict(s.configs)) for s in specs],
                timeout_ms=self._timeout_ms,
            )
            for entry in getattr(resp, "topic_errors", []) or []:
                code = entry[1]
                if code not in (0, _TOPIC_ALREADY_EXISTS):
                    raise BackendUnavailableError("kafka refused to create a topic", details={"error_code": code})
            deadline = time.monotonic() + wait_s
            wanted = {s.name for s in specs}
            while True:
                present = set(await admin.list_topics())
                if wanted <= present:
                    break
                if time.monotonic() > deadline:
                    raise BackendUnavailableError("kafka topics did not become visible in time")
                await asyncio.sleep(0.2)
        finally:
            await admin.close()

    async def delete_topics(self, names: Sequence[str]) -> None:
        for n in names:
            self.check_topic(n)
        if not names:
            return
        admin = await self._admin()
        try:
            existing = set(await admin.list_topics())
            todo = [n for n in names if n in existing]
            if todo:
                await admin.delete_topics(todo, timeout_ms=self._timeout_ms)
        finally:
            await admin.close()

    async def seed(self, topic: str, records: Sequence[KafkaRecord]) -> list[SeededRecord]:
        self.check_topic(topic)
        producer = await self.producer()
        out: list[SeededRecord] = []
        for r in records:
            md = await producer.send_and_wait(
                topic,
                value=_encode(r.value),
                key=r.key.encode("utf-8") if r.key is not None else None,
                partition=r.partition,
                timestamp_ms=r.timestamp_ms,
                headers=[(k, v.encode("utf-8")) for k, v in sorted(r.headers.items())] or None,
            )
            out.append(SeededRecord(topic=topic, partition=md.partition, offset=md.offset, key=r.key))
        return out

    async def new_consumer(self) -> Any:
        from aiokafka import AIOKafkaConsumer

        consumer = AIOKafkaConsumer(
            bootstrap_servers=self._bootstrap,
            client_id=self._client_id,
            group_id=None,
            enable_auto_commit=False,
            auto_offset_reset="earliest",
            request_timeout_ms=self._timeout_ms,
        )
        await consumer.start()
        return consumer

    async def partitions(self, topic: str, wait_s: float = 10.0) -> list[Any]:
        """Topic partitions from the admin API (assigning them makes the consumer fetch metadata)."""
        from aiokafka.structs import TopicPartition

        self.check_topic(topic)
        deadline = time.monotonic() + wait_s
        admin = await self._admin()
        try:
            while True:
                described = await admin.describe_topics([topic])
                entry = described[0] if described else {}
                parts = [p["partition"] for p in entry.get("partitions", []) if p.get("error_code", 0) == 0]
                if entry.get("error_code", 0) == 0 and parts:
                    return [TopicPartition(topic, p) for p in sorted(parts)]
                if time.monotonic() > deadline:
                    raise BackendUnavailableError(
                        "kafka topic metadata unavailable",
                        details={"error_code": entry.get("error_code", _UNKNOWN_TOPIC)},
                    )
                await asyncio.sleep(0.2)
        finally:
            await admin.close()

    async def end_offsets(self, topic: str) -> dict[int, int]:
        self.check_topic(topic)
        consumer = await self.new_consumer()
        try:
            tps = await self.partitions(topic)
            ends = await consumer.end_offsets(tps)
            return {tp.partition: int(off) for tp, off in ends.items()}
        finally:
            await consumer.stop()

    async def observe(
        self,
        topic: str,
        *,
        start: dict[int, int] | Literal["beginning", "end"] = "beginning",
        max_records: int = 500,
        timeout_ms: int = 5000,
        stop_at_end: bool = True,
    ) -> list[ObservedKafkaRecord]:
        self.check_topic(topic)
        consumer = await self.new_consumer()
        out: list[ObservedKafkaRecord] = []
        try:
            tps = await self.partitions(topic)
            consumer.assign(tps)
            if start == "beginning":
                await consumer.seek_to_beginning(*tps)
            elif start == "end":
                await consumer.seek_to_end(*tps)
            else:
                for tp in tps:
                    consumer.seek(tp, int(start.get(tp.partition, 0)))
            ends = {tp: int(o) for tp, o in (await consumer.end_offsets(tps)).items()}
            deadline = time.monotonic() + timeout_ms / 1000
            while len(out) < max_records and time.monotonic() < deadline:
                if stop_at_end and all([await consumer.position(tp) >= ends[tp] for tp in tps]):
                    break
                batch = await consumer.getmany(*tps, timeout_ms=100, max_records=max_records - len(out))
                for tp in sorted(batch, key=lambda t: t.partition):
                    for rec in batch[tp]:
                        out.append(
                            ObservedKafkaRecord(
                                topic=rec.topic,
                                partition=rec.partition,
                                offset=rec.offset,
                                key=rec.key.decode("utf-8", errors="replace") if rec.key is not None else None,
                                value=_decode(rec.value),
                                headers=_headers(rec.headers),
                                timestamp_ms=rec.timestamp,
                            )
                        )
        finally:
            await consumer.stop()
        return out[:max_records]


class KafkaEventTransport:
    """EventPlan transport: channel = topic. Observation starts at the end offsets taken when the run opens,
    so earlier history never leaks into a run. Correlation token travels in the ``bugclone-correlation``
    header (falls back to the JSON value field ``correlation_field``)."""

    def __init__(self, adapter: KafkaAdapter, *, correlation_field: str = "correlation_token") -> None:
        self._adapter = adapter
        self._corr_field = correlation_field
        self._consumer: Any | None = None
        self._task: asyncio.Task[None] | None = None
        self._log: EventLog | None = None

    async def open(self, log: EventLog, channels: Sequence[str]) -> None:
        self._log = log
        if not channels:
            return
        for ch in channels:
            self._adapter.check_topic(ch)
        consumer = await self._adapter.new_consumer()
        self._consumer = consumer
        tps = []
        for ch in channels:
            tps += await self._adapter.partitions(ch)
        consumer.assign(tps)
        await consumer.seek_to_end(*tps)
        for tp in tps:
            await consumer.position(tp)  # resolve the lazy seek before anything is published
        self._task = asyncio.create_task(self._poll(tps))

    async def _poll(self, tps: list[Any]) -> None:
        assert self._consumer is not None and self._log is not None
        while True:
            batch = await self._consumer.getmany(*tps, timeout_ms=100)
            for tp in sorted(batch, key=lambda t: (t.topic, t.partition)):
                for rec in batch[tp]:
                    headers = _headers(rec.headers)
                    value = _decode(rec.value)
                    corr = headers.get(CORRELATION_HEADER)
                    if corr is None and isinstance(value, dict) and isinstance(value.get(self._corr_field), str):
                        corr = value[self._corr_field]
                    await self._log.append(
                        direction="delivered",
                        channel=rec.topic,
                        key=rec.key.decode("utf-8", errors="replace") if rec.key is not None else None,
                        correlation_token=corr,
                        message_id=headers.get(MESSAGE_ID_HEADER),
                        payload=value,
                        metadata={"partition": rec.partition, "offset": rec.offset},
                    )

    async def publish(
        self, channel: str, *, key: str | None, correlation_token: str | None, payload: Any, message_id: str
    ) -> dict[str, Any]:
        headers = {MESSAGE_ID_HEADER: message_id}
        if correlation_token is not None:
            headers[CORRELATION_HEADER] = correlation_token
        seeded = await self._adapter.seed(channel, [KafkaRecord(key=key, value=payload, headers=headers)])
        return {"partition": seeded[0].partition, "offset": seeded[0].offset}

    async def close(self) -> None:
        if self._task is not None:
            self._task.cancel()
            with contextlib.suppress(asyncio.CancelledError, Exception):
                await self._task
            self._task = None
        if self._consumer is not None:
            await self._consumer.stop()
            self._consumer = None
