# SPDX-License-Identifier: Apache-2.0
"""Sandbox fault proxy (FP-14) logic, in process on loopback with ephemeral ports (no Docker).

The upstream is a tiny asyncio HTTP/1.1 (or TCP echo) server that records what reached it; sleeps of
the proxy are recorded instead of waited for, so delays are asserted exactly and the tests stay fast.
"""

from __future__ import annotations

import asyncio
import contextlib
import json
from collections.abc import AsyncIterator
from dataclasses import dataclass, field
from typing import Any

import httpx
import pytest

from bugclone_dependencies.fault_proxy import HttpFaultProxy, TcpFaultProxy
from bugclone_dependencies.faults import FaultProfile as RuntimeProfile
from bugclone_dependencies.faults import FaultSpec, compile_fault_profile
from bugclone_dependencies.sandbox_proxy import (
    ConfigError,
    SandboxFaultProxy,
    parse_config,
    request_target,
    unit_draw,
)
from bugclone_domain.models.faults import FaultEventLog, FaultProfile


# ------------------------------------------------------------------------------------ fixtures
@dataclass
class Upstream:
    """Records (method, path) of every request that reached the service."""

    seen: list[tuple[str, str]] = field(default_factory=list)
    port: int = 0
    mode: str = "http"

    async def handle(self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        try:
            if self.mode == "tcp":
                while data := await reader.read(65536):
                    self.seen.append(("TCP", data.decode()))
                    writer.write(b"echo:" + data)
                    await writer.drain()
                return
            while True:
                try:
                    head = await reader.readuntil(b"\r\n\r\n")
                except asyncio.IncompleteReadError:
                    return
                lines = head.decode("latin-1").split("\r\n")
                method, target, _ = lines[0].split(" ")
                headers = {k.lower(): v.strip() for k, _, v in (line.partition(":") for line in lines[1:] if line)}
                body = b""
                if headers.get("transfer-encoding") == "chunked":
                    while True:
                        size = int((await reader.readuntil(b"\r\n")).split(b";")[0], 16)
                        if size == 0:
                            await reader.readuntil(b"\r\n")
                            break
                        body += (await reader.readexactly(size + 2))[:-2]
                elif "content-length" in headers:
                    body = await reader.readexactly(int(headers["content-length"]))
                self.seen.append((method, target))
                count = sum(1 for m, t in self.seen if (m, t) == (method, target))
                payload = json.dumps({"path": target, "count": count, "body": body.decode()}).encode()
                if target == "/chunked":
                    writer.write(b"HTTP/1.1 200 OK\r\nTransfer-Encoding: chunked\r\n\r\n")
                    writer.write(b"%x\r\n%s\r\n0\r\n\r\n" % (len(payload), payload))
                elif target == "/close-delimited":
                    writer.write(b"HTTP/1.1 200 OK\r\nConnection: close\r\n\r\n" + payload)
                    await writer.drain()
                    return
                else:
                    writer.write(b"HTTP/1.1 200 OK\r\nContent-Length: %d\r\n\r\n%s" % (len(payload), payload))
                await writer.drain()
                if headers.get("connection", "").lower() == "close":
                    return
        except (ConnectionError, asyncio.IncompleteReadError):
            return
        finally:
            writer.close()


@dataclass
class Rig:
    proxy: SandboxFaultProxy
    upstream: Upstream
    url: str
    port: int
    sleeps: list[float]


@contextlib.asynccontextmanager
async def rig(declared: dict[str, Any], *, upstream_mode: str = "http") -> AsyncIterator[Rig]:
    upstream = Upstream(mode=upstream_mode)
    server = await asyncio.start_server(upstream.handle, "127.0.0.1", 0)
    upstream.port = server.sockets[0].getsockname()[1]
    sleeps: list[float] = []

    async def record_sleep(seconds: float) -> None:
        sleeps.append(seconds)

    config = parse_config(compile_fault_profile(declared).model_dump(mode="json"))
    proxy = SandboxFaultProxy(config, upstream=("127.0.0.1", upstream.port), sleep=record_sleep)
    listener = await proxy.start("127.0.0.1", 0)
    port = listener.sockets[0].getsockname()[1]
    try:
        yield Rig(proxy=proxy, upstream=upstream, url=f"http://127.0.0.1:{port}", port=port, sleeps=sleeps)
    finally:
        await proxy.close()
        server.close()


def profile(*scenarios: dict[str, Any], **extra: Any) -> dict[str, Any]:
    return {"target_service": "api", "seed": 11, "scenarios": list(scenarios), **extra}


def events(r: Rig) -> list[dict[str, Any]]:
    log = r.proxy.state.log()
    FaultEventLog.model_validate(log)  # the proxy's log is a valid domain FaultEventLog
    return log["events"]


# ------------------------------------------------------------------------------------ compile + config
@pytest.mark.req("FP-14", "FT-09")
def test_compiled_profile_maps_every_scenario_and_keeps_old_documents_stable() -> None:
    declared = FaultProfile.model_validate(
        profile(
            {"kind": "delay", "delay_ms": 20, "jitter_ms": 5, "methods": ["GET"]},
            {"kind": "failure", "mode": "reset", "rate": 0.25, "path_prefix": "/orders"},
            {"kind": "retry", "fail_first_n": 2, "mode": "timeout"},
            {"kind": "duplicate", "rate": 1.0},
            {"kind": "reorder", "window": 3, "hold_ms": 40},
            direction="inbound",
        )
    )
    runtime = compile_fault_profile(declared)
    assert runtime.source_fingerprint == declared.fingerprint() and runtime.seed == 11
    assert [(f.kind, f.scenario, f.scenario_index, f.phase) for f in runtime.faults] == [
        ("latency", "delay", 0, "request"),
        ("reset", "failure", 1, "request"),
        ("retry", "retry", 2, "request"),
        ("duplicate", "duplicate", 3, "request"),
        ("reorder", "reorder", 4, "request"),
    ]
    assert runtime.faults[1].probability == 0.25 and runtime.faults[1].match_path_prefix == "/orders"
    assert runtime.faults[3].match_methods == ["GET", "PUT", "DELETE"]
    assert compile_fault_profile(declared.model_dump(mode="json")) == runtime
    outbound = compile_fault_profile(profile({"kind": "failure", "mode": "http_503", "rate": 1.0}))
    assert outbound.faults[0].kind == "error" and outbound.faults[0].phase == "response"
    # Documents of the in-process proxies never carry the sandbox fields (same fingerprint as before).
    legacy = RuntimeProfile(faults=[FaultSpec(fault_id="lat", kind="latency", latency_ms=5)])
    dumped = legacy.model_dump(mode="json")
    assert "protocol" not in dumped and "phase" not in dumped["faults"][0] and not legacy.sandbox_only
    assert runtime.sandbox_only
    with pytest.raises(ValueError, match="sandbox fault proxy"):
        HttpFaultProxy(upstream_url="http://127.0.0.1:9", profile=runtime)
    with pytest.raises(ValueError, match="sandbox fault proxy"):
        TcpFaultProxy(upstream_host="127.0.0.1", upstream_port=9, profile=runtime)


@pytest.mark.req("FP-14")
def test_proxy_config_is_validated_defensively() -> None:
    good = compile_fault_profile(profile({"kind": "delay", "delay_ms": 5})).model_dump(mode="json")
    assert parse_config(good).scenarios[0].delay_ms == 5
    for broken in (
        {**good, "schema_version": "x"},
        {**good, "source_fingerprint": None},
        {**good, "faults": []},
        {**good, "faults": [{**good["faults"][0], "kind": "bandwidth"}]},
        {**good, "faults": [{**good["faults"][0], "phase": None}]},
        {**good, "protocol": "tcp", "faults": [{**good["faults"][0], "match_methods": ["GET"]}]},
        {**good, "faults": [{**good["faults"][0], "match_methods": ["BREW"]}]},
    ):
        with pytest.raises(ConfigError):
            parse_config(broken)
    assert request_target(b"GET http://api:8000/a/b?token=x HTTP/1.1") == ("GET", "/a/b", "HTTP/1.1")
    assert request_target(b"OPTIONS * HTTP/1.1") == ("OPTIONS", None, "HTTP/1.1")


@pytest.mark.req("FP-14", "FT-09")
def test_draws_are_deterministic_per_seed_attempt_scenario_and_request() -> None:
    a = [unit_draw(11, 1, 0, "GET /x", n) for n in range(50)]
    assert a == [unit_draw(11, 1, 0, "GET /x", n) for n in range(50)]
    assert a != [unit_draw(12, 1, 0, "GET /x", n) for n in range(50)]
    assert a != [unit_draw(11, 2, 0, "GET /x", n) for n in range(50)]
    assert all(0.0 <= x < 1.0 for x in a)


# ------------------------------------------------------------------------------------ HTTP scenarios
@pytest.mark.req("FP-14", "FT-09")
async def test_inbound_delay_is_applied_and_logged() -> None:
    async with rig(profile({"kind": "delay", "delay_ms": 40, "jitter_ms": 10}, direction="inbound")) as r:
        async with httpx.AsyncClient(base_url=r.url) as client:
            for _ in range(3):
                assert (await client.get("/orders/7?token=secret-value")).status_code == 200
        evs = events(r)
    assert [e["action"] for e in evs] == ["delayed"] * 3
    assert [e["seq"] for e in evs] == [0, 1, 2]
    assert all(40 <= e["delay_ms"] <= 50 and e["status"] == 200 for e in evs)
    assert r.sleeps == [e["delay_ms"] / 1000 for e in evs]
    assert evs[0]["path"] == "/orders/7" and "token" not in json.dumps(evs)
    assert r.upstream.seen == [("GET", "/orders/7?token=secret-value")] * 3


@pytest.mark.req("FP-14", "FT-09")
async def test_inbound_503_never_reaches_the_service_but_outbound_does() -> None:
    async with rig(profile({"kind": "failure", "mode": "http_503", "rate": 1.0}, direction="inbound")) as r:
        async with httpx.AsyncClient(base_url=r.url) as client:
            assert (await client.post("/pay", json={"amount": 1})).status_code == 503
            assert (await client.post("/pay", json={"amount": 2})).status_code == 503  # same connection
        assert r.upstream.seen == []
        assert [(e["action"], e["status"]) for e in events(r)] == [("failed", 503), ("failed", 503)]
    async with rig(profile({"kind": "failure", "mode": "http_503", "rate": 1.0}, direction="outbound")) as r:
        async with httpx.AsyncClient(base_url=r.url) as client:
            assert (await client.post("/pay", json={"amount": 1})).status_code == 503
        assert r.upstream.seen == [("POST", "/pay")]  # the side effect happened before the failure


@pytest.mark.req("FP-14", "FT-09")
async def test_reset_and_timeout_failures_end_the_connection() -> None:
    async with rig(profile({"kind": "failure", "mode": "reset", "rate": 1.0}, direction="inbound")) as r:
        async with httpx.AsyncClient(base_url=r.url) as client:
            with pytest.raises(httpx.TransportError):
                await client.get("/x")
        assert [e["action"] for e in events(r)] == ["reset"] and "status" not in events(r)[0]
    async with rig(profile({"kind": "failure", "mode": "timeout", "rate": 1.0}, direction="outbound")) as r:
        async with httpx.AsyncClient(base_url=r.url, timeout=0.5) as client:
            with pytest.raises(httpx.ReadTimeout):
                await client.get("/x")
        assert [e["action"] for e in events(r)] == ["timed_out"]
        assert r.upstream.seen == [("GET", "/x")]


@pytest.mark.req("FP-14", "FT-09")
async def test_retry_fails_the_first_n_requests_per_path_and_attempt() -> None:
    async with rig(profile({"kind": "retry", "fail_first_n": 2}, direction="inbound")) as r:
        await r.proxy.control({"op": "attempt", "attempt": 1})
        async with httpx.AsyncClient(base_url=r.url) as client:
            codes = [(await client.get("/a")).status_code for _ in range(3)]
            other = (await client.get("/b")).status_code
            assert (await r.proxy.control({"op": "attempt", "attempt": 2}))["ok"]
            again = (await client.get("/a")).status_code
        evs = events(r)
    assert codes == [503, 503, 200] and other == 503 and again == 503
    assert [(e["attempt"], e["seq"], e["action"]) for e in evs] == [
        (1, 0, "failed"),
        (1, 1, "failed"),
        (1, 2, "passed"),
        (1, 3, "failed"),
        (2, 0, "failed"),
    ]


@pytest.mark.req("FP-14", "FT-10")
async def test_duplicate_delivery_repeats_only_declared_methods() -> None:
    async with rig(profile({"kind": "duplicate", "rate": 1.0})) as r:
        async with httpx.AsyncClient(base_url=r.url) as client:
            put = await client.put("/items/1", json={"qty": 2})
            post = await client.post("/items", json={"qty": 2})
        assert put.json()["count"] == 1  # the caller sees the first delivery
        assert post.status_code == 200
        assert r.upstream.seen == [("PUT", "/items/1"), ("PUT", "/items/1"), ("POST", "/items")]
        assert [(e["action"], e["method"]) for e in events(r)] == [("duplicated", "PUT")]
    async with rig(profile({"kind": "duplicate", "rate": 1.0, "only_methods": ["POST"]})) as r:
        async with httpx.AsyncClient(base_url=r.url) as client:
            await client.post("/items", json={"qty": 2})
        assert r.upstream.seen == [("POST", "/items"), ("POST", "/items")]


@pytest.mark.req("FP-14", "FT-10")
async def test_reorder_delivers_a_window_in_a_seeded_permutation() -> None:
    async def run(seed: int) -> tuple[list[str], list[dict[str, Any]]]:
        async with rig(profile({"kind": "reorder", "window": 4, "hold_ms": 2000}, seed=seed)) as r:
            async with httpx.AsyncClient(base_url=r.url) as client:
                tasks = []
                for i in range(4):
                    tasks.append(asyncio.create_task(client.get(f"/m/{i}")))
                    await asyncio.sleep(0.05)  # stable arrival order 0, 1, 2, 3
                replies = await asyncio.gather(*tasks)
            assert all(reply.status_code == 200 for reply in replies)
            return [path for _, path in r.upstream.seen], events(r)

    orders = {}
    for seed in range(1, 6):
        order, evs = await run(seed)
        assert sorted(order) == [f"/m/{i}" for i in range(4)]
        assert {e["action"] for e in evs} <= {"reordered", "passed"} and len(evs) == 4
        moved = sum(1 for e in evs if e["action"] == "reordered")
        assert moved == sum(1 for i, path in enumerate(order) if path != f"/m/{i}")
        orders[seed] = order
    assert (await run(3))[0] == orders[3]  # same seed, same delivery order
    assert any(order != [f"/m/{i}" for i in range(4)] for order in orders.values())


@pytest.mark.req("FP-14")
async def test_reorder_releases_a_partial_window_after_hold_ms() -> None:
    async with rig(profile({"kind": "reorder", "window": 5, "hold_ms": 50})) as r:
        async with httpx.AsyncClient(base_url=r.url) as client:
            reply = await asyncio.wait_for(client.get("/single"), 5)
        assert reply.status_code == 200 and [e["action"] for e in events(r)] == ["passed"]


@pytest.mark.req("FP-14", "FT-09")
async def test_rates_and_filters_are_deterministic_under_the_seed() -> None:
    async def pattern(seed: int) -> list[int]:
        declared = profile(
            {"kind": "failure", "mode": "http_503", "rate": 0.5, "methods": ["GET"], "path_prefix": "/api"},
            seed=seed,
            direction="inbound",
        )
        async with rig(declared) as r:
            await r.proxy.control({"op": "attempt", "attempt": 1})
            async with httpx.AsyncClient(base_url=r.url) as client:
                codes = [(await client.get("/api/x")).status_code for _ in range(24)]
                assert (await client.get("/health")).status_code == 200  # outside the path filter
                assert (await client.post("/api/x")).status_code == 200  # outside the method filter
            assert len(events(r)) == 24
            return codes

    first = await pattern(5)
    assert first == await pattern(5)
    assert 503 in first and 200 in first
    assert first != await pattern(6)


@pytest.mark.req("FP-14")
async def test_http_framing_is_preserved_through_the_proxy() -> None:
    async with rig(profile({"kind": "delay", "delay_ms": 1})) as r:
        async with httpx.AsyncClient(base_url=r.url) as client:
            chunked = await client.get("/chunked")

            async def body() -> AsyncIterator[bytes]:
                yield b'{"a":'
                yield b"1}"

            streamed = await client.post("/upload", content=body())
            closing = await client.get("/close-delimited")
            after = await client.get("/after")
        assert chunked.json()["path"] == "/chunked"
        assert streamed.json()["body"] == '{"a":1}'
        assert closing.json()["path"] == "/close-delimited"
        assert after.status_code == 200
        reader, writer = await asyncio.open_connection("127.0.0.1", r.port)
        writer.write(b"POST /expect HTTP/1.1\r\nHost: api\r\nContent-Length: 2\r\nExpect: 100-continue\r\n\r\n")
        await writer.drain()
        assert (await reader.readuntil(b"\r\n\r\n")).startswith(b"HTTP/1.1 100")
        writer.write(b"{}")
        await writer.drain()
        assert (await reader.readuntil(b"\r\n\r\n")).startswith(b"HTTP/1.1 200")
        writer.close()


# ------------------------------------------------------------------------------------ TCP + control
@pytest.mark.req("FP-14", "FT-09")
async def test_tcp_profile_delays_and_resets_connections() -> None:
    declared = profile({"kind": "delay", "delay_ms": 25}, protocol="tcp", direction="inbound")
    async with rig(declared, upstream_mode="tcp") as r:
        reader, writer = await asyncio.open_connection("127.0.0.1", r.port)
        writer.write(b"ping")
        await writer.drain()
        assert await reader.readexactly(9) == b"echo:ping"
        writer.close()
        assert [(e["action"], e["delay_ms"]) for e in events(r)] == [("delayed", 25)]
        assert "method" not in events(r)[0]
    declared = profile({"kind": "failure", "mode": "reset", "rate": 1.0}, protocol="tcp", direction="outbound")
    async with rig(declared, upstream_mode="tcp") as r:
        reader, writer = await asyncio.open_connection("127.0.0.1", r.port)
        writer.write(b"ping")
        await writer.drain()
        with contextlib.suppress(ConnectionError):
            assert await reader.read(100) == b""
        writer.close()
        await asyncio.sleep(0.05)
        assert [(e["action"], e["bytes"]) for e in events(r)] == [("reset", 9)]
        assert r.upstream.seen == [("TCP", "ping")]


@pytest.mark.req("FP-14", "FT-09")
async def test_event_log_is_bounded_per_attempt_and_control_ops_are_typed() -> None:
    async with rig(profile({"kind": "delay", "delay_ms": 1}, max_events=2)) as r:
        assert (await r.proxy.control({"op": "health"}))["upstream"] is True
        assert not (await r.proxy.control({"op": "attempt", "attempt": 0}))["ok"]
        assert not (await r.proxy.control({"op": "drop-tables"}))["ok"]
        await r.proxy.control({"op": "attempt", "attempt": 1})
        async with httpx.AsyncClient(base_url=r.url) as client:
            for _ in range(3):
                await client.get("/x")
            await r.proxy.control({"op": "attempt", "attempt": 2})
            await client.get("/x")
        log = (await r.proxy.control({"op": "events"}))["log"]
    parsed = FaultEventLog.model_validate(log)
    assert [(e.attempt, e.seq) for e in parsed.events] == [(1, 0), (1, 1), (2, 0)]
    assert parsed.dropped == 1 and parsed.truncated
    assert (
        parsed.profile_fingerprint
        == FaultProfile.model_validate(profile({"kind": "delay", "delay_ms": 1}, max_events=2)).fingerprint()
    )
