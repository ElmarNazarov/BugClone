# SPDX-License-Identifier: Apache-2.0
"""Event plan execution over pluggable transports (FP-11, FP-12, FT-09, FT-10).

An :class:`~bugclone_domain.models.platform.EventPlan` is executed step by step by
:class:`EventPlanRunner`; every publish and every observed delivery is appended to one totally ordered
:class:`EventLog`. The log is then judged by :mod:`bugclone_dependencies.event_oracle` — capture alone
is never treated as a check.

Step semantics (``EventStep.action``):

* ``publish``          publish ``payload`` (or the resolved ``payload_ref``) to ``channel`` with ``key`` and
                       ``correlation_token``; a fresh message id is assigned.
* ``expect``           wait until a delivery on ``channel`` matches key / correlation token (and the payload
                       subset when ``payload`` is an object) or ``timeout_ms`` elapses (non-delivery is judged
                       by the oracle, not here).
* ``redeliver``        re-send the most recent message published on ``channel`` with the same correlation token
                       (or key) *unchanged*, including its message id — the duplicate-delivery scenario.
* ``delay``            sleep ``timeout_ms``.
* ``drop``             the next publish on ``channel`` is dropped (recorded, never sent).
* ``reorder``          the next ``payload.count`` (default 2) publishes on ``channel`` are held and released
                       in reverse order.
* ``restart_consumer`` delegated to the injected ``on_restart_consumer`` hook (e.g. the runner restarts the
                       consumer service); without a hook the step fails with a typed unsupported error.
"""

from __future__ import annotations

import asyncio
import time
import uuid
from collections.abc import Awaitable, Callable, Sequence
from typing import Any, Literal, Protocol, runtime_checkable

from pydantic import Field

from bugclone_dependencies.matching import subset_match
from bugclone_domain.models.common import StrictModel
from bugclone_domain.models.platform import EventPlan, EventStep


class ObservedEvent(StrictModel):
    seq: int
    at_ms: int = Field(description="Milliseconds since the run started (monotonic clock)")
    direction: Literal["published", "delivered", "dropped"]
    channel: str
    key: str | None = None
    correlation_token: str | None = None
    message_id: str | None = None
    payload: Any | None = None
    step_id: str | None = None
    redelivered: bool = False
    metadata: dict[str, Any] = Field(default_factory=dict)


class StepResult(StrictModel):
    step_id: str
    action: str
    started_ms: int
    finished_ms: int
    ok: bool
    matched_seq: int | None = None
    error: str | None = None


class EventRunRecord(StrictModel):
    plan_id: str
    events: list[ObservedEvent] = Field(default_factory=list)
    steps: list[StepResult] = Field(default_factory=list)
    infra_errors: list[str] = Field(default_factory=list)
    budget_exceeded: bool = False
    duration_ms: int = 0


class EventLog:
    """Totally ordered, append-only log with async waiting (single event loop)."""

    def __init__(self, clock: Callable[[], float] = time.monotonic) -> None:
        self._clock = clock
        self._t0 = clock()
        self._events: list[ObservedEvent] = []
        self._cond = asyncio.Condition()

    def now_ms(self) -> int:
        return int((self._clock() - self._t0) * 1000)

    @property
    def events(self) -> list[ObservedEvent]:
        return list(self._events)

    async def append(self, **fields: Any) -> ObservedEvent:
        async with self._cond:
            event = ObservedEvent(seq=len(self._events) + 1, at_ms=self.now_ms(), **fields)
            self._events.append(event)
            self._cond.notify_all()
            return event

    def append_nowait(self, **fields: Any) -> ObservedEvent:
        """For transport callbacks running on the loop thread without awaiting (notifies lazily)."""
        event = ObservedEvent(seq=len(self._events) + 1, at_ms=self.now_ms(), **fields)
        self._events.append(event)
        asyncio.get_running_loop().create_task(self._notify())
        return event

    async def _notify(self) -> None:
        async with self._cond:
            self._cond.notify_all()

    async def wait_for(
        self, predicate: Callable[[ObservedEvent], bool], *, after_seq: int, timeout_s: float
    ) -> ObservedEvent | None:
        deadline = self._clock() + timeout_s

        def find() -> ObservedEvent | None:
            for e in self._events:
                if e.seq > after_seq and predicate(e):
                    return e
            return None

        async with self._cond:
            while True:
                hit = find()
                if hit is not None:
                    return hit
                remaining = deadline - self._clock()
                if remaining <= 0:
                    return None
                try:
                    await asyncio.wait_for(self._cond.wait(), timeout=remaining)
                except TimeoutError:
                    return find()


@runtime_checkable
class EventTransport(Protocol):
    """A broker / socket binding. ``open`` must start capturing deliveries on ``channels`` into ``log``."""

    async def open(self, log: EventLog, channels: Sequence[str]) -> None: ...

    async def publish(
        self, channel: str, *, key: str | None, correlation_token: str | None, payload: Any, message_id: str
    ) -> dict[str, Any]: ...

    async def close(self) -> None: ...


def delivery_matches(event: ObservedEvent, step: EventStep) -> bool:
    if event.direction != "delivered" or event.channel != step.channel:
        return False
    if step.key is not None and event.key != step.key:
        return False
    if step.correlation_token is not None and event.correlation_token != step.correlation_token:
        return False
    return not (isinstance(step.payload, dict) and not subset_match(event.payload, step.payload))


class PlanExecutionError(Exception):
    """The plan cannot be executed as written (e.g. an unresolvable payload reference)."""


class _Publication:
    def __init__(self, step: EventStep, payload: Any, message_id: str) -> None:
        self.step = step
        self.payload = payload
        self.message_id = message_id


class EventPlanRunner:
    def __init__(
        self,
        transport: EventTransport,
        *,
        payload_resolver: Callable[[str], Any] | None = None,
        on_restart_consumer: Callable[[str], Awaitable[None]] | None = None,
        settle_ms: int = 250,
        message_id_factory: Callable[[], str] | None = None,
    ) -> None:
        self._transport = transport
        self._resolve = payload_resolver
        self._restart = on_restart_consumer
        self._settle_ms = settle_ms
        self._new_id = message_id_factory or (lambda: str(uuid.uuid4()))

    async def run(self, plan: EventPlan, *, observe_channels: Sequence[str] = ()) -> EventRunRecord:
        log = EventLog()
        record = EventRunRecord(plan_id=plan.plan_id)
        channels = sorted({s.channel for s in plan.steps if s.action == "expect"} | set(observe_channels))
        try:
            await self._transport.open(log, channels)
        except Exception as exc:
            record.infra_errors.append(f"transport open failed: {type(exc).__name__}")
            await self._safe_close(record)
            record.events = log.events
            return record
        started = time.monotonic()
        try:
            await asyncio.wait_for(self._execute(plan, log, record), timeout=plan.budget_ms / 1000)
        except TimeoutError:
            record.budget_exceeded = True
        except PlanExecutionError as exc:
            record.infra_errors.append(f"plan error: {exc}")
        except Exception as exc:
            record.infra_errors.append(f"transport failure: {type(exc).__name__}")
        if not record.budget_exceeded and self._settle_ms:
            # Let late duplicates / out-of-order deliveries arrive before judging.
            await asyncio.sleep(self._settle_ms / 1000)
        await self._safe_close(record)
        record.events = log.events
        record.duration_ms = int((time.monotonic() - started) * 1000)
        return record

    async def _safe_close(self, record: EventRunRecord) -> None:
        try:
            await self._transport.close()
        except Exception as exc:
            record.infra_errors.append(f"transport close failed: {type(exc).__name__}")

    async def _send(self, log: EventLog, pub: _Publication, *, redelivered: bool = False) -> None:
        # The publish is logged *before* it is handed to the transport: a publish happens-before every
        # delivery it causes, even when the transport delivers synchronously.
        event = await log.append(
            direction="published",
            channel=pub.step.channel,
            key=pub.step.key,
            correlation_token=pub.step.correlation_token,
            message_id=pub.message_id,
            payload=pub.payload,
            step_id=pub.step.step_id,
            redelivered=redelivered,
        )
        try:
            meta = await self._transport.publish(
                pub.step.channel,
                key=pub.step.key,
                correlation_token=pub.step.correlation_token,
                payload=pub.payload,
                message_id=pub.message_id,
            )
        except Exception as exc:
            event.metadata["publish_error"] = type(exc).__name__
            raise
        event.metadata.update(meta or {})

    async def _execute(self, plan: EventPlan, log: EventLog, record: EventRunRecord) -> None:
        drops: dict[str, int] = {}
        reorder: dict[str, int] = {}
        held: dict[str, list[_Publication]] = {}
        history: list[_Publication] = []
        for step in plan.steps:
            t0 = log.now_ms()
            ok, matched, error = True, None, None
            if step.action == "publish":
                payload = step.payload
                if payload is None and step.payload_ref is not None:
                    if self._resolve is None:
                        raise PlanExecutionError("payload_ref used without a payload resolver")
                    payload = self._resolve(step.payload_ref)
                pub = _Publication(step, payload, self._new_id())
                history.append(pub)
                if drops.get(step.channel, 0) > 0:
                    drops[step.channel] -= 1
                    await log.append(
                        direction="dropped",
                        channel=step.channel,
                        key=step.key,
                        correlation_token=step.correlation_token,
                        message_id=pub.message_id,
                        payload=payload,
                        step_id=step.step_id,
                    )
                elif reorder.get(step.channel, 0) > 0:
                    held.setdefault(step.channel, []).append(pub)
                    if len(held[step.channel]) >= reorder[step.channel]:
                        for p in reversed(held.pop(step.channel)):
                            await self._send(log, p)
                        reorder.pop(step.channel)
                else:
                    await self._send(log, pub)
            elif step.action == "redeliver":
                original = next(
                    (
                        p
                        for p in reversed(history)
                        if p.step.channel == step.channel
                        and (
                            (step.correlation_token is not None and p.step.correlation_token == step.correlation_token)
                            or (step.correlation_token is None and (step.key is None or p.step.key == step.key))
                        )
                    ),
                    None,
                )
                if original is None:
                    ok, error = False, "nothing to redeliver on this channel"
                else:
                    await self._send(
                        log, _Publication(original.step, original.payload, original.message_id), redelivered=True
                    )
            elif step.action == "expect":
                hit = await log.wait_for(
                    lambda e, s=step: delivery_matches(e, s), after_seq=0, timeout_s=step.timeout_ms / 1000
                )
                ok, matched = hit is not None, (hit.seq if hit else None)
                if hit is None:
                    error = "no matching delivery within timeout"
            elif step.action == "delay":
                await asyncio.sleep(step.timeout_ms / 1000)
            elif step.action == "drop":
                drops[step.channel] = drops.get(step.channel, 0) + 1
            elif step.action == "reorder":
                count = 2
                if isinstance(step.payload, dict) and isinstance(step.payload.get("count"), int):
                    count = max(2, int(step.payload["count"]))
                reorder[step.channel] = count
            elif step.action == "restart_consumer":
                if self._restart is None:
                    ok, error = False, "unsupported: no consumer restart hook configured"
                    record.infra_errors.append(f"step {step.step_id}: consumer restart unsupported")
                else:
                    await self._restart(step.channel)
            record.steps.append(
                StepResult(
                    step_id=step.step_id,
                    action=step.action,
                    started_ms=t0,
                    finished_ms=log.now_ms(),
                    ok=ok,
                    matched_seq=matched,
                    error=error,
                )
            )
        for channel, pubs in list(held.items()):
            # A reorder window that never filled is flushed in arrival order (reported as not reordered).
            for p in pubs:
                await self._send(log, p)
            record.infra_errors.append(f"reorder window on {channel!r} did not fill; flushed in order")


# ------------------------------------------------------------------------------ in-memory transport
Handler = Callable[[str, dict[str, Any]], Awaitable[None]]


class InMemoryBus:
    """In-process broker used by unit tests and by the reference event fixtures.

    Consumers (``subscribe``) receive ``(channel, envelope)`` where envelope has ``key``, ``correlation_token``,
    ``message_id``, ``payload``. Deliveries to channels the transport observes are logged.
    """

    def __init__(self) -> None:
        self._subs: dict[str, list[Handler]] = {}

    def subscribe(self, channel: str, handler: Handler) -> None:
        self._subs.setdefault(channel, []).append(handler)

    def unsubscribe(self, channel: str, handler: Handler) -> None:
        self._subs[channel] = [h for h in self._subs.get(channel, []) if h != handler]

    def unsubscribe_all(self, channel: str) -> None:
        self._subs.pop(channel, None)

    async def publish(self, channel: str, envelope: dict[str, Any]) -> None:
        for handler in list(self._subs.get(channel, [])):
            await handler(channel, envelope)


class InMemoryTransport:
    def __init__(self, bus: InMemoryBus) -> None:
        self.bus = bus
        self._log: EventLog | None = None
        self._channels: list[str] = []

    async def open(self, log: EventLog, channels: Sequence[str]) -> None:
        self._log = log
        self._channels = list(channels)
        for ch in channels:
            self.bus.subscribe(ch, self._on_delivery)

    async def _on_delivery(self, channel: str, envelope: dict[str, Any]) -> None:
        assert self._log is not None
        await self._log.append(
            direction="delivered",
            channel=channel,
            key=envelope.get("key"),
            correlation_token=envelope.get("correlation_token"),
            message_id=envelope.get("message_id"),
            payload=envelope.get("payload"),
        )

    async def publish(
        self, channel: str, *, key: str | None, correlation_token: str | None, payload: Any, message_id: str
    ) -> dict[str, Any]:
        await self.bus.publish(
            channel, {"key": key, "correlation_token": correlation_token, "message_id": message_id, "payload": payload}
        )
        return {}

    async def close(self) -> None:
        for ch in self._channels:
            self.bus.unsubscribe(ch, self._on_delivery)
