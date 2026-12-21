# SPDX-License-Identifier: Apache-2.0
"""FP-14 sandbox fault proxy: a small asyncio TCP/HTTP proxy that uses the Python standard library only.

The trusted runner starts it inside the sandbox network under the target service's name (callers keep
using ``<service>:<port>``) and points it at the service under a private alias. It reads one compiled
``bugclone.fault-profile.v1`` runtime document (see :func:`bugclone_dependencies.faults.compile_fault_profile`)
and applies the approved scenarios:

* ``delay``: fixed delay plus seeded jitter, before the request reaches the service (``inbound``) or
  before the response leaves the proxy (``outbound``);
* ``failure``: ``reset`` (TCP RST), ``http_503`` or ``timeout`` (silent hold) with a seeded rate;
* ``retry``: the first ``fail_first_n`` matching requests per (method, path) and attempt fail;
* ``duplicate``: the service receives the request twice; the caller sees the first response;
* ``reorder``: matching requests are buffered (``window`` requests or ``hold_ms``) and delivered to
  the service one at a time in a seeded permutation.

Every decision is a ``FaultEvent`` (no headers, bodies, query strings or credentials). Decisions are
deterministic: a request's draw depends only on the seed, the attempt, the scenario and how many
requests with the same method and path the scenario saw before it in that attempt.

The control channel is a Unix socket on the container's private tmpfs (never on the network):
``python fault_proxy.py ctl health|attempt N|events``. This file deliberately imports nothing outside
the standard library so that the ``bugclone/fault-proxy`` image is the interpreter plus this file.
"""

from __future__ import annotations

import argparse
import asyncio
import contextlib
import hashlib
import json
import os
import random
import socket
import struct
import sys
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from typing import Any

PROFILE_SCHEMA = "bugclone.fault-profile.v1"
EVENTS_SCHEMA = "bugclone.fault-events.v1"
DEFAULT_CONTROL = "/tmp/bugclone-fault-proxy.sock"  # noqa: S108 - private tmpfs of the proxy container
METHODS = frozenset({"GET", "HEAD", "OPTIONS", "POST", "PUT", "PATCH", "DELETE"})
FAIL_MODES = frozenset({"reset", "http_503", "timeout"})
MAX_HEAD = 64 * 1024
MAX_BODY = 64 * 1024 * 1024
MAX_EVENTS_CAP = 100_000
MAX_PATH = 500
TIMEOUT_HOLD_S = 300.0
IDLE_TIMEOUT_S = 120.0
UPSTREAM_TIMEOUT_S = 120.0
CONNECT_TIMEOUT_S = 15.0
HOP_BY_HOP = frozenset({"connection", "keep-alive", "proxy-connection", "expect", "te", "trailer", "upgrade"})
_KIND_BEHAVIOUR = {
    "latency": ("delay", None),
    "error": ("failure", "http_503"),
    "reset": ("failure", "reset"),
    "timeout": ("failure", "timeout"),
    "retry": ("retry", None),
    "duplicate": ("duplicate", None),
    "reorder": ("reorder", None),
}


class ConfigError(ValueError):
    """The runtime profile is not a sandbox fault-proxy profile."""


class _Closed(Exception):
    """The client connection is gone or was closed on purpose."""


# ------------------------------------------------------------------------------------ configuration
@dataclass(frozen=True)
class Scenario:
    index: int
    name: str  # domain scenario kind: delay | failure | retry | duplicate | reorder
    behaviour: str
    phase: str  # request (inbound) | response (outbound)
    methods: frozenset[str] = frozenset()
    path_prefix: str | None = None
    delay_ms: int = 0
    jitter_ms: int = 0
    mode: str = "http_503"
    rate: float = 1.0
    fail_first_n: int = 0
    window: int = 0
    hold_ms: int = 0

    def matches(self, method: str | None, path: str | None) -> bool:
        if self.methods and (method is None or method not in self.methods):
            return False
        if self.path_prefix is not None:
            return path is not None and path.startswith(self.path_prefix)
        return True


@dataclass(frozen=True)
class ProxyConfig:
    protocol: str
    seed: int
    max_events: int
    fingerprint: str
    scenarios: tuple[Scenario, ...]


def _int(value: Any, name: str, lo: int, hi: int) -> int:
    if isinstance(value, bool) or not isinstance(value, int) or not lo <= value <= hi:
        raise ConfigError(f"{name} must be an integer in [{lo}, {hi}]")
    return value


def parse_config(doc: Any) -> ProxyConfig:
    """Validate a compiled runtime profile (the runner validated it already; this is defence in depth)."""
    if not isinstance(doc, dict) or doc.get("schema_version") != PROFILE_SCHEMA:
        raise ConfigError(f"expected a {PROFILE_SCHEMA} document")
    protocol = doc.get("protocol") or "http"
    if protocol not in ("http", "tcp"):
        raise ConfigError("protocol must be http or tcp")
    seed = _int(doc.get("seed", 0), "seed", 0, 2**63 - 1)
    max_events = _int(doc.get("max_events") or 1000, "max_events", 1, MAX_EVENTS_CAP)
    fingerprint = str(doc.get("source_fingerprint") or "")
    if not (fingerprint.startswith("sha256:") and len(fingerprint) == 71):
        raise ConfigError("source_fingerprint must be the sha256 fingerprint of the approved FaultProfile")
    faults = doc.get("faults")
    if not isinstance(faults, list) or not 1 <= len(faults) <= 16:
        raise ConfigError("a sandbox profile has 1-16 faults")
    scenarios: list[Scenario] = []
    for raw in faults:
        if not isinstance(raw, dict) or raw.get("kind") not in _KIND_BEHAVIOUR:
            raise ConfigError("unsupported fault kind for the sandbox proxy")
        if not raw.get("enabled", True):
            continue
        behaviour, fixed_mode = _KIND_BEHAVIOUR[raw["kind"]]
        phase = raw.get("phase")
        if phase not in ("request", "response"):
            raise ConfigError("sandbox faults need phase request or response")
        methods = raw.get("match_methods") or []
        if not isinstance(methods, list) or any(m not in METHODS for m in methods):
            raise ConfigError("match_methods must list HTTP methods")
        prefix = raw.get("match_path_prefix")
        if prefix is not None and (not isinstance(prefix, str) or not prefix.startswith("/")):
            raise ConfigError("match_path_prefix must start with /")
        mode = fixed_mode or raw.get("retry_mode") or "http_503"
        if mode not in FAIL_MODES:
            raise ConfigError("unknown failure mode")
        if raw["kind"] == "error" and raw.get("error_status", 503) != 503:
            raise ConfigError("the sandbox proxy injects HTTP 503 only")
        probability = raw.get("probability", 1.0)
        if not isinstance(probability, int | float) or not 0.0 <= float(probability) <= 1.0:
            raise ConfigError("probability must be in [0, 1]")
        scenario = Scenario(
            index=_int(raw.get("scenario_index"), "scenario_index", 0, 15),
            name=str(raw.get("scenario") or behaviour),
            behaviour=behaviour,
            phase=phase,
            methods=frozenset(methods),
            path_prefix=prefix,
            delay_ms=_int(raw.get("latency_ms", 0), "latency_ms", 0, 60_000),
            jitter_ms=_int(raw.get("jitter_ms", 0), "jitter_ms", 0, 60_000),
            mode=mode,
            rate=float(probability),
            fail_first_n=_int(raw.get("fail_first_n") or 0, "fail_first_n", 0, 10),
            window=_int(raw.get("window") or 0, "window", 0, 16),
            hold_ms=_int(raw.get("hold_ms", 0), "hold_ms", 0, 300_000),
        )
        if scenario.name not in ("delay", "failure", "retry", "duplicate", "reorder"):
            raise ConfigError("unknown scenario name")
        if protocol == "tcp" and (
            behaviour not in ("delay", "failure")
            or (behaviour == "failure" and scenario.mode == "http_503")
            or scenario.methods
            or scenario.path_prefix is not None
        ):
            raise ConfigError("a tcp profile allows delay and reset/timeout failures without filters only")
        if behaviour == "retry" and scenario.fail_first_n < 1:
            raise ConfigError("retry needs fail_first_n >= 1")
        if behaviour == "reorder" and scenario.window < 2:
            raise ConfigError("reorder needs window >= 2")
        scenarios.append(scenario)
    return ProxyConfig(
        protocol=protocol,
        seed=seed,
        max_events=max_events,
        fingerprint=fingerprint,
        scenarios=tuple(sorted(scenarios, key=lambda s: s.index)),
    )


# ------------------------------------------------------------------------------------ state and events
def unit_draw(seed: int, attempt: int | None, index: int, key: str, n: int, salt: str = "draw") -> float:
    """Deterministic uniform draw in [0, 1) for one decision."""
    digest = hashlib.sha256(f"{seed}|{attempt or 0}|{index}|{key}|{n}|{salt}".encode()).digest()
    return int.from_bytes(digest[:8], "big") / 2**64


@dataclass
class _Batch:
    number: int
    entries: list[_ReorderTicket] = field(default_factory=list)
    released: bool = False
    timer: asyncio.TimerHandle | None = None


@dataclass
class _ReorderTicket:
    arrival: int
    turn: asyncio.Future[bool]
    done: asyncio.Event


class FaultState:
    """Per-proxy decision state: attempt counters, the bounded event log and reorder batches."""

    def __init__(self, config: ProxyConfig, clock: Callable[[], float]) -> None:
        self.config = config
        self.clock = clock
        self.attempt: int | None = None
        self.started = clock()
        self.events: list[dict[str, Any]] = []
        self.dropped = 0
        self._seq: dict[int, int] = {}
        self._kept: dict[int, int] = {}
        self._seen: dict[tuple[int, str], int] = {}
        self._failures: dict[tuple[int, str], int] = {}
        self._batches: dict[int, _Batch] = {}
        self._batch_numbers: dict[int, int] = {}
        self.connections = 0

    # -- attempts
    def begin_attempt(self, attempt: int) -> None:
        if attempt < 1:
            raise ValueError("attempt numbers start at 1")
        for index in list(self._batches):
            self._release(index)
        self.attempt = attempt
        self.started = self.clock()
        self._seen.clear()
        self._failures.clear()
        self._batch_numbers.clear()
        self.connections = 0

    def at_ms(self) -> int:
        return max(0, int((self.clock() - self.started) * 1000))

    # -- decisions
    def occurrence(self, scenario: Scenario, key: str) -> int:
        slot = (scenario.index, key)
        n = self._seen.get(slot, 0)
        self._seen[slot] = n + 1
        return n

    def draw(self, scenario: Scenario, key: str, n: int, salt: str = "draw") -> float:
        return unit_draw(self.config.seed, self.attempt, scenario.index, key, n, salt)

    def delay_ms(self, scenario: Scenario, key: str, n: int) -> int:
        if scenario.jitter_ms <= 0:
            return scenario.delay_ms
        jitter = int(self.draw(scenario, key, n, "jitter") * (scenario.jitter_ms + 1))
        return scenario.delay_ms + min(jitter, scenario.jitter_ms)

    def retry_fails(self, scenario: Scenario, key: str) -> bool:
        slot = (scenario.index, key)
        used = self._failures.get(slot, 0)
        if used < scenario.fail_first_n:
            self._failures[slot] = used + 1
            return True
        return False

    def record(self, event: dict[str, Any], attempt: int | None) -> None:
        """Append one decision; at most ``max_events`` per attempt are kept, the rest are counted."""
        bucket = attempt or 0
        if self._kept.get(bucket, 0) >= self.config.max_events:
            self.dropped += 1
            return
        self._kept[bucket] = self._kept.get(bucket, 0) + 1
        seq = self._seq.get(bucket, 0)
        self._seq[bucket] = seq + 1
        clean = {k: v for k, v in {**event, "seq": seq, "attempt": attempt}.items() if v is not None}
        self.events.append(clean)

    def log(self) -> dict[str, Any]:
        events = sorted(self.events, key=lambda e: (e.get("attempt") or 0, e["seq"]))
        return {
            "schema_version": EVENTS_SCHEMA,
            "profile_fingerprint": self.config.fingerprint,
            "events": events,
            "dropped": self.dropped,
            "truncated": self.dropped > 0,
        }

    # -- reorder batches
    def reorder_ticket(self, scenario: Scenario) -> _ReorderTicket:
        loop = asyncio.get_running_loop()
        batch = self._batches.get(scenario.index)
        if batch is None or batch.released:
            number = self._batch_numbers.get(scenario.index, 0)
            self._batch_numbers[scenario.index] = number + 1
            batch = _Batch(number=number)
            self._batches[scenario.index] = batch
            batch.timer = loop.call_later(scenario.hold_ms / 1000, self._release, scenario.index)
        ticket = _ReorderTicket(arrival=len(batch.entries), turn=loop.create_future(), done=asyncio.Event())
        batch.entries.append(ticket)
        if len(batch.entries) >= scenario.window:
            self._release(scenario.index)
        return ticket

    def _release(self, index: int) -> None:
        batch = self._batches.pop(index, None)
        if batch is None or batch.released:
            return
        batch.released = True
        if batch.timer is not None:
            batch.timer.cancel()
        order = list(range(len(batch.entries)))
        if len(order) > 1:
            digest = hashlib.sha256(f"{self.config.seed}|{self.attempt or 0}|{index}|batch|{batch.number}".encode())
            random.Random(int.from_bytes(digest.digest()[:8], "big")).shuffle(order)  # noqa: S311 - seeded order
        asyncio.get_running_loop().create_task(self._deliver(batch, order))

    @staticmethod
    async def _deliver(batch: _Batch, order: list[int]) -> None:
        moved = len(order) > 1
        for position, arrival in enumerate(order):
            ticket = batch.entries[arrival]
            if not ticket.turn.done():
                ticket.turn.set_result(moved and position != arrival)
            with contextlib.suppress(TimeoutError):
                await asyncio.wait_for(ticket.done.wait(), UPSTREAM_TIMEOUT_S + CONNECT_TIMEOUT_S)


# ------------------------------------------------------------------------------------ HTTP framing
@dataclass
class HttpMessage:
    start: bytes
    headers: list[tuple[bytes, bytes]]
    body: bytes = b""
    framed: bool = True  # False: close-delimited response body

    def header(self, name: str) -> bytes | None:
        wanted = name.lower().encode()
        for key, value in reversed(self.headers):
            if key.lower() == wanted:
                return value
        return None

    def tokens(self, name: str) -> set[str]:
        wanted = name.lower().encode()
        found: set[str] = set()
        for key, value in self.headers:
            if key.lower() == wanted:
                found |= {t.strip().lower() for t in value.decode("latin-1").split(",") if t.strip()}
        return found


class HttpError(Exception):
    def __init__(self, status: int) -> None:
        super().__init__(status)
        self.status = status


async def read_head(reader: asyncio.StreamReader) -> tuple[bytes, list[tuple[bytes, bytes]]] | None:
    try:
        raw = await reader.readuntil(b"\r\n\r\n")
    except asyncio.IncompleteReadError as exc:
        if exc.partial.strip():
            raise HttpError(400) from None
        return None
    except asyncio.LimitOverrunError:
        raise HttpError(431) from None
    lines = raw[:-4].split(b"\r\n")
    headers: list[tuple[bytes, bytes]] = []
    for line in lines[1:]:
        if not line or line[:1] in (b" ", b"\t") or b":" not in line:
            raise HttpError(400)
        key, _, value = line.partition(b":")
        if not key or key != key.strip():
            raise HttpError(400)
        headers.append((key, value.strip()))
    return lines[0], headers


async def read_chunked(reader: asyncio.StreamReader) -> bytes:
    parts: list[bytes] = []
    total = 0
    while True:
        line = await reader.readuntil(b"\r\n")
        try:
            size = int(line.split(b";", 1)[0].strip(), 16)
        except ValueError:
            raise HttpError(400) from None
        parts.append(line)
        if size == 0:
            while True:
                trailer = await reader.readuntil(b"\r\n")
                parts.append(trailer)
                if trailer == b"\r\n":
                    return b"".join(parts)
        total += size
        if total > MAX_BODY:
            raise HttpError(413)
        parts.append(await reader.readexactly(size + 2))


async def read_body(reader: asyncio.StreamReader, message: HttpMessage, *, response_to: str | None = None) -> None:
    """Read the body of ``message`` as framed on the wire (chunked framing is kept as is)."""
    if response_to is not None:
        status = _status_of(message.start)
        if response_to == "HEAD" or status in (204, 304) or 100 <= status < 200:
            return
    if "chunked" in message.tokens("transfer-encoding"):
        message.body = await read_chunked(reader)
        return
    lengths = {v.strip() for k, v in message.headers if k.lower() == b"content-length"}
    if len(lengths) > 1:
        raise HttpError(400)
    if lengths:
        raw = lengths.pop()
        if not raw.isdigit():
            raise HttpError(400)
        length = int(raw)
        if length > MAX_BODY:
            raise HttpError(413)
        message.body = await reader.readexactly(length)
        return
    if response_to is not None:
        data = bytearray()
        while chunk := await reader.read(65536):
            data += chunk
            if len(data) > MAX_BODY:
                raise HttpError(502)
        message.body = bytes(data)
        message.framed = False


def _status_of(start: bytes) -> int:
    parts = start.split(b" ", 2)
    if len(parts) < 2 or not parts[0].startswith(b"HTTP/") or not parts[1].isdigit():
        raise HttpError(502)
    return int(parts[1])


def request_target(start: bytes) -> tuple[str, str | None, str]:
    """(method, service-relative path without query or fragment, HTTP version) of a request line."""
    parts = start.split(b" ")
    if len(parts) != 3 or not parts[2].startswith(b"HTTP/1."):
        raise HttpError(400)
    method = parts[0].decode("ascii", errors="replace")
    target = parts[1].decode("latin-1")
    if target.startswith(("http://", "https://")):
        rest = target.split("://", 1)[1]
        target = "/" + rest.split("/", 1)[1] if "/" in rest else "/"
    path = target.split("?", 1)[0].split("#", 1)[0]
    return method, (path[:MAX_PATH] if path.startswith("/") else None), parts[2].decode("ascii")


def serialize(start: bytes, headers: list[tuple[bytes, bytes]], body: bytes) -> bytes:
    lines = [start, *(k + b": " + v for k, v in headers)]
    return b"\r\n".join(lines) + b"\r\n\r\n" + body


# ------------------------------------------------------------------------------------ the proxy
@dataclass
class _Exchange:
    method: str | None
    path: str | None
    attempt: int | None
    decisions: list[dict[str, Any]] = field(default_factory=list)
    status: int | None = None

    def decide(self, state: FaultState, scenario: Scenario, action: str, **extra: Any) -> None:
        self.decisions.append(
            {
                "at_ms": state.at_ms(),
                "scenario": scenario.name,
                "scenario_index": scenario.index,
                "action": action,
                "method": self.method if self.method in METHODS else None,
                "path": self.path,
                **extra,
            }
        )

    def flush(self, state: FaultState) -> None:
        for decision in self.decisions:
            if decision["action"] in ("passed", "delayed", "duplicated", "reordered") and self.status is not None:
                decision.setdefault("status", self.status)
            state.record(decision, self.attempt)
        self.decisions.clear()


class SandboxFaultProxy:
    """One listening proxy in front of ``upstream`` (``host``, ``port``)."""

    def __init__(
        self,
        config: ProxyConfig,
        *,
        upstream: tuple[str, int],
        clock: Callable[[], float] | None = None,
        sleep: Callable[[float], Awaitable[None]] | None = None,
    ) -> None:
        self.config = config
        self.upstream = upstream
        self._clock = clock
        self.sleep = sleep or asyncio.sleep
        self._state: FaultState | None = None
        self._server: asyncio.Server | None = None

    @property
    def state(self) -> FaultState:
        if self._state is None:
            self._state = FaultState(self.config, self._clock or asyncio.get_running_loop().time)
        return self._state

    async def start(self, host: str, port: int) -> asyncio.Server:
        handler = self._handle_http if self.config.protocol == "http" else self._handle_tcp
        self._server = await asyncio.start_server(handler, host, port, limit=MAX_HEAD)
        _ = self.state
        return self._server

    async def close(self) -> None:
        if self._server is not None:
            self._server.close()
            with contextlib.suppress(Exception):
                await self._server.wait_closed()

    # -- control
    async def control(self, request: dict[str, Any]) -> dict[str, Any]:
        op = request.get("op")
        if op == "health":
            return {"ok": True, "attempt": self.state.attempt, "upstream": await self._upstream_reachable()}
        if op == "attempt":
            attempt = request.get("attempt")
            if isinstance(attempt, bool) or not isinstance(attempt, int) or attempt < 1:
                return {"ok": False, "error": "attempt must be a positive integer"}
            self.state.begin_attempt(attempt)
            return {"ok": True, "attempt": attempt}
        if op == "events":
            return {"ok": True, "log": self.state.log()}
        return {"ok": False, "error": "unknown op"}

    async def _upstream_reachable(self) -> bool:
        try:
            _, writer = await asyncio.wait_for(asyncio.open_connection(*self.upstream), 3)
        except (OSError, TimeoutError):
            return False
        writer.close()
        with contextlib.suppress(Exception):
            await writer.wait_closed()
        return True

    # -- shared fault actions
    @staticmethod
    def _reset(writer: asyncio.StreamWriter) -> None:
        sock = writer.get_extra_info("socket")
        if sock is not None:
            with contextlib.suppress(OSError):
                sock.setsockopt(socket.SOL_SOCKET, socket.SO_LINGER, struct.pack("ii", 1, 0))
        writer.transport.abort()

    async def _hold(self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        """Silent hold: no response until the caller gives up (or the hold cap passes)."""
        with contextlib.suppress(Exception):
            async with asyncio.timeout(TIMEOUT_HOLD_S):
                while await reader.read(65536):
                    pass
        writer.transport.abort()

    # -- HTTP
    async def _handle_http(self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        try:
            while True:
                try:
                    async with asyncio.timeout(IDLE_TIMEOUT_S):
                        head = await read_head(reader)
                except TimeoutError:
                    break
                if head is None:
                    break
                keep_open = await self._http_request(reader, writer, *head)
                if not keep_open:
                    break
        except _Closed:
            return
        except HttpError as err:
            with contextlib.suppress(Exception):
                writer.write(_plain_response(err.status, close=True))
                await writer.drain()
        except (ConnectionError, asyncio.IncompleteReadError, asyncio.LimitOverrunError):
            pass
        with contextlib.suppress(Exception):
            writer.close()
            await writer.wait_closed()

    async def _http_request(
        self,
        reader: asyncio.StreamReader,
        writer: asyncio.StreamWriter,
        start: bytes,
        headers: list[tuple[bytes, bytes]],
    ) -> bool:
        method, path, version = request_target(start)
        request = HttpMessage(start=start, headers=headers)
        if method == "CONNECT":
            raise HttpError(405)
        if "100-continue" in request.tokens("expect"):
            writer.write(b"HTTP/1.1 100 Continue\r\n\r\n")
            await writer.drain()
        await read_body(reader, request)
        state = self.state
        exchange = _Exchange(method=method, path=path, attempt=state.attempt)
        keep_alive = version == "HTTP/1.1" and "close" not in request.tokens("connection")
        upgrade = bool(request.header("upgrade")) and "upgrade" in request.tokens("connection")
        key = f"{method} {path or ''}"
        matched = [s for s in self.config.scenarios if s.matches(method, path)]
        ticket: _ReorderTicket | None = None
        try:
            if not upgrade:
                ticket = await self._reorder(state, exchange, matched, key)
            for scenario in matched:
                if scenario.phase == "request" and scenario.behaviour in ("delay", "failure", "retry"):
                    if not await self._apply(state, exchange, scenario, key, reader, writer, keep_alive):
                        return keep_alive
            wire = _upstream_request(request, upgrade=upgrade)
            if upgrade:
                exchange.flush(state)
                await self._relay_upgrade(reader, writer, wire)
                return False
            duplicate = self._duplicate(state, exchange, matched, key)
            response = await self._forward(wire, method, copies=2 if duplicate else 1)
            if response is None:
                exchange.flush(state)
                self._reset(writer)
                raise _Closed
        finally:
            if ticket is not None:
                ticket.done.set()
        exchange.status = _status_of(response.start)
        for scenario in matched:
            if scenario.phase == "response" and scenario.behaviour in ("delay", "failure", "retry"):
                if not await self._apply(state, exchange, scenario, key, reader, writer, keep_alive):
                    return keep_alive
        exchange.flush(state)
        writer.write(_client_response(response, keep_alive=keep_alive))
        await writer.drain()
        return keep_alive and response.framed

    async def _reorder(
        self, state: FaultState, exchange: _Exchange, matched: list[Scenario], key: str
    ) -> _ReorderTicket | None:
        ticket: _ReorderTicket | None = None
        for scenario in matched:
            if scenario.behaviour != "reorder":
                continue
            if ticket is not None:
                exchange.decide(state, scenario, "passed")  # one reorder window per request
                continue
            state.occurrence(scenario, key)
            ticket = state.reorder_ticket(scenario)
            moved = await ticket.turn
            exchange.decide(state, scenario, "reordered" if moved else "passed")
        return ticket

    def _duplicate(self, state: FaultState, exchange: _Exchange, matched: list[Scenario], key: str) -> bool:
        duplicate = False
        for scenario in matched:
            if scenario.behaviour != "duplicate":
                continue
            n = state.occurrence(scenario, key)
            fires = not duplicate and state.draw(scenario, key, n) < scenario.rate
            exchange.decide(state, scenario, "duplicated" if fires else "passed")
            duplicate = duplicate or fires
        return duplicate

    async def _apply(
        self,
        state: FaultState,
        exchange: _Exchange,
        scenario: Scenario,
        key: str,
        reader: asyncio.StreamReader,
        writer: asyncio.StreamWriter,
        keep_alive: bool,
    ) -> bool:
        """Apply one delay/failure/retry decision. ``False``: the request was answered with an injected
        503 (the connection stays usable when the caller keeps it alive); reset and timeout end the
        connection (:class:`_Closed`)."""
        n = state.occurrence(scenario, key)
        if scenario.behaviour == "delay":
            delay = state.delay_ms(scenario, key, n)
            exchange.decide(state, scenario, "delayed", delay_ms=delay)
            await self.sleep(delay / 1000)
            return True
        if scenario.behaviour == "failure":
            fires = state.draw(scenario, key, n) < scenario.rate
        else:
            fires = state.retry_fails(scenario, key)
        if not fires:
            exchange.decide(state, scenario, "passed")
            return True
        if scenario.mode == "http_503":
            exchange.status = 503
            exchange.decide(state, scenario, "failed", status=503)
            exchange.flush(state)
            writer.write(_plain_response(503, close=not keep_alive))
            await writer.drain()
            return False
        exchange.status = None
        if scenario.mode == "reset":
            exchange.decide(state, scenario, "reset")
            exchange.flush(state)
            self._reset(writer)
            raise _Closed
        exchange.decide(state, scenario, "timed_out")
        exchange.flush(state)
        await self._hold(reader, writer)
        raise _Closed

    async def _forward(self, wire: bytes, method: str, *, copies: int) -> HttpMessage | None:
        first: HttpMessage | None = None
        for copy in range(copies):
            try:
                response = await self._exchange_once(wire, method)
            except (OSError, TimeoutError, asyncio.IncompleteReadError, HttpError):
                if copy == 0:
                    return None
                continue
            if first is None:
                first = response
        return first

    async def _exchange_once(self, wire: bytes, method: str) -> HttpMessage:
        reader, writer = await asyncio.wait_for(
            asyncio.open_connection(*self.upstream, limit=MAX_HEAD), CONNECT_TIMEOUT_S
        )
        try:
            writer.write(wire)
            await writer.drain()
            async with asyncio.timeout(UPSTREAM_TIMEOUT_S):
                while True:
                    head = await read_head(reader)
                    if head is None:
                        raise HttpError(502)
                    response = HttpMessage(start=head[0], headers=head[1])
                    status = _status_of(response.start)
                    if 100 <= status < 200 and status != 101:
                        continue
                    await read_body(reader, response, response_to=method)
                    return response
        finally:
            writer.close()
            with contextlib.suppress(Exception):
                await writer.wait_closed()

    async def _relay_upgrade(self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter, wire: bytes) -> None:
        try:
            up_reader, up_writer = await asyncio.wait_for(asyncio.open_connection(*self.upstream), CONNECT_TIMEOUT_S)
        except (OSError, TimeoutError):
            self._reset(writer)
            raise _Closed from None
        up_writer.write(wire)
        await up_writer.drain()
        await _pipe_both(reader, writer, up_reader, up_writer)
        raise _Closed

    # -- TCP
    async def _handle_tcp(self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        state = self.state
        n = state.connections
        state.connections += 1
        attempt = state.attempt
        key = "tcp"
        inbound = [s for s in self.config.scenarios if s.phase == "request"]
        outbound = [s for s in self.config.scenarios if s.phase == "response"]

        def record(scenario: Scenario, action: str, **extra: Any) -> None:
            state.record(
                {
                    "at_ms": state.at_ms(),
                    "scenario": scenario.name,
                    "scenario_index": scenario.index,
                    "action": action,
                    **extra,
                },
                attempt,
            )

        try:
            for scenario in inbound:
                if scenario.behaviour == "delay":
                    delay = state.delay_ms(scenario, key, n)
                    record(scenario, "delayed", delay_ms=delay, bytes=0)
                    await self.sleep(delay / 1000)
                elif state.draw(scenario, key, n) < scenario.rate:
                    if scenario.mode == "reset":
                        record(scenario, "reset", bytes=0)
                        self._reset(writer)
                    else:
                        record(scenario, "timed_out", bytes=0)
                        await self._hold(reader, writer)
                    return
                else:
                    record(scenario, "passed", bytes=0)
            try:
                up_reader, up_writer = await asyncio.wait_for(
                    asyncio.open_connection(*self.upstream), CONNECT_TIMEOUT_S
                )
            except (OSError, TimeoutError):
                self._reset(writer)
                return
            decided: list[bool] = [False]

            async def on_first_response(chunk: bytes) -> bool:
                """Outbound decisions on the first server chunk; ``False`` drops the connection."""
                if decided[0]:
                    return True
                decided[0] = True
                for scenario in outbound:
                    if scenario.behaviour == "delay":
                        delay = state.delay_ms(scenario, key, n)
                        record(scenario, "delayed", delay_ms=delay, bytes=len(chunk))
                        await self.sleep(delay / 1000)
                    elif state.draw(scenario, key, n) < scenario.rate:
                        if scenario.mode == "reset":
                            record(scenario, "reset", bytes=len(chunk))
                            self._reset(writer)
                        else:
                            record(scenario, "timed_out", bytes=len(chunk))
                            up_writer.close()
                            await self._hold(reader, writer)
                        return False
                    else:
                        record(scenario, "passed", bytes=len(chunk))
                return True

            await _pipe_both(reader, writer, up_reader, up_writer, on_first_response=on_first_response)
        except (ConnectionError, OSError):
            pass
        finally:
            with contextlib.suppress(Exception):
                writer.close()


async def _pipe_both(
    client_reader: asyncio.StreamReader,
    client_writer: asyncio.StreamWriter,
    up_reader: asyncio.StreamReader,
    up_writer: asyncio.StreamWriter,
    *,
    on_first_response: Callable[[bytes], Awaitable[bool]] | None = None,
) -> None:
    async def pump(src: asyncio.StreamReader, dst: asyncio.StreamWriter, inspect: bool) -> None:
        try:
            while chunk := await src.read(65536):
                if inspect and on_first_response is not None and not await on_first_response(chunk):
                    return
                dst.write(chunk)
                await dst.drain()
        except (ConnectionError, OSError):
            return
        finally:
            with contextlib.suppress(Exception):
                if dst.can_write_eof():
                    dst.write_eof()

    tasks = [
        asyncio.ensure_future(pump(client_reader, up_writer, False)),
        asyncio.ensure_future(pump(up_reader, client_writer, True)),
    ]
    try:
        await asyncio.wait(tasks, return_when=asyncio.FIRST_COMPLETED)
        await asyncio.wait(tasks, timeout=IDLE_TIMEOUT_S)
    finally:
        for task in tasks:
            task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)
        for w in (up_writer, client_writer):
            with contextlib.suppress(Exception):
                w.close()


def _upstream_request(request: HttpMessage, *, upgrade: bool) -> bytes:
    if upgrade:
        headers = [(k, v) for k, v in request.headers if k.lower() != b"expect"]
        return serialize(request.start, headers, request.body)
    headers = [(k, v) for k, v in request.headers if k.lower().decode("latin-1") not in HOP_BY_HOP]
    headers.append((b"Connection", b"close"))
    return serialize(request.start, headers, request.body)


def _client_response(response: HttpMessage, *, keep_alive: bool) -> bytes:
    headers = [(k, v) for k, v in response.headers if k.lower().decode("latin-1") not in ("connection", "keep-alive")]
    if not response.framed:
        headers = [(k, v) for k, v in headers if k.lower() != b"content-length"]
        headers.append((b"Content-Length", str(len(response.body)).encode()))
    headers.append((b"Connection", b"keep-alive" if keep_alive else b"close"))
    return serialize(response.start, headers, response.body)


_REASONS = {
    400: "Bad Request",
    405: "Method Not Allowed",
    413: "Content Too Large",
    431: "Request Header Fields Too Large",
    502: "Bad Gateway",
    503: "Service Unavailable",
}


def _plain_response(status: int, *, close: bool) -> bytes:
    reason = _REASONS.get(status, "Error")
    connection = b"close" if close else b"keep-alive"
    return f"HTTP/1.1 {status} {reason}\r\nContent-Length: 0\r\n".encode() + b"Connection: " + connection + b"\r\n\r\n"


# ------------------------------------------------------------------------------------ control + CLI
async def serve_control(proxy: SandboxFaultProxy, path: str) -> asyncio.AbstractServer:
    async def handle(reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        try:
            line = await asyncio.wait_for(reader.readline(), 10)
            try:
                request = json.loads(line or b"{}")
            except ValueError:
                request = {}
            response = await proxy.control(request if isinstance(request, dict) else {})
            writer.write(json.dumps(response, separators=(",", ":")).encode() + b"\n")
            await writer.drain()
        finally:
            writer.close()

    with contextlib.suppress(FileNotFoundError):
        os.unlink(path)
    server: asyncio.AbstractServer = await asyncio.start_unix_server(handle, path=path)  # type: ignore[attr-defined,unused-ignore]
    os.chmod(path, 0o600)
    return server


async def control_request(path: str, request: dict[str, Any]) -> dict[str, Any]:
    reader, writer = await asyncio.wait_for(asyncio.open_unix_connection(path), 10)  # type: ignore[attr-defined,unused-ignore]
    writer.write(json.dumps(request).encode() + b"\n")
    await writer.drain()
    line = await asyncio.wait_for(reader.readline(), 60)
    writer.close()
    data = json.loads(line or b"{}")
    return data if isinstance(data, dict) else {"ok": False, "error": "bad control response"}


def _address(value: str) -> tuple[str, int]:
    host, _, port = value.rpartition(":")
    if not host or not port.isdigit() or not 0 < int(port) < 65536:
        raise argparse.ArgumentTypeError("expected HOST:PORT")
    return host, int(port)


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="fault_proxy.py", description="BugClone sandbox fault proxy (FP-14)")
    sub = parser.add_subparsers(dest="command", required=True)
    serve = sub.add_parser("serve", help="run the proxy")
    serve.add_argument("--listen", type=_address, required=True)
    serve.add_argument("--upstream", type=_address, required=True)
    serve.add_argument("--profile-json", required=True, help="compiled bugclone.fault-profile.v1 document")
    serve.add_argument("--control", default=DEFAULT_CONTROL)
    ctl = sub.add_parser("ctl", help="talk to a running proxy over its control socket")
    ctl.add_argument("op", choices=["health", "attempt", "events"])
    ctl.add_argument("attempt", nargs="?", type=int)
    ctl.add_argument("--control", default=DEFAULT_CONTROL)
    return parser


async def _serve(args: argparse.Namespace) -> int:
    try:
        config = parse_config(json.loads(args.profile_json))
    except (ValueError, ConfigError) as exc:
        print(f"invalid fault profile: {exc}", file=sys.stderr)
        return 2
    proxy = SandboxFaultProxy(config, upstream=args.upstream)
    server = await proxy.start(*args.listen)
    control = await serve_control(proxy, args.control)
    print(json.dumps({"listening": list(args.listen), "protocol": config.protocol}), flush=True)
    try:
        async with server, control:
            await asyncio.gather(server.serve_forever(), control.serve_forever())
    except asyncio.CancelledError:
        pass
    return 0


def main(argv: list[str] | None = None) -> int:
    args = _parser().parse_args(argv)
    if args.command == "serve":
        return asyncio.run(_serve(args))
    request: dict[str, Any] = {"op": args.op}
    if args.op == "attempt":
        if args.attempt is None:
            print("attempt needs a number", file=sys.stderr)
            return 2
        request["attempt"] = args.attempt
    try:
        response = asyncio.run(control_request(args.control, request))
    except (OSError, TimeoutError, ValueError) as exc:
        print(json.dumps({"ok": False, "error": type(exc).__name__}))
        return 1
    print(json.dumps(response, separators=(",", ":")))
    return 0 if response.get("ok") else 1


if __name__ == "__main__":
    raise SystemExit(main())
