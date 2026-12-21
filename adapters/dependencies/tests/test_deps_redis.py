# SPDX-License-Identifier: Apache-2.0
from __future__ import annotations

import asyncio
import uuid
from typing import Any

import pytest
from pydantic import ValidationError

from bugclone_dependencies.redis_adapter import (
    SENTINEL_KEY,
    RedisAdapter,
    RedisFixture,
    parse_commands_text,
    render_commands,
    render_commands_text,
    store_plan,
)
from bugclone_domain.enums import SupportLevel
from bugclone_domain.errors import PolicyDeniedError


def session_fixture() -> RedisFixture:
    return RedisFixture.model_validate(
        {
            "namespace": "shop:",
            "keys": [
                {"key": "shop:session:u1", "type": "hash", "value": {"user": "u1", "cart": 3}, "ttl_ms": 1500},
                {"key": "shop:flags", "type": "set", "value": ["b", "a", "a"]},
                {"key": "shop:queue", "type": "list", "value": ["j1", "j2"]},
                {"key": "shop:rank", "type": "zset", "value": {"u1": 10, "u2": 2.5}},
                {"key": "shop:counter", "type": "string", "value": 7, "ttl_ms": 60000},
            ],
        }
    )


@pytest.mark.req("FP-13")
def test_fixture_renders_deterministic_allowlisted_commands() -> None:
    cmds = render_commands(session_fixture())
    assert cmds == [
        ["SET", "shop:counter", "7", "PX", "60000"],
        ["SADD", "shop:flags", "a", "b"],
        ["RPUSH", "shop:queue", "j1", "j2"],
        ["ZADD", "shop:rank", "10", "u1", "2.5", "u2"],
        ["HSET", "shop:session:u1", "cart", "3", "user", "u1"],
        ["PEXPIRE", "shop:session:u1", "1500"],
    ]
    text = render_commands_text(session_fixture())
    assert parse_commands_text(text) == cmds
    assert store_plan(session_fixture(), store_id="cache", payload_ref="a1").format == "redis_commands"
    with pytest.raises(PolicyDeniedError):
        parse_commands_text('["FLUSHALL"]\n')


@pytest.mark.req("FP-13")
def test_fixture_validation_enforces_namespace_and_shapes() -> None:
    with pytest.raises(ValidationError):
        RedisFixture.model_validate({"namespace": "shop:", "keys": [{"key": "prod:user:1", "value": "x"}]})
    with pytest.raises(ValidationError):
        RedisFixture.model_validate({"namespace": "shop:", "keys": [{"key": "shop:h", "type": "hash", "value": [1]}]})
    with pytest.raises(ValidationError):
        RedisFixture.model_validate(
            {"namespace": "shop:", "keys": [{"key": "shop:z", "type": "zset", "value": {"m": "x"}}]}
        )
    with pytest.raises(ValidationError):
        RedisFixture.model_validate({"namespace": "no-colon", "keys": []})
    with pytest.raises(ValidationError):
        RedisFixture.model_validate(
            {"namespace": "shop:", "keys": [{"key": "shop:a", "value": 1}, {"key": "shop:a", "value": 2}]}
        )


@pytest.mark.req("FP-01", "FP-13")
async def test_preflight_reports_blocked_when_unreachable() -> None:
    adapter = RedisAdapter(runtime_id="rt", host="127.0.0.1", port=1, socket_timeout_s=0.5)
    try:
        reports = await adapter.preflight()
    finally:
        await adapter.close()
    assert reports[0].level == SupportLevel.BLOCKED and reports[0].remediation


@pytest.mark.docker
@pytest.mark.req("FP-13", "FT-04", "FT-10")
async def test_redis_seed_observe_ttl_and_reset(redis_container: Any) -> None:
    port = redis_container.host_port(6379)
    db = 1
    runtime = f"rt-{uuid.uuid4().hex[:8]}"
    async with RedisAdapter(runtime_id=runtime, port=port, db=db) as redis:
        await redis.cleanup()  # idempotent on an empty database
        reports = await redis.preflight()
        assert reports[0].level == SupportLevel.SUPPORTED and reports[0].version.startswith("7.4")
        await redis.prepare()
        await redis.prepare()  # re-entrant for the same runtime
        stats = await redis.load(session_fixture())
        assert stats == {"commands": 6, "keys": 5}
        observed = {o.key: o for o in await redis.observe("shop:*")}
        assert SENTINEL_KEY not in observed
        assert observed["shop:session:u1"].value == {"cart": "3", "user": "u1"}
        assert 0 < observed["shop:session:u1"].ttl_ms <= 1500
        assert observed["shop:counter"].value == "7"
        assert observed["shop:flags"].value == ["a", "b"]
        assert observed["shop:queue"].value == ["j1", "j2"]
        assert observed["shop:rank"].value == {"u2": 2.5, "u1": 10.0}
        assert observed["shop:queue"].ttl_ms == -1

        # TTL semantics are real: the session expires on the server clock.
        await asyncio.sleep(1.7)
        expired = await redis.observe_key("shop:session:u1")
        assert expired.ttl_ms == -2 and expired.type == "none"

        await redis.reset()
        assert await redis.observe("*") == []
        await redis.load(session_fixture())
        assert len(await redis.observe("*")) == 5

        # Another runtime may not flush or seed this database.
        async with RedisAdapter(runtime_id="someone-else", port=port, db=db) as other:
            with pytest.raises(PolicyDeniedError) as exc:
                await other.prepare()
            assert exc.value.details["reason"] == "foreign_sentinel"
            with pytest.raises(PolicyDeniedError):
                await other.reset()
        await redis.cleanup()
        await redis.cleanup()


@pytest.mark.docker
@pytest.mark.req("FP-13", "TH-14")
async def test_redis_refuses_non_dedicated_database(redis_container: Any) -> None:
    port = redis_container.host_port(6379)
    db = 2
    import redis.asyncio as aioredis

    raw = aioredis.Redis(port=port, db=db)
    try:
        await raw.set("prod:like:key", "do-not-touch")
        adapter = RedisAdapter(runtime_id="rt-x", port=port, db=db)
        with pytest.raises(PolicyDeniedError) as exc:
            await adapter.prepare()
        assert exc.value.details["reason"] == "not_dedicated"
        with pytest.raises(PolicyDeniedError):
            await adapter.cleanup()
        assert await raw.get("prod:like:key") == b"do-not-touch"
        await adapter.close()
    finally:
        await raw.flushdb()
        await raw.aclose()


@pytest.mark.docker
@pytest.mark.req("FP-14", "FP-13")
async def test_redis_through_tcp_fault_proxy(redis_container: Any) -> None:
    from bugclone_dependencies.fault_proxy import TcpFaultProxy
    from bugclone_dependencies.faults import FaultProfile

    port = redis_container.host_port(6379)
    profile = FaultProfile.model_validate(
        {"faults": [{"fault_id": "lat", "kind": "latency", "latency_ms": 200, "direction": "downstream"}]}
    )
    async with TcpFaultProxy(upstream_host="127.0.0.1", upstream_port=port, profile=profile) as proxy:
        async with RedisAdapter(runtime_id="rt-proxy", port=proxy.port, db=3, socket_timeout_s=5) as redis:
            loop = asyncio.get_running_loop()
            t0 = loop.time()
            await redis.prepare()
            assert loop.time() - t0 >= 0.19
            proxy.update_profile(
                FaultProfile.model_validate(
                    {"faults": [{"fault_id": "p", "kind": "partition", "partition_mode": "refuse"}]}
                )
            )
            from redis.exceptions import ConnectionError as RedisConnectionError

            with pytest.raises((RedisConnectionError, OSError)):
                await redis.observe("*")
            proxy.update_profile(FaultProfile())
            await redis.cleanup()
