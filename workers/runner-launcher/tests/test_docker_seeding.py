# SPDX-License-Identifier: Apache-2.0
"""Docker tests: MySQL 8 and MongoDB seed plans load through bugclone_datastores in real containers;
Redis seed plans (FP-13) load through redis-cli inside the dedicated Redis container.

The sandbox runs ``mysql:8.4`` and ``mongo:7.0`` with synthetic root passwords injected from
``env_keys``. Clients run inside the database containers and read the password from the container
environment; neither the password nor any row value may reach argv, results or logs.
"""

from __future__ import annotations

import asyncio
import json
import shutil
import subprocess
from collections.abc import Coroutine
from pathlib import Path
from typing import Any

import pytest

from bugclone_domain.enums import SandboxState
from bugclone_domain.protocols import SeedPlan
from bugclone_runner.constants import LABEL_RUNTIME_ID
from bugclone_runner.docker_runner import DockerRunner
from bugclone_runner.sandbox_state import sandbox_dir

pytestmark = [pytest.mark.docker, pytest.mark.integration, pytest.mark.slow]

DOCKER = shutil.which("docker") or "docker"
MYSQL_IMAGE = "mysql:8.4"
MONGO_IMAGE = "mongo:7.0"

MYSQL_SCHEMA = """
CREATE TABLE customers (
  id BIGINT NOT NULL AUTO_INCREMENT,
  email VARCHAR(190) NOT NULL,
  region CHAR(2) NOT NULL DEFAULT 'EU',
  PRIMARY KEY (id),
  UNIQUE KEY customers_email_uq (email),
  CONSTRAINT customers_region_chk CHECK (region IN ('EU', 'US', 'AP'))
) ENGINE = InnoDB;
CREATE TABLE orders (
  id INT NOT NULL AUTO_INCREMENT,
  customer_id BIGINT NOT NULL,
  total_cents INT NOT NULL,
  PRIMARY KEY (id),
  CONSTRAINT orders_customer_fk FOREIGN KEY (customer_id) REFERENCES customers (id)
) ENGINE = InnoDB;
"""

MYSQL_FIXTURE = {
    "schema_version": "bugclone.fixture.v1",
    "tables": {
        "shop.orders": [
            {"id": 10, "customer_id": 1, "total_cents": 1250},
            {"id": 11, "customer_id": 2, "total_cents": 990},
        ],
        "shop.customers": [
            {"id": 1, "email": "c1@example.invalid", "region": "EU"},
            {"id": 2, "email": "c2@example.invalid", "region": "US"},
        ],
    },
}

MONGO_DUMP = {
    "format": "bugclone.mongo-schema-dump.v1",
    "database": "app",
    "collections": [
        {
            "name": "customers",
            "type": "collection",
            "options": {
                "validator": {
                    "$jsonSchema": {
                        "bsonType": "object",
                        "required": ["email", "region"],
                        "properties": {
                            "email": {"bsonType": "string", "pattern": "^[^@]+@[^@]+$"},
                            "region": {"enum": ["EU", "US", "AP"]},
                            "tier": {"bsonType": "int"},
                        },
                    }
                },
                "validationAction": "error",
            },
            "indexes": [
                {"v": {"$numberInt": "2"}, "key": {"_id": {"$numberInt": "1"}}, "name": "_id_"},
                {"v": {"$numberInt": "2"}, "key": {"email": {"$numberInt": "1"}}, "name": "email_uq", "unique": True},
            ],
        }
    ],
}

MONGO_FIXTURE = {
    "schema_version": "bugclone.fixture.v1",
    "tables": {
        "app.customers": [
            {"_id": "c1", "email": "m1@example.invalid", "region": "EU", "tier": 2},
            {"_id": "c2", "email": "m2@example.invalid", "region": "AP"},
            {"_id": "c3", "email": "m3@example.invalid", "region": "US"},
        ]
    },
}


def run[T](coro: Coroutine[Any, Any, T]) -> T:
    return asyncio.run(coro)


def ensure_image(image: str) -> None:
    present = subprocess.run([DOCKER, "image", "inspect", image], capture_output=True, timeout=60, check=False)
    if present.returncode != 0:
        pulled = subprocess.run([DOCKER, "pull", image], capture_output=True, timeout=900, check=False)
        if pulled.returncode != 0:
            pytest.skip(f"{image} not available and could not be pulled")


def services() -> list[dict[str, Any]]:
    return [
        {
            "name": "mysql",
            "role": "target_database",
            "image": MYSQL_IMAGE,
            "internal_port": 3306,
            "env": {"MYSQL_DATABASE": "shop"},
            "env_keys": ["MYSQL_ROOT_PASSWORD"],
            "healthcheck": {"kind": "mysql_ready", "interval_s": 2, "timeout_s": 240, "retries": 120},
        },
        {
            "name": "mongo",
            "role": "target_database",
            "image": MONGO_IMAGE,
            "internal_port": 27017,
            "env": {"MONGO_INITDB_ROOT_USERNAME": "root", "MONGO_INITDB_DATABASE": "app"},
            "env_keys": ["MONGO_INITDB_ROOT_PASSWORD"],
            "healthcheck": {"kind": "mongo_ready", "interval_s": 2, "timeout_s": 240, "retries": 120},
        },
    ]


def plan(store: str, fmt: str, *, schema: bool) -> SeedPlan:
    phases = [["schema_sql:schema.sql"]] if schema else []
    return SeedPlan(
        store=store,
        format=fmt,
        statements_ref="art-fixture-0001",
        load_order=[*phases, ["fixture:art-fixture-0001"]],
        deferred=fmt != "sql",
    )


async def load_with_retry(runner: DockerRunner, *args: Any, **kwargs: Any) -> dict[str, Any]:
    """MongoDB's entrypoint restarts the server once after creating the root user; retry briefly."""
    from bugclone_domain.errors import BackendUnavailableError, ValidationFailedError

    for attempt in range(20):
        try:
            return await runner.load_seed_plan(*args, **kwargs)
        except (BackendUnavailableError, ValidationFailedError):
            if attempt == 19:
                raise
            await asyncio.sleep(3)
    raise AssertionError("unreachable")


@pytest.mark.req("FR-28", "FR-31", "T-24")
def test_mysql_and_mongo_seed_plans_load_in_real_containers(
    tmp_path: Path, runner_image: str, executor_id: str, h: Any
) -> None:
    for image in (MYSQL_IMAGE, MONGO_IMAGE):
        ensure_image(image)
    app = h.app_spec(
        services=services(),
        database_service="mysql",
        api_service=None,
        runtime={"cpu_cores": 2, "memory_mib": 2048, "pids": 1024, "ttl_seconds": 900},
    )
    manifest = h.compile_manifest(app)
    runner = DockerRunner(
        home=tmp_path / "home", executor_id=executor_id, runner_image=runner_image, browser_image="bctest/none:0"
    )
    ref = run(runner.provision(h.approved(manifest), h.lease()))
    rid = ref.runtime_id
    try:
        assert ref.status is SandboxState.READY, ref.status
        mysql_secret = runner.env.synthetic(rid, "MYSQL_ROOT_PASSWORD")
        mongo_secret = runner.env.synthetic(rid, "MONGO_INITDB_ROOT_PASSWORD")

        # MySQL: reset with the schema, then FK-ordered inserts rendered by the datastore adapter
        # against the schema introspected from the sandbox (orders are listed before customers).
        loaded = run(
            load_with_retry(
                runner, rid, plan("mysql", "fixture_json", schema=True), fixture=MYSQL_FIXTURE, schema_sql=MYSQL_SCHEMA
            )
        )
        assert loaded["loaded"] is True, loaded
        assert loaded["engine"] == "mysql" and loaded["reset"] is True
        assert loaded["total_rows"] == 4, loaded
        # A second load starts from a clean database again (no duplicate-key failure).
        again = run(
            runner.load_seed_plan(
                rid, plan("mysql", "fixture_json", schema=True), fixture=MYSQL_FIXTURE, schema_sql=MYSQL_SCHEMA
            )
        )
        assert again["loaded"] is True and again["total_rows"] == 4, again
        # A constraint violation is a result with a class, never row values.
        bad = json.loads(json.dumps(MYSQL_FIXTURE))
        bad["tables"]["shop.customers"][1]["email"] = "c1@example.invalid"
        rejected = run(
            runner.load_seed_plan(rid, plan("mysql", "fixture_json", schema=True), fixture=bad, schema_sql=MYSQL_SCHEMA)
        )
        assert rejected["loaded"] is False and rejected["error_class"] in {"unique_violation", "fixture_rejected"}
        assert "c1@example.invalid" not in json.dumps(rejected)
        # Plain SQL plans run as-is.
        sql = run(
            runner.load_seed_plan(
                rid,
                plan("mysql", "sql", schema=True),
                fixture="INSERT INTO customers (id, email, region) VALUES (7, 's@example.invalid', 'AP');",
                schema_sql=MYSQL_SCHEMA,
            )
        )
        assert sql["loaded"] is True, sql

        # MongoDB: always reset from the schema dump (validators, unique index), then insertMany.
        mongo = run(
            load_with_retry(
                runner,
                rid,
                plan("mongo", "json_documents", schema=False),
                fixture=MONGO_FIXTURE,
                schema_sql=json.dumps(MONGO_DUMP),
            )
        )
        assert mongo["loaded"] is True, mongo
        assert mongo["engine"] == "mongodb" and mongo["reset"] is True
        assert mongo["row_counts"] == {"app.customers": 3}, mongo
        reloaded = run(
            runner.load_seed_plan(
                rid,
                plan("mongo", "json_documents", schema=False),
                fixture=MONGO_FIXTURE,
                schema_sql=json.dumps(MONGO_DUMP),
            )
        )
        assert reloaded["loaded"] is True and reloaded["row_counts"] == {"app.customers": 3}, reloaded
        invalid = json.loads(json.dumps(MONGO_FIXTURE))
        invalid["tables"]["app.customers"][2]["email"] = "m1@example.invalid"
        refused = run(
            runner.load_seed_plan(
                rid, plan("mongo", "json_documents", schema=False), fixture=invalid, schema_sql=json.dumps(MONGO_DUMP)
            )
        )
        assert refused["loaded"] is False and refused["error_class"] in {"unique_violation", "fixture_rejected"}
        assert "m1@example.invalid" not in json.dumps(refused)

        for result in (loaded, again, rejected, sql, mongo, reloaded, refused):
            text = json.dumps(result)
            assert mysql_secret not in text and mongo_secret not in text
        state = sandbox_dir(runner.home, rid)
        for path in state.rglob("*"):
            if path.is_file() and path.parent.name != "env":
                content = path.read_text(encoding="utf-8", errors="replace")
                assert mysql_secret not in content and mongo_secret not in content, path.name
    finally:
        receipt = run(runner.cleanup(rid, "test"))
    assert receipt.errors == [], receipt.errors
    for kind in ("container", "network", "volume"):
        assert h.docker_ids(kind, f"{LABEL_RUNTIME_ID}={rid}") == [], kind


REDIS_IMAGE = "redis:7.4-alpine"
REDIS_FIXTURE = {
    "schema_version": "bugclone.redis-fixture.v1",
    "namespace": "shop:",
    "keys": [
        {"key": "shop:cart:1042", "type": "hash", "value": {"sku": "SKU-1", "qty": 6}},
        {"key": "shop:session:demo", "type": "string", "value": "synthetic-session", "ttl_ms": 600000},
        {"key": "shop:queue:ship", "type": "list", "value": ["1042", "1043"]},
        {"key": "shop:rank:orders", "type": "zset", "value": {"1042": 2.5, "1043": 1}},
    ],
}


@pytest.mark.req("FP-13", "FR-28", "T-24")
def test_redis_seed_plans_flush_and_load_the_dedicated_instance(
    tmp_path: Path, runner_image: str, executor_id: str, h: Any
) -> None:
    ensure_image(REDIS_IMAGE)
    app = h.app_spec(
        services=[
            {
                "name": "cache",
                "role": "cache",
                "image": REDIS_IMAGE,
                "internal_port": 6379,
                "healthcheck": {"kind": "redis_ready", "interval_s": 1, "timeout_s": 120, "retries": 120},
            }
        ],
        database_service=None,
        api_service=None,
        runtime={"cpu_cores": 1, "memory_mib": 512, "pids": 256, "ttl_seconds": 900},
    )
    manifest = h.compile_manifest(app)
    runner = DockerRunner(
        home=tmp_path / "home", executor_id=executor_id, runner_image=runner_image, browser_image="bctest/none:0"
    )
    ref = run(runner.provision(h.approved(manifest), h.lease()))
    rid = ref.runtime_id
    try:
        assert ref.status is SandboxState.READY, ref.status
        record = runner._record(rid)

        async def cli(*argv: str) -> str:
            result = await runner._exec_service(record, "cache", ["redis-cli", "--raw", *argv], timeout_s=60)
            assert result.ok, result.err_text()
            return result.text().strip()

        run(cli("SET", "stale:key", "from-an-earlier-attempt"))
        loaded = run(runner.load_seed_plan(rid, plan("cache", "fixture_json", schema=False), fixture=REDIS_FIXTURE))
        assert loaded["loaded"] is True, loaded
        assert loaded["engine"] == "redis" and loaded["reset"] is True and loaded["total_rows"] == 4
        assert loaded["row_counts"] == {"redis.hset": 1, "redis.rpush": 1, "redis.set": 1, "redis.zadd": 1}
        assert run(cli("EXISTS", "stale:key")) == "0", "the instance is flushed before every load"
        assert run(cli("HGET", "shop:cart:1042", "qty")) == "6"
        assert run(cli("LRANGE", "shop:queue:ship", "0", "-1")).split() == ["1042", "1043"]
        assert run(cli("ZRANGE", "shop:rank:orders", "0", "-1")).split() == ["1043", "1042"]
        assert 0 < int(run(cli("PTTL", "shop:session:demo"))) <= 600000

        # redis_commands payloads: arguments with quotes, backslashes and non-ASCII survive redis-cli.
        tricky = 'say "hi" \\ to Zoë'
        commands = "\n".join(
            json.dumps(c) for c in (["SET", "note:1", tricky], ["SADD", "tags", "a", "b"], ["PEXPIRE", "tags", "5000"])
        )
        loaded = run(runner.load_seed_plan(rid, plan("cache", "redis_commands", schema=False), fixture=commands))
        assert loaded["loaded"] is True and loaded["total_rows"] == 2, loaded
        assert run(cli("GET", "note:1")) == tricky
        assert run(cli("EXISTS", "shop:cart:1042")) == "0"

        # A command outside the seed allowlist is refused before anything runs; a Redis error is a
        # result naming the failing line, never the value.
        refused = run(
            runner.load_seed_plan(
                rid, plan("cache", "redis_commands", schema=False), fixture='["CONFIG","SET","dir","/tmp"]'
            )
        )
        assert refused["loaded"] is False and refused["error_class"] == "fixture_rejected", refused
        assert run(cli("GET", "note:1")) == tricky, "a refused seed does not flush the instance"
        failing = "\n".join(json.dumps(c) for c in (["SET", "k", "v"], ["ZADD", "z", "not-a-score", "m"]))
        failed = run(runner.load_seed_plan(rid, plan("cache", "redis_commands", schema=False), fixture=failing))
        assert failed["loaded"] is False and failed["line"] == 2 and failed["error_class"] == "err", failed
        assert "not-a-score" not in json.dumps(failed)
    finally:
        receipt = run(runner.cleanup(rid, "test"))
    assert receipt.errors == [], receipt.errors
    for kind in ("container", "network", "volume"):
        assert h.docker_ids(kind, f"{LABEL_RUNTIME_ID}={rid}") == [], kind
