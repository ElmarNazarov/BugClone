# SPDX-License-Identifier: Apache-2.0
"""FT-04 with the second pair: PostgreSQL + Redis behind the composite load barrier (FP-06).

Synthetic data only. PostgreSQL and Redis run in ``bctest-ds-*`` containers (conftest.py) that are always
removed; each test uses its own PostgreSQL database and Redis logical database. Redis is the dependency
adapter's store (``bugclone_dependencies.redis_composite``): carts are bound by the key template
``shop:cart:{id}`` and each cart's ``customer_id`` hash field references a PostgreSQL customer.
"""

from __future__ import annotations

import uuid
from collections.abc import AsyncIterator
from dataclasses import dataclass, field
from typing import Any

import pytest
from ds_testkit import PASSWORD, Container, unique_name

from bugclone_datastores.composite import BarrierState, LoadBarrier, PostgresCompositeStore
from bugclone_datastores.postgres import PostgresAdapter
from bugclone_domain.errors import PolicyDeniedError
from bugclone_domain.models.platform import (
    CrossStoreReference,
    EntityBinding,
    FixtureProvenance,
    FixtureSet,
    LogicalEntity,
    LogicalEntityMap,
    StorePlan,
)

asyncpg = pytest.importorskip("asyncpg")
pytest.importorskip("redis")
redis_composite = pytest.importorskip("bugclone_dependencies.redis_composite")
redis_adapter = pytest.importorskip("bugclone_dependencies.redis_adapter")

pytestmark = pytest.mark.docker

PG_SCHEMA = "CREATE TABLE public.customers (id integer PRIMARY KEY, email text NOT NULL UNIQUE);"
PG_PAYLOAD = (
    "BEGIN;\nINSERT INTO public.customers (id, email) VALUES (1, 'c1@example.test'), (2, 'c2@example.test');\nCOMMIT;\n"
)
ENTITY_MAP = LogicalEntityMap(
    map_id="shop-pg-redis",
    stores=["pg", "cache"],
    entities=[
        LogicalEntity(
            name="customer", bindings=[EntityBinding(store_id="pg", locator="public.customers", key_field="id")]
        ),
        LogicalEntity(
            name="cart", bindings=[EntityBinding(store_id="cache", locator="shop:cart:{id}", key_field="$key")]
        ),
    ],
    references=[
        CrossStoreReference(
            store_id="cache",
            locator="shop:cart:{id}",
            field="customer_id",
            target_entity="customer",
            target_store_id="pg",
        )
    ],
)
IDENTITIES = {
    "customer:c1": {"pg": "1"},
    "customer:c2": {"pg": "2"},
    "cart:k1": {"cache": "k1"},
    "cart:k2": {"cache": "k2"},
}
GOOD_CARTS = (
    '["HSET","shop:cart:k1","customer_id","1","items","2"]\n["HSET","shop:cart:k2","customer_id","2","items","1"]\n'
)
DANGLING_CARTS = (
    '["HSET","shop:cart:k1","customer_id","1","items","2"]\n["HSET","shop:cart:k2","customer_id","8","items","1"]\n'
)
FIXTURE_SET = FixtureSet(
    fixture_set_id="fs-shop-pg-redis",
    plans=[
        StorePlan(store_id="pg", engine="postgresql", payload_ref="fixtures/pg.sql", format="sql"),
        StorePlan(store_id="cache", engine="redis", payload_ref="fixtures/cache.jsonl", format="redis_commands"),
    ],
    identity_map=IDENTITIES,
    logical_entity_map_ref=ENTITY_MAP.map_id,
    provenance=FixtureProvenance(generator="bctest-synthetic", generator_version="1", seed=5),
    seed_versions={"pg": "1", "cache": "1"},
)


@dataclass
class Stores:
    pg: Any
    redis: Any


@dataclass
class CartApp:
    """Joins every cart to its customer on start, as the application under test would."""

    stores: Stores
    running: bool = False
    views: list[list[tuple[str, str]]] = field(default_factory=list)

    async def is_running(self) -> bool:
        return self.running

    async def start(self) -> None:
        emails = {
            str(r["id"]): r["email"] for r in await self.stores.pg.fetch("SELECT id, email FROM public.customers")
        }
        view = []
        for key in await self.stores.redis.scan_keys("shop:cart:*"):
            customer = await self.stores.redis.hash_field(key, "customer_id")
            view.append((key, emails[customer]))
        self.views.append(sorted(view))
        self.running = True


@pytest.fixture
async def stores(pg_container: Container, redis_container: Container) -> AsyncIterator[Stores]:
    name = unique_name()
    admin = await asyncpg.connect(
        host="127.0.0.1", port=pg_container.port, user="postgres", password=PASSWORD, database="postgres"
    )
    await admin.execute(f'CREATE DATABASE "{name}"')
    conn = await asyncpg.connect(
        host="127.0.0.1", port=pg_container.port, user="postgres", password=PASSWORD, database=name
    )
    adapter = redis_adapter.RedisAdapter(runtime_id=f"rt-{uuid.uuid4().hex[:8]}", port=redis_container.port, db=2)
    try:
        yield Stores(pg=conn, redis=adapter)
    finally:
        await adapter.cleanup()
        await adapter.close()
        await conn.close()
        await admin.execute(f'DROP DATABASE IF EXISTS "{name}" WITH (FORCE)')
        await admin.close()


def barrier(s: Stores, carts: str) -> LoadBarrier:
    return LoadBarrier(
        FIXTURE_SET,
        ENTITY_MAP,
        [
            PostgresCompositeStore("pg", s.pg, reset_sql=PostgresAdapter().reset_sql(PG_SCHEMA)),
            redis_composite.RedisCompositeStore("cache", s.redis),
        ],
        {"fixtures/pg.sql": PG_PAYLOAD, "fixtures/cache.jsonl": carts},
    )


@pytest.mark.req("FP-06", "FT-04")
async def test_pg_and_redis_stay_consistent_across_reset_and_the_app_starts_only_after_the_barrier(
    stores: Stores,
) -> None:
    app = CartApp(stores)
    gate = barrier(stores, GOOD_CARTS)
    with pytest.raises(PolicyDeniedError):
        await gate.start_application(app)
    first = await gate.restore(app)
    assert first.state == "released", first.findings
    assert {r.store_id: r.records for r in first.stores} == {"pg": 2, "cache": 2}
    await gate.start_application(app)
    expected = [("shop:cart:k1", "c1@example.test"), ("shop:cart:k2", "c2@example.test")]
    assert app.views == [expected]

    # the run mutates both stores; the next restore needs a stopped application and brings both back
    await stores.pg.execute("DELETE FROM public.customers WHERE id = 2")
    await stores.redis.execute_commands([["HSET", "shop:cart:k3", "customer_id", "1"]])
    with pytest.raises(PolicyDeniedError):
        await gate.restore(app)
    app.running = False
    second = await gate.restore(app)
    assert second.state == "released" and second.barrier_digest == first.barrier_digest
    await gate.start_application(app)
    assert app.views == [expected, expected]
    assert gate.state is BarrierState.CONSUMED


@pytest.mark.req("FP-06", "FT-04")
async def test_a_redis_cart_of_a_missing_customer_keeps_the_application_stopped(stores: Stores) -> None:
    app = CartApp(stores)
    gate = barrier(stores, DANGLING_CARTS)
    report = await gate.restore(app)
    assert report.state == "failed"
    assert [(f.code, f.store_id, f.field, f.sample_ids) for f in report.findings] == [
        ("dangling_reference", "cache", "customer_id", ["8"])
    ]
    assert "example.test" not in report.model_dump_json()
    with pytest.raises(PolicyDeniedError):
        await gate.start_application(app)
    assert app.views == []
