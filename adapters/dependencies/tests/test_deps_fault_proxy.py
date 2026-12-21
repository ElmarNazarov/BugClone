# SPDX-License-Identifier: Apache-2.0
from __future__ import annotations

import asyncio
import contextlib
import time
from collections.abc import AsyncIterator

import httpx
import pytest
from pydantic import ValidationError

from bugclone_dependencies.fault_proxy import (
    CONTROL_TOKEN_HEADER,
    FaultControlServer,
    HttpFaultProxy,
    TcpFaultProxy,
)
from bugclone_dependencies.faults import FaultInjector, FaultProfile, FaultSpec
from bugclone_dependencies.http_stub import StubServer
from bugclone_dependencies.stubs import StubSet
from bugclone_domain.errors import PolicyDeniedError

TOKEN = "fault-token"


@contextlib.asynccontextmanager
async def echo_server() -> AsyncIterator[int]:
    async def handle(reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        try:
            while data := await reader.read(65536):
                writer.write(data)
                await writer.drain()
        except ConnectionError:
            pass
        finally:
            writer.close()

    server = await asyncio.start_server(handle, "127.0.0.1", 0)
    try:
        yield int(server.sockets[0].getsockname()[1])
    finally:
        server.close()
        await server.wait_closed()


async def roundtrip(port: int, payload: bytes, *, read_timeout_s: float = 3.0) -> bytes:
    reader, writer = await asyncio.open_connection("127.0.0.1", port)
    try:
        writer.write(payload)
        await writer.drain()
        got = b""
        while len(got) < len(payload):
            chunk = await asyncio.wait_for(reader.read(65536), timeout=read_timeout_s)
            if not chunk:
                raise ConnectionResetError("closed")
            got += chunk
        return got
    finally:
        writer.close()


def profile(*faults: dict, seed: int = 0) -> FaultProfile:
    return FaultProfile.model_validate({"profile_id": "t", "seed": seed, "faults": list(faults)})


@pytest.mark.req("FP-14")
async def test_tcp_proxy_relays_without_faults() -> None:
    async with echo_server() as port, TcpFaultProxy(upstream_host="127.0.0.1", upstream_port=port) as proxy:
        assert await roundtrip(proxy.port, b"hello world") == b"hello world"
        assert proxy.injector.stats.bytes_upstream == 11 and proxy.injector.stats.bytes_downstream == 11


@pytest.mark.req("FP-14")
async def test_tcp_latency_and_bandwidth() -> None:
    async with echo_server() as port:
        slow = profile({"fault_id": "lat", "kind": "latency", "latency_ms": 150, "direction": "upstream"})
        async with TcpFaultProxy(upstream_host="127.0.0.1", upstream_port=port, profile=slow) as proxy:
            t0 = time.monotonic()
            assert await roundtrip(proxy.port, b"ping") == b"ping"
            assert time.monotonic() - t0 >= 0.14
        narrow = profile(
            {"fault_id": "bw", "kind": "bandwidth", "bandwidth_bytes_per_s": 4000, "direction": "downstream"}
        )
        async with TcpFaultProxy(upstream_host="127.0.0.1", upstream_port=port, profile=narrow) as proxy:
            t0 = time.monotonic()
            assert await roundtrip(proxy.port, b"x" * 2000) == b"x" * 2000
            assert time.monotonic() - t0 >= 0.4


@pytest.mark.req("FP-14")
async def test_tcp_reset_after_bytes_and_immediate_reset() -> None:
    async with echo_server() as port:
        cut = profile({"fault_id": "cut", "kind": "reset", "reset_after_bytes": 5})
        async with TcpFaultProxy(upstream_host="127.0.0.1", upstream_port=port, profile=cut) as proxy:
            with pytest.raises((ConnectionError, OSError)):
                await roundtrip(proxy.port, b"0123456789")
        reset = profile({"fault_id": "rst", "kind": "reset", "times": 1})
        async with TcpFaultProxy(upstream_host="127.0.0.1", upstream_port=port, profile=reset) as proxy:
            with pytest.raises((ConnectionError, OSError)):
                await roundtrip(proxy.port, b"abc")
            # times=1: the next connection is healthy again
            assert await roundtrip(proxy.port, b"abc") == b"abc"
            assert proxy.injector.stats.applied == {"rst": 1}


@pytest.mark.req("FP-14")
async def test_tcp_partition_refuse_blackhole_and_timeout() -> None:
    async with echo_server() as port:
        refuse = profile({"fault_id": "p", "kind": "partition", "partition_mode": "refuse"})
        async with TcpFaultProxy(upstream_host="127.0.0.1", upstream_port=port, profile=refuse) as proxy:
            with pytest.raises((ConnectionError, OSError)):
                await roundtrip(proxy.port, b"abc")
        hole = profile({"fault_id": "p", "kind": "partition", "partition_mode": "blackhole", "hold_ms": 5000})
        async with TcpFaultProxy(upstream_host="127.0.0.1", upstream_port=port, profile=hole) as proxy:
            with pytest.raises(TimeoutError):
                await roundtrip(proxy.port, b"abc", read_timeout_s=0.4)
        hold = profile({"fault_id": "t", "kind": "timeout", "hold_ms": 5000})
        async with TcpFaultProxy(upstream_host="127.0.0.1", upstream_port=port, profile=hold) as proxy:
            with pytest.raises(TimeoutError):
                await roundtrip(proxy.port, b"abc", read_timeout_s=0.4)


@pytest.mark.req("FP-14")
async def test_runtime_partition_via_control_api() -> None:
    async with echo_server() as port, TcpFaultProxy(upstream_host="127.0.0.1", upstream_port=port) as proxy:
        async with FaultControlServer(proxy, token=TOKEN) as control, httpx.AsyncClient(base_url=control.url) as c:
            assert (await c.get("/health")).json()["mode"] == "tcp"
            assert (await c.get("/faults")).status_code == 403
            h = {CONTROL_TOKEN_HEADER: TOKEN}
            assert await roundtrip(proxy.port, b"before") == b"before"
            r = await c.put("/faults", json=profile({"fault_id": "net", "kind": "partition"}).model_dump(), headers=h)
            assert r.status_code == 200 and r.json()["fingerprint"].startswith("sha256:")
            with pytest.raises((ConnectionError, OSError)):
                await roundtrip(proxy.port, b"during")
            assert (await c.post("/faults/net/disable", headers=h)).status_code == 200
            assert await roundtrip(proxy.port, b"after") == b"after"
            assert (await c.post("/faults/ghost/enable", headers=h)).status_code == 404
            bad = await c.put("/faults", json={"faults": [{"fault_id": "e", "kind": "error"}]}, headers=h)
            assert bad.status_code == 422  # HTTP-only fault on a TCP proxy
            state = (await c.delete("/faults", headers=h)).json()
            assert state["profile"]["faults"] == [] and state["stats"]["connections"] >= 3


@pytest.mark.req("FP-14")
def test_fault_spec_validation() -> None:
    with pytest.raises(ValidationError):
        FaultSpec(fault_id="l", kind="latency")
    with pytest.raises(ValidationError):
        FaultSpec(fault_id="b", kind="bandwidth")
    with pytest.raises(ValidationError):
        FaultSpec(fault_id="x", kind="error", match_path="no-slash")
    with pytest.raises(ValidationError):
        FaultProfile(faults=[FaultSpec(fault_id="a", kind="reset"), FaultSpec(fault_id="a", kind="reset")])
    with pytest.raises(ValueError):
        TcpFaultProxy(
            upstream_host="127.0.0.1", upstream_port=1, profile=profile({"fault_id": "d", "kind": "duplicate"})
        )


@pytest.mark.req("FP-14", "FP-15")
def test_probabilistic_faults_are_seeded() -> None:
    p = profile({"fault_id": "flaky", "kind": "reset", "probability": 0.5}, seed=42)
    a, b = FaultInjector(p), FaultInjector(p)
    seq_a = [bool(a.active({"reset"})) for _ in range(40)]
    seq_b = [bool(b.active({"reset"})) for _ in range(40)]
    assert seq_a == seq_b and 5 < sum(seq_a) < 35
    assert p.fingerprint() == profile({"fault_id": "flaky", "kind": "reset", "probability": 0.5}, seed=42).fingerprint()


def upstream_stubs() -> StubSet:
    return StubSet.model_validate(
        {
            "rules": [
                {
                    "rule_id": "confirm",
                    "method": "POST",
                    "path": "/shipments/{id}/confirm",
                    "response_body": {"ok": True},
                },
                {
                    "rule_id": "get",
                    "method": "GET",
                    "path": "/orders/{id}",
                    "response_body": {"id": 1, "pad": "y" * 3000},
                },
            ]
        }
    )


@pytest.mark.req("FP-14")
async def test_http_proxy_error_duplicate_and_filters() -> None:
    faults = profile(
        {
            "fault_id": "dup",
            "kind": "duplicate",
            "duplicates": 1,
            "match_method": "POST",
            "match_path": "/shipments/{id}/confirm",
        },
        {"fault_id": "boom", "kind": "error", "error_status": 503, "match_path": "/orders/{id}", "times": 1},
    )
    async with StubServer(upstream_stubs()) as up:
        proxy = HttpFaultProxy(upstream_url=up.url, profile=faults)
        async with proxy, httpx.AsyncClient(base_url=proxy.url) as c:
            r = await c.post("/shipments/7/confirm", json={"by": "op"})
            assert r.status_code == 200 and r.json() == {"ok": True}
            # Duplicate delivery: the upstream processed the confirmation twice, the client saw one response.
            assert up.engine.hits()["confirm"] == 2
            first = await c.get("/orders/1")
            assert first.status_code == 503 and first.headers["x-bugclone-fault"] == "boom"
            assert (await c.get("/orders/1")).status_code == 200
            assert up.engine.hits()["get"] == 1
            assert proxy.injector.stats.applied == {"dup": 1, "boom": 1}


@pytest.mark.req("FP-14")
async def test_http_proxy_latency_reset_timeout_bandwidth() -> None:
    async with StubServer(upstream_stubs()) as up:
        proxy = HttpFaultProxy(
            upstream_url=up.url, profile=profile({"fault_id": "lat", "kind": "latency", "latency_ms": 200})
        )
        async with proxy, httpx.AsyncClient(base_url=proxy.url, timeout=5) as c:
            t0 = time.monotonic()
            assert (await c.get("/orders/1")).status_code == 200
            assert time.monotonic() - t0 >= 0.19
            proxy.update_profile(profile({"fault_id": "rst", "kind": "reset"}))
            with pytest.raises(httpx.HTTPError):
                await c.get("/orders/1")
            proxy.update_profile(profile({"fault_id": "to", "kind": "timeout", "hold_ms": 3000}))
            with pytest.raises(httpx.ReadTimeout):
                await c.get("/orders/1", timeout=0.4)
            proxy.update_profile(profile({"fault_id": "bw", "kind": "bandwidth", "bandwidth_bytes_per_s": 6000}))
            t0 = time.monotonic()
            r = await c.get("/orders/1")
            assert r.status_code == 200 and time.monotonic() - t0 >= 0.3


@pytest.mark.req("FP-14", "TH-04")
def test_http_proxy_refuses_metadata_upstream() -> None:
    with pytest.raises(PolicyDeniedError):
        HttpFaultProxy(upstream_url="http://169.254.169.254/")
    with pytest.raises(PolicyDeniedError):
        HttpFaultProxy(upstream_url="ftp://127.0.0.1/")
