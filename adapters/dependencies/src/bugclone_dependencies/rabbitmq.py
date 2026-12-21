# SPDX-License-Identifier: Apache-2.0
"""RabbitMQ dependency adapter (FP-12, FT-09) on aio-pika.

* ``declare`` an isolated topology: every exchange and queue name must start with the adapter namespace
  (e.g. ``bc-<runtime8>.``), so tests never touch shared broker objects.
* ``seed`` publishes with publisher confirms; ``observe`` pulls with explicit acks and reports the broker's
  ``redelivered`` flag; ``teardown`` deletes the namespace objects (idempotent).
* :class:`RabbitMqEventTransport` binds an :class:`~bugclone_domain.models.platform.EventPlan` to the broker.

No exactly-once promise is made for the application under test (FP-12). The connection URL may carry
synthetic sandbox credentials; it is never logged or put into errors.
"""

from __future__ import annotations

import asyncio
import json
import time
from collections.abc import Sequence
from typing import Any, Literal

from pydantic import Field, model_validator

from bugclone_dependencies.events import EventLog
from bugclone_domain.enums import SupportLevel
from bugclone_domain.errors import PolicyDeniedError, ValidationFailedError
from bugclone_domain.models.common import StrictModel
from bugclone_domain.models.platform import CapabilityReport

KEY_HEADER = "x-bugclone-key"
_NAME = r"^[A-Za-z0-9][A-Za-z0-9_\-\.:]{0,200}$"
FieldScalar = str | int | float | bool


class AmqpExchange(StrictModel):
    name: str = Field(pattern=_NAME)
    type: Literal["direct", "fanout", "topic", "headers"] = "direct"
    durable: bool = False
    auto_delete: bool = False


class AmqpQueue(StrictModel):
    name: str = Field(pattern=_NAME)
    durable: bool = False
    auto_delete: bool = False
    arguments: dict[str, FieldScalar] = Field(default_factory=dict)


class AmqpBinding(StrictModel):
    exchange: str
    queue: str
    routing_key: str = ""


class AmqpTopology(StrictModel):
    namespace: str = Field(pattern=r"^[A-Za-z0-9][A-Za-z0-9_\-]{0,62}\.$")
    exchanges: list[AmqpExchange] = Field(default_factory=list)
    queues: list[AmqpQueue] = Field(default_factory=list)
    bindings: list[AmqpBinding] = Field(default_factory=list)

    @model_validator(mode="after")
    def _isolated(self) -> AmqpTopology:
        names = [e.name for e in self.exchanges] + [q.name for q in self.queues]
        outside = [n for n in names if not n.startswith(self.namespace)]
        if outside:
            raise ValueError(f"{len(outside)} broker object(s) are outside the namespace {self.namespace!r}")
        exchanges = {e.name for e in self.exchanges}
        queues = {q.name for q in self.queues}
        for b in self.bindings:
            if b.exchange not in exchanges or b.queue not in queues:
                raise ValueError("bindings must reference exchanges and queues declared in this topology")
        return self


class AmqpMessage(StrictModel):
    routing_key: str = ""
    body: Any | None = None
    body_text: str | None = None
    headers: dict[str, FieldScalar] = Field(default_factory=dict)
    message_id: str | None = None
    correlation_id: str | None = None
    content_type: str = "application/json"
    persistent: bool = False
    priority: int | None = Field(default=None, ge=0, le=255)

    def encode(self) -> bytes:
        if self.body_text is not None:
            return self.body_text.encode("utf-8")
        return json.dumps(self.body, ensure_ascii=False, separators=(",", ":")).encode("utf-8")


class ObservedAmqpMessage(StrictModel):
    queue: str
    exchange: str | None = None
    routing_key: str | None = None
    body: Any | None = None
    headers: dict[str, Any] = Field(default_factory=dict)
    message_id: str | None = None
    correlation_id: str | None = None
    redelivered: bool = False
    seq: int
    received_at_ms: int


def _decode_body(data: bytes) -> Any:
    try:
        text = data.decode("utf-8")
    except UnicodeDecodeError:
        return {"$binary_bytes": len(data)}
    try:
        return json.loads(text)
    except ValueError:
        return text


def _plain_headers(headers: dict[str, Any] | None) -> dict[str, Any]:
    out: dict[str, Any] = {}
    for k, v in (headers or {}).items():
        out[str(k)] = v.decode("utf-8", errors="replace") if isinstance(v, bytes | bytearray) else v
    return out


class RabbitMqAdapter:
    def __init__(self, url: str, *, namespace: str, connect_timeout_s: float = 10.0) -> None:
        if not namespace.endswith("."):
            raise ValueError("namespace must end with '.' (e.g. 'bc-1a2b3c4d.')")
        self._url = url
        self.namespace = namespace
        self._timeout = connect_timeout_s
        self._conn: Any | None = None
        self._channel: Any | None = None
        self._seq = 0
        self._t0 = time.monotonic()

    def check_name(self, name: str) -> None:
        if not name.startswith(self.namespace):
            raise PolicyDeniedError("broker object outside the adapter namespace", details={"reason": "namespace"})

    async def connect(self) -> None:
        import aio_pika

        if self._conn is None:
            self._conn = await aio_pika.connect(self._url, timeout=self._timeout)
            self._channel = await self._conn.channel(publisher_confirms=True)

    @property
    def channel(self) -> Any:
        if self._channel is None:
            raise RuntimeError("RabbitMqAdapter.connect() must be awaited first")
        return self._channel

    async def close(self) -> None:
        if self._conn is not None:
            await self._conn.close()
        self._conn = None
        self._channel = None

    async def __aenter__(self) -> RabbitMqAdapter:
        await self.connect()
        return self

    async def __aexit__(self, *exc: object) -> None:
        await self.close()

    async def preflight(self) -> list[CapabilityReport]:
        try:
            await self.connect()
        except Exception as exc:
            return [
                CapabilityReport(
                    component="rabbitmq",
                    level=SupportLevel.BLOCKED,
                    detail=f"broker not reachable ({type(exc).__name__})",
                    remediation="start the sandbox broker (pinned image rabbitmq:4.0-alpine) on the test network",
                )
            ]
        props: dict[str, Any] = {}
        transport = getattr(self._conn, "transport", None)
        raw = getattr(getattr(transport, "connection", None), "server_properties", None)
        if isinstance(raw, dict):
            props = raw
        version = props.get("version")
        if isinstance(version, bytes):
            version = version.decode("ascii", errors="replace")
        return [
            CapabilityReport(
                component="rabbitmq",
                level=SupportLevel.SUPPORTED,
                version=str(version) if version else None,
                detail="AMQP 0-9-1 declare/seed/observe with publisher confirms (tested: 4.0)",
            )
        ]

    async def declare(self, topology: AmqpTopology) -> None:
        import aio_pika

        if topology.namespace != self.namespace:
            raise ValidationFailedError("topology namespace differs from the adapter namespace")
        ch = self.channel
        exchanges = {}
        for ex in topology.exchanges:
            exchanges[ex.name] = await ch.declare_exchange(
                ex.name, aio_pika.ExchangeType(ex.type), durable=ex.durable, auto_delete=ex.auto_delete
            )
        queues = {}
        for q in topology.queues:
            queues[q.name] = await ch.declare_queue(
                q.name, durable=q.durable, auto_delete=q.auto_delete, arguments=dict(q.arguments) or None
            )
        for b in topology.bindings:
            await queues[b.queue].bind(exchanges[b.exchange], routing_key=b.routing_key)

    async def seed(self, exchange: str, messages: Sequence[AmqpMessage]) -> list[str | None]:
        """Publish with confirms. ``exchange=""`` is the default exchange (routing key = queue name)."""
        import aio_pika

        if exchange:
            self.check_name(exchange)
            target = await self.channel.get_exchange(exchange, ensure=True)
        else:
            target = self.channel.default_exchange
        ids: list[str | None] = []
        for m in messages:
            if not exchange:
                self.check_name(m.routing_key)
            msg = aio_pika.Message(
                m.encode(),
                headers=dict(m.headers) or None,
                content_type=m.content_type if m.body_text is None else "text/plain",
                delivery_mode=aio_pika.DeliveryMode.PERSISTENT
                if m.persistent
                else aio_pika.DeliveryMode.NOT_PERSISTENT,
                priority=m.priority,
                message_id=m.message_id,
                correlation_id=m.correlation_id,
            )
            await target.publish(msg, routing_key=m.routing_key)
            ids.append(m.message_id)
        return ids

    def _observed(self, queue: str, message: Any) -> ObservedAmqpMessage:
        self._seq += 1
        return ObservedAmqpMessage(
            queue=queue,
            exchange=message.exchange or None,
            routing_key=message.routing_key,
            body=_decode_body(message.body),
            headers=_plain_headers(message.headers),
            message_id=message.message_id,
            correlation_id=message.correlation_id,
            redelivered=bool(message.redelivered),
            seq=self._seq,
            received_at_ms=int((time.monotonic() - self._t0) * 1000),
        )

    async def observe(
        self, queue: str, *, max_messages: int = 100, timeout_ms: int = 2000, requeue: bool = False
    ) -> list[ObservedAmqpMessage]:
        """Pull up to ``max_messages`` within ``timeout_ms``. ``requeue=True`` peeks (nack + requeue)."""
        self.check_name(queue)
        q = await self.channel.get_queue(queue, ensure=True)
        out: list[ObservedAmqpMessage] = []
        held: list[Any] = []
        deadline = time.monotonic() + timeout_ms / 1000
        while len(out) < max_messages and time.monotonic() < deadline:
            message = await q.get(no_ack=False, fail=False, timeout=max(0.1, deadline - time.monotonic()))
            if message is None:
                await asyncio.sleep(0.05)
                continue
            out.append(self._observed(queue, message))
            if requeue:
                held.append(message)
            else:
                await message.ack()
        for message in held:
            await message.nack(requeue=True)
        return out

    async def purge(self, queue: str) -> None:
        self.check_name(queue)
        q = await self.channel.get_queue(queue, ensure=True)
        await q.purge()

    async def teardown(self, topology: AmqpTopology) -> None:
        """Delete all namespace objects of ``topology``. Idempotent (missing objects are fine)."""
        ch = self.channel
        for q in topology.queues:
            self.check_name(q.name)
            await ch.queue_delete(q.name)
        for ex in topology.exchanges:
            self.check_name(ex.name)
            await ch.exchange_delete(ex.name)


class RabbitMqEventTransport:
    """EventPlan transport. Publish routes default to the default exchange with routing key = channel;
    observed channels default to queues named after the channel. Correlation token travels as the AMQP
    ``correlation_id`` (falls back to the JSON body field ``correlation_field``); key as ``x-bugclone-key``
    header (falls back to the routing key)."""

    def __init__(
        self,
        adapter: RabbitMqAdapter,
        *,
        publish_routes: dict[str, tuple[str, str]] | None = None,
        observe_queues: dict[str, str] | None = None,
        correlation_field: str = "correlation_token",
    ) -> None:
        self._adapter = adapter
        self._routes = publish_routes or {}
        self._queues = observe_queues or {}
        self._corr_field = correlation_field
        self._consumers: list[tuple[Any, str]] = []
        self._log: EventLog | None = None

    async def open(self, log: EventLog, channels: Sequence[str]) -> None:
        await self._adapter.connect()
        self._log = log
        for ch in channels:
            qname = self._queues.get(ch, ch)
            self._adapter.check_name(qname)
            queue = await self._adapter.channel.get_queue(qname, ensure=True)

            async def on_message(message: Any, ch: str = ch, qname: str = qname) -> None:
                body = _decode_body(message.body)
                headers = _plain_headers(message.headers)
                corr = message.correlation_id
                if corr is None and isinstance(body, dict) and isinstance(body.get(self._corr_field), str):
                    corr = body[self._corr_field]
                assert self._log is not None
                await self._log.append(
                    direction="delivered",
                    channel=ch,
                    key=headers.get(KEY_HEADER) or message.routing_key,
                    correlation_token=corr,
                    message_id=message.message_id,
                    payload=body,
                    redelivered=bool(message.redelivered),
                    metadata={"queue": qname},
                )
                await message.ack()

            tag = await queue.consume(on_message, no_ack=False)
            self._consumers.append((queue, tag))

    async def publish(
        self, channel: str, *, key: str | None, correlation_token: str | None, payload: Any, message_id: str
    ) -> dict[str, Any]:
        exchange, routing_key = self._routes.get(channel, ("", channel))
        headers: dict[str, FieldScalar] = {KEY_HEADER: key} if key is not None else {}
        await self._adapter.seed(
            exchange,
            [
                AmqpMessage(
                    routing_key=routing_key,
                    body=payload,
                    headers=headers,
                    message_id=message_id,
                    correlation_id=correlation_token,
                )
            ],
        )
        return {"exchange": exchange, "routing_key": routing_key}

    async def close(self) -> None:
        for queue, tag in self._consumers:
            try:
                await queue.cancel(tag)
            except Exception:  # noqa: S110 - best-effort consumer cancel during teardown
                pass
        self._consumers = []
