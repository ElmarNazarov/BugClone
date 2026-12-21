# SPDX-License-Identifier: Apache-2.0
"""FT-04 end to end: PostgreSQL + MongoDB composite dataset across reset behind the load barrier (FP-06).

Synthetic data only. Both stores run in ``bctest-ds-*`` containers (conftest.py) that are always removed;
each test uses its own fresh database in each container. The "application" is a synthetic reader that, on
start, joins every MongoDB order and profile to its PostgreSQL customer, which is exactly the state an
application would observe if it started before or after the barrier.
"""

from __future__ import annotations

import json
from collections.abc import AsyncIterator
from dataclasses import dataclass, field
from typing import Any

import pytest
from ds_testkit import PASSWORD, Container, unique_name

from bugclone_datastores import live
from bugclone_datastores.composite import BarrierState, LoadBarrier, MongoCompositeStore, PostgresCompositeStore
from bugclone_datastores.graph import dependency_groups
from bugclone_datastores.mongodb import MongoAdapter
from bugclone_datastores.postgres import PostgresAdapter
from bugclone_domain.errors import PolicyDeniedError
from bugclone_domain.models.dataset import Fixture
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
pymongo = pytest.importorskip("pymongo")

pytestmark = pytest.mark.docker

PG_SCHEMA = """
CREATE TABLE public.customers (
  id integer PRIMARY KEY,
  email text NOT NULL UNIQUE,
  name text NOT NULL
);
"""
P1, P2 = "6a0000000000000000000001", "6a0000000000000000000002"
O1, O2, O3 = "6b0000000000000000000001", "6b0000000000000000000002", "6b0000000000000000000003"

ENTITY_MAP = LogicalEntityMap(
    map_id="shop-composite",
    stores=["pg", "mongo"],
    entities=[
        LogicalEntity(
            name="customer",
            bindings=[
                EntityBinding(store_id="pg", locator="public.customers", key_field="id"),
                EntityBinding(store_id="mongo", locator="profiles", key_field="_id"),
            ],
        ),
        LogicalEntity(name="order", bindings=[EntityBinding(store_id="mongo", locator="orders", key_field="_id")]),
    ],
    references=[
        CrossStoreReference(
            store_id="mongo", locator="orders", field="customer_id", target_entity="customer", target_store_id="pg"
        ),
        CrossStoreReference(
            store_id="mongo", locator="profiles", field="customer_id", target_entity="customer", target_store_id="pg"
        ),
    ],
)
IDENTITIES = {
    "customer:c1": {"pg": "1", "mongo": P1},
    "customer:c2": {"pg": "2", "mongo": P2},
    "order:o1": {"mongo": O1},
    "order:o2": {"mongo": O2},
    "order:o3": {"mongo": O3},
}


def _mongo_collections(db: Any) -> None:
    db.create_collection(
        "profiles",
        validator={
            "$jsonSchema": {
                "bsonType": "object",
                "required": ["_id", "customer_id", "tier"],
                "properties": {
                    "_id": {"bsonType": "objectId"},
                    "customer_id": {"bsonType": "int"},
                    "tier": {"bsonType": "int", "minimum": 1, "maximum": 3},
                },
            }
        },
    )
    db.profiles.create_index([("customer_id", 1)], unique=True, name="profile_customer_uq")
    db.create_collection(
        "orders",
        validator={
            "$jsonSchema": {
                "bsonType": "object",
                "required": ["_id", "customer_id", "number"],
                "properties": {
                    "_id": {"bsonType": "objectId"},
                    "customer_id": {"bsonType": "int"},
                    "number": {"bsonType": "int", "minimum": 1},
                },
            }
        },
    )
    db.orders.create_index([("number", 1)], unique=True, name="order_number_uq")


@dataclass
class Composite:
    pg: Any
    mongo: Any
    pg_payload: str
    reset_sql: str
    reset_document: dict[str, Any]
    mongo_adapter: MongoAdapter
    mongo_schema: Any


@pytest.fixture
async def composite(pg_container: Container, mongo_container: Container) -> AsyncIterator[Composite]:
    pg_name = unique_name()
    admin = await asyncpg.connect(
        host="127.0.0.1", port=pg_container.port, user="postgres", password=PASSWORD, database="postgres"
    )
    await admin.execute(f'CREATE DATABASE "{pg_name}"')
    conn = await asyncpg.connect(
        host="127.0.0.1", port=pg_container.port, user="postgres", password=PASSWORD, database=pg_name
    )
    client = pymongo.MongoClient("127.0.0.1", mongo_container.port, directConnection=True)
    mongo_name = unique_name()
    db = client[mongo_name]
    try:
        await conn.execute(PG_SCHEMA)
        pg_adapter = PostgresAdapter()
        pg_schema = pg_adapter.schema_from_introspection(await live.introspect_postgres(conn))
        pg_fixture = Fixture(
            tables={
                "public.customers": [
                    {"id": 1, "email": "c1@example.test", "name": "Synthetic One"},
                    {"id": 2, "email": "c2@example.test", "name": "Synthetic Two"},
                ]
            }
        )
        pg_payload = pg_adapter.render_fixture(pg_schema, pg_fixture, dependency_groups(pg_schema))
        _mongo_collections(db)
        mongo_adapter = MongoAdapter(database=mongo_name, infer_references=False)
        mongo_schema = mongo_adapter.schema_from_introspection(live.introspect_mongo(db, sample_size=50))
        yield Composite(
            pg=conn,
            mongo=db,
            pg_payload=pg_payload,
            reset_sql=pg_adapter.reset_sql(PG_SCHEMA),
            reset_document=mongo_adapter.reset_document(live.mongo_schema_dump(db)),
            mongo_adapter=mongo_adapter,
            mongo_schema=mongo_schema,
        )
    finally:
        client.drop_database(mongo_name)
        client.close()
        await conn.close()
        await admin.execute(f'DROP DATABASE IF EXISTS "{pg_name}" WITH (FORCE)')
        await admin.close()


def mongo_payload(c: Composite, orders: list[dict[str, Any]]) -> str:
    db = c.mongo.name
    fixture = Fixture(
        tables={
            f"{db}.profiles": [
                {"_id": P1, "customer_id": 1, "tier": 1},
                {"_id": P2, "customer_id": 2, "tier": 3},
            ],
            f"{db}.orders": orders,
        }
    )
    return json.dumps(c.mongo_adapter.render_fixture_plan(c.mongo_schema, fixture, []))


GOOD_ORDERS = [
    {"_id": O1, "customer_id": 1, "number": 1},
    {"_id": O2, "customer_id": 1, "number": 2},
    {"_id": O3, "customer_id": 2, "number": 3},
]


def fixture_set(c: Composite) -> FixtureSet:
    return FixtureSet(
        fixture_set_id="fs-shop-composite",
        plans=[
            StorePlan(store_id="pg", engine="postgresql", payload_ref="fixtures/pg.sql", format="sql"),
            StorePlan(store_id="mongo", engine="mongodb", payload_ref="fixtures/mongo.json", format="json_documents"),
        ],
        identity_map=IDENTITIES,
        logical_entity_map_ref=ENTITY_MAP.map_id,
        provenance=FixtureProvenance(
            generator="bctest-synthetic",
            generator_version="1",
            seed=11,
            schema_hashes={"pg": "recorded-in-test", "mongo": c.mongo_schema.schema_hash()},
        ),
        seed_versions={"pg": "1", "mongo": "1"},
    )


@dataclass
class SyntheticShopApp:
    """Reads both stores on start, as the application under test would."""

    pg: Any
    mongo: Any
    running: bool = False
    views: list[list[tuple[int, str, int]]] = field(default_factory=list)

    async def is_running(self) -> bool:
        return self.running

    async def start(self) -> None:
        emails = {r["id"]: r["email"] for r in await self.pg.fetch("SELECT id, email FROM public.customers")}
        tiers = {d["customer_id"]: d["tier"] for d in self.mongo.profiles.find({})}
        view = sorted(
            (d["number"], emails[d["customer_id"]], tiers[d["customer_id"]]) for d in self.mongo.orders.find({})
        )
        self.views.append(view)
        self.running = True

    async def stop(self) -> None:
        self.running = False


def barrier_for(c: Composite, orders: list[dict[str, Any]]) -> LoadBarrier:
    stores = [
        PostgresCompositeStore("pg", c.pg, reset_sql=c.reset_sql),
        MongoCompositeStore("mongo", c.mongo, reset_document=c.reset_document),
    ]
    payloads = {"fixtures/pg.sql": c.pg_payload, "fixtures/mongo.json": mongo_payload(c, orders)}
    return LoadBarrier(fixture_set(c), ENTITY_MAP, stores, payloads)


EXPECTED_VIEW = [(1, "c1@example.test", 1), (2, "c1@example.test", 1), (3, "c2@example.test", 3)]


@pytest.mark.req("FP-06", "FT-04")
async def test_pg_and_mongo_stay_consistent_across_reset_and_the_app_starts_only_after_the_barrier(
    composite: Composite,
) -> None:
    c = composite
    app = SyntheticShopApp(c.pg, c.mongo)
    barrier = barrier_for(c, GOOD_ORDERS)

    with pytest.raises(PolicyDeniedError):  # nothing loaded yet: the barrier is closed
        await barrier.start_application(app)
    assert app.views == []

    first = await barrier.restore(app)
    assert first.state == "released", first.findings
    assert {r.store_id: r.records for r in first.stores} == {"pg": 2, "mongo": 5}
    await barrier.start_application(app)
    assert app.views == [EXPECTED_VIEW]

    # the run mutates both stores; a restore while the app runs is refused and touches nothing
    await c.pg.execute("INSERT INTO public.customers (id, email, name) VALUES (3, 'c3@example.test', 'Run')")
    c.mongo.orders.delete_one({"number": 3})
    with pytest.raises(PolicyDeniedError) as denied:
        await barrier.restore(app)
    assert denied.value.details["reason"] == "application_running"
    assert await c.pg.fetchval("SELECT count(*) FROM public.customers") == 3

    await app.stop()
    second = await barrier.restore(app)
    assert second.state == "released", second.findings
    assert second.generation == 2 and second.barrier_digest == first.barrier_digest
    assert await c.pg.fetchval("SELECT count(*) FROM public.customers") == 2
    assert c.mongo.orders.count_documents({}) == 3
    await barrier.start_application(app)
    assert app.views == [EXPECTED_VIEW, EXPECTED_VIEW]
    assert barrier.state is BarrierState.CONSUMED


@pytest.mark.req("FP-06", "FT-04")
async def test_a_dangling_cross_store_reference_keeps_the_application_stopped(composite: Composite) -> None:
    c = composite
    app = SyntheticShopApp(c.pg, c.mongo)
    orders = [*GOOD_ORDERS[:2], {"_id": O3, "customer_id": 7, "number": 3}]  # customer 7 exists nowhere
    barrier = barrier_for(c, orders)
    report = await barrier.restore(app)
    assert report.state == "failed" and barrier.state is BarrierState.FAILED
    assert [(f.code, f.store_id, f.locator, f.field, f.sample_ids) for f in report.findings] == [
        ("dangling_reference", "mongo", "orders", "customer_id", ["7"])
    ]
    with pytest.raises(PolicyDeniedError):
        await barrier.start_application(app)
    assert app.views == [] and not app.running


@pytest.mark.req("FP-06", "FT-04")
async def test_a_store_that_rejects_its_fixture_fails_the_barrier_without_values(composite: Composite) -> None:
    c = composite
    app = SyntheticShopApp(c.pg, c.mongo)
    duplicate_number = [*GOOD_ORDERS[:2], {"_id": O3, "customer_id": 2, "number": 2}]  # violates order_number_uq
    barrier = barrier_for(c, duplicate_number)
    report = await barrier.restore(app)
    assert report.state == "failed"
    assert [(f.code, f.store_id) for f in report.findings] == [("load_failed", "mongo")]
    assert "example.test" not in report.model_dump_json()
    with pytest.raises(PolicyDeniedError):
        await barrier.start_application(app)
    assert app.views == []
