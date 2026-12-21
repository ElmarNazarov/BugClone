# SPDX-License-Identifier: Apache-2.0
"""RedisCompositeStore (FP-06, FT-04): the Redis dependency adapter behind the composite load barrier.

A small in-memory stand-in for the redis-py asyncio client keeps these tests hermetic; the PostgreSQL +
Redis Docker test lives with the other composite Docker tests (adapters/datastores/tests).
"""

from __future__ import annotations

import fnmatch
from collections.abc import AsyncIterator
from typing import Any

import pytest

from bugclone_dependencies.redis_adapter import SENTINEL_KEY, RedisAdapter
from bugclone_dependencies.redis_composite import RedisCompositeStore
from bugclone_domain.errors import PolicyDeniedError, ValidationFailedError
from bugclone_domain.models.platform import EntityBinding, StorePlan


class _Pipe:
    def __init__(self, client: FakeRedis) -> None:
        self.client = client
        self.ops: list[tuple[str, ...]] = []

    async def __aenter__(self) -> _Pipe:
        return self

    async def __aexit__(self, *exc: object) -> None:
        return None

    def execute_command(self, *argv: str) -> None:
        self.ops.append(argv)

    async def execute(self) -> None:
        for argv in self.ops:
            self.client.apply(list(argv))


class FakeRedis:
    """Strings and hashes only: enough for the composite store."""

    def __init__(self) -> None:
        self.data: dict[str, Any] = {}

    def apply(self, argv: list[str]) -> None:
        cmd = argv[0].upper()
        if cmd == "SET":
            self.data[argv[1]] = argv[2]
        elif cmd == "HSET":
            h = self.data.setdefault(argv[1], {})
            for i in range(2, len(argv), 2):
                h[argv[i]] = argv[i + 1]
        elif cmd == "SADD":
            self.data.setdefault(argv[1], set()).update(argv[2:])

    async def get(self, key: str) -> Any:
        v = self.data.get(key)
        return v.encode() if isinstance(v, str) else None

    async def set(self, key: str, value: str) -> None:
        self.data[key] = value

    async def dbsize(self) -> int:
        return len(self.data)

    async def flushdb(self) -> None:
        self.data.clear()

    async def hget(self, key: str, field: str) -> Any:
        v = self.data.get(key)
        if isinstance(v, dict) and field in v:
            return v[field].encode()
        return None

    async def scan_iter(self, *, match: str, count: int) -> AsyncIterator[bytes]:
        for key in sorted(self.data):
            if fnmatch.fnmatchcase(key, match.replace("\\", "")):
                yield key.encode()

    def pipeline(self, *, transaction: bool) -> _Pipe:
        return _Pipe(self)


PLAN = StorePlan(store_id="cache", engine="redis", payload_ref="fixtures/cache.jsonl", format="redis_commands")
PAYLOAD = (
    '["HSET","shop:cart:c1","customer_id","1","items","2"]\n'
    '["HSET","shop:cart:c2","customer_id","9","items","1"]\n'
    '["SET","shop:flag","on"]\n'
)
CARTS = EntityBinding(store_id="cache", locator="shop:cart:{id}", key_field="$key")


def _store() -> tuple[RedisCompositeStore, FakeRedis]:
    client = FakeRedis()
    return RedisCompositeStore("cache", RedisAdapter(runtime_id="rt-composite", client=client)), client


@pytest.mark.req("FP-06", "FT-04")
async def test_redis_store_resets_loads_and_maps_keys_through_the_template() -> None:
    store, client = _store()
    await store.reset()
    assert client.data == {SENTINEL_KEY: "rt-composite"}
    await store.load(PLAN, PAYLOAD)
    assert await store.keys(CARTS) == ["c1", "c2"]
    assert await store.field_values("shop:cart:{id}", "customer_id") == ["1", "9"]
    assert await store.field_values("shop:cart:{id}", "missing") == [None, None]
    by_field = EntityBinding(store_id="cache", locator="shop:cart:{id}", key_field="customer_id")
    assert await store.keys(by_field) == ["1", "9"]
    await store.reset()  # the store is ours now: reset flushes and re-claims
    assert await store.keys(CARTS) == []


@pytest.mark.req("FP-06", "FT-04")
async def test_redis_store_refuses_a_database_it_does_not_own_and_non_allowlisted_seeds() -> None:
    store, client = _store()
    client.data["prod:session"] = "x"
    with pytest.raises(PolicyDeniedError):
        await store.reset()  # not empty and not claimed: never flushed
    assert client.data == {"prod:session": "x"}
    store, client = _store()
    await store.reset()
    with pytest.raises(PolicyDeniedError):
        await store.load(PLAN, '["FLUSHALL"]\n')
    with pytest.raises(ValidationFailedError):
        await store.load(PLAN.model_copy(update={"format": "sql"}), PAYLOAD)
    with pytest.raises(ValidationFailedError):
        await store.field_values("shop:cart", "customer_id")  # not a template


@pytest.mark.req("FP-06", "FT-04")
async def test_redis_store_refuses_to_observe_more_keys_than_its_bound() -> None:
    client = FakeRedis()
    store = RedisCompositeStore("cache", RedisAdapter(runtime_id="rt-composite", client=client), max_keys=1)
    await store.reset()
    await store.load(PLAN, PAYLOAD)
    with pytest.raises(ValidationFailedError):
        await store.keys(CARTS)
