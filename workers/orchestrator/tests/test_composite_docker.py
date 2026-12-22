# SPDX-License-Identifier: Apache-2.0
"""FT-04 through the orchestrator path on real containers (FP-06, S6-S7).

A ``bctest-`` sandbox from the real ``DockerRunner`` runs PostgreSQL, MongoDB, Redis and a synthetic
application. The launch manifest comes from the orchestrator's compiler (the application is held back),
the composite dataset is read from a snapshot by ``load_composite`` and restored by the orchestrator's
``CompositeRestorer`` through the runner's in-container store commands. The application records, when it
starts, the Redis carts it sees: it must not exist before the barrier is released, must see the restored
state when it starts, must see the same state after a mutation and a second restore, and must stay stopped
when a dangling cross-store reference keeps the barrier closed. Synthetic data only; every Docker resource
carries a unique ``bctest-`` executor label and is force-removed afterwards.
"""

from __future__ import annotations

import asyncio
import json
import shutil
import subprocess
from collections.abc import Iterator
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest

from bugclone_domain.enums import RunProfile, SandboxState
from bugclone_domain.ids import new_id
from bugclone_domain.models.app import ApprovedLaunchManifest, AppSpec, LeaseToken
from bugclone_domain.models.policy import ProjectPolicy
from bugclone_orchestrator.composite import CompositeBarrierFailed, CompositeRestorer, load_composite
from bugclone_orchestrator.workflow.target import compile_manifest

pytestmark = [pytest.mark.docker, pytest.mark.integration, pytest.mark.slow]

IMAGES = {"pg": "postgres:16-alpine", "mongo": "mongo:7.0", "redis": "redis:7.4-alpine"}
LABEL = "org.bugclone.executor_id"
PG_SCHEMA = "CREATE TABLE public.customers (id integer PRIMARY KEY, email text NOT NULL UNIQUE);\n"
PG_PAYLOAD = (
    "BEGIN;\nINSERT INTO public.customers (id, email) VALUES (1, 'c1@example.test'), (2, 'c2@example.test');\nCOMMIT;\n"
)
MONGO_DUMP = {
    "format": "bugclone.mongo-schema-dump.v1",
    "database": "app",
    "collections": [
        {
            "name": "profiles",
            "type": "collection",
            "options": {
                "validator": {
                    "$jsonSchema": {
                        "bsonType": "object",
                        "required": ["customer_id", "tier"],
                        "properties": {"customer_id": {"bsonType": "int"}, "tier": {"bsonType": "int"}},
                    }
                },
                "validationAction": "error",
            },
            "indexes": [{"v": {"$numberInt": "2"}, "key": {"_id": {"$numberInt": "1"}}, "name": "_id_"}],
        }
    ],
}
MONGO_PAYLOAD = {
    "schema_version": "bugclone.fixture.v1",
    "tables": {
        "app.profiles": [{"_id": "p1", "customer_id": 1, "tier": 2}, {"_id": "p2", "customer_id": 2, "tier": 1}]
    },
}
GOOD_CARTS = '["HSET","shop:cart:k1","customer_id","1"]\n["HSET","shop:cart:k2","customer_id","2"]\n'
DANGLING_CARTS = '["HSET","shop:cart:k1","customer_id","1"]\n["HSET","shop:cart:k2","customer_id","7"]\n'
ENTITY_MAP = {
    "map_id": "shop-three-stores",
    "stores": ["pg", "mongo", "cache"],
    "entities": [
        {"name": "customer", "bindings": [{"store_id": "pg", "locator": "public.customers", "key_field": "id"}]},
        {"name": "profile", "bindings": [{"store_id": "mongo", "locator": "profiles", "key_field": "_id"}]},
        {"name": "cart", "bindings": [{"store_id": "cache", "locator": "shop:cart:{id}", "key_field": "$key"}]},
    ],
    "references": [
        {
            "store_id": "mongo",
            "locator": "profiles",
            "field": "customer_id",
            "target_entity": "customer",
            "target_store_id": "pg",
        },
        {
            "store_id": "cache",
            "locator": "shop:cart:{id}",
            "field": "customer_id",
            "target_entity": "customer",
            "target_store_id": "pg",
        },
    ],
}
FIXTURE_SET = {
    "fixture_set_id": "fs-shop-three-stores",
    "plans": [
        {"store_id": "pg", "engine": "postgresql", "payload_ref": "fixtures/pg.sql", "format": "sql"},
        {"store_id": "mongo", "engine": "mongodb", "payload_ref": "fixtures/mongo.json", "format": "json_documents"},
        {"store_id": "cache", "engine": "redis", "payload_ref": "fixtures/cache.jsonl", "format": "redis_commands"},
    ],
    "identity_map": {
        "customer:c1": {"pg": "1"},
        "customer:c2": {"pg": "2"},
        "profile:p1": {"mongo": "p1"},
        "profile:p2": {"mongo": "p2"},
        "cart:k1": {"cache": "k1"},
        "cart:k2": {"cache": "k2"},
    },
    "logical_entity_map_ref": "shop-three-stores",
    "provenance": {"generator": "bctest-synthetic", "generator_version": "1", "seed": 21},
}
# The application: on start it records the Redis carts it can see, then serves (TCP health on 7000).
APP_COMMAND = [
    "sh",
    "-c",
    "redis-cli -h cache -p 6379 --scan --pattern 'shop:cart:*' | sort > /tmp/startup-view && "
    "exec redis-server --port 7000 --save '' --appendonly no",
]


def _docker(*args: str, timeout: float = 120) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [shutil.which("docker") or "docker", *args], capture_output=True, text=True, timeout=timeout, check=False
    )


def _ready() -> str | None:
    if shutil.which("docker") is None:
        return "docker CLI not found"
    if _docker("info", "--format", "{{.ServerVersion}}", timeout=30).returncode != 0:
        return "Docker engine not reachable"
    for image in IMAGES.values():
        if _docker("image", "inspect", image, "--format", "{{.Id}}", timeout=30).returncode != 0:
            # Pull the pinned public image instead of skipping, so CI runs the test on a fresh runner.
            if _docker("pull", "--quiet", image, timeout=600).returncode != 0:
                return f"image {image} is not present and could not be pulled"
    return None


@pytest.fixture
def executor_id() -> Iterator[str]:
    reason = _ready()
    if reason:
        pytest.skip(reason)
    ident = f"bctest-{new_id()[-12:]}"
    yield ident
    for kind, ls, rm in (
        ("container", ["ps", "--all", "--quiet"], ["rm", "--force", "--volumes"]),
        ("network", ["network", "ls", "--quiet"], ["network", "rm"]),
        ("volume", ["volume", "ls", "--quiet"], ["volume", "rm", "--force"]),
    ):
        ids = _docker(*ls, "--filter", f"label={LABEL}={ident}").stdout.split()
        if ids:
            _docker(*rm, *ids, timeout=180)
        assert kind


def _snapshot(root: Path, carts: str) -> Path:
    (root / "fixtures").mkdir(parents=True)
    (root / "bugclone").mkdir()
    (root / "db").mkdir()
    (root / "db" / "schema.sql").write_text(PG_SCHEMA, encoding="utf-8")
    (root / "db" / "mongo-schema.json").write_text(json.dumps(MONGO_DUMP), encoding="utf-8")
    (root / "bugclone" / "entity-map.json").write_text(json.dumps(ENTITY_MAP), encoding="utf-8")
    (root / "bugclone" / "fixture-set.json").write_text(json.dumps(FIXTURE_SET), encoding="utf-8")
    (root / "fixtures" / "pg.sql").write_text(PG_PAYLOAD, encoding="utf-8")
    (root / "fixtures" / "mongo.json").write_text(json.dumps(MONGO_PAYLOAD), encoding="utf-8")
    (root / "fixtures" / "cache.jsonl").write_text(carts, encoding="utf-8")
    return root


def _app() -> AppSpec:
    store_health = {"interval_s": 1, "timeout_s": 180, "retries": 180}
    return AppSpec.model_validate(
        {
            "source": {},
            "adapter": "generic",
            "services": [
                {
                    "name": "pg",
                    "role": "target_database",
                    "image": IMAGES["pg"],
                    "internal_port": 5432,
                    "env_keys": ["POSTGRES_PASSWORD"],
                    "healthcheck": {"kind": "pg_ready", **store_health},
                },
                {
                    "name": "mongo",
                    "role": "target_database",
                    "image": IMAGES["mongo"],
                    "internal_port": 27017,
                    "env": {"MONGO_INITDB_DATABASE": "app"},
                    "healthcheck": {"kind": "mongo_ready", **store_health},
                },
                {
                    "name": "cache",
                    "role": "cache",
                    "image": IMAGES["redis"],
                    "internal_port": 6379,
                    "healthcheck": {"kind": "redis_ready", **store_health},
                },
                {
                    "name": "app",
                    "role": "backend",
                    "image": IMAGES["redis"],
                    "internal_port": 7000,
                    "command": APP_COMMAND,
                    "depends_on": ["pg", "mongo", "cache"],
                    "healthcheck": {
                        "kind": "command",
                        "argv": ["redis-cli", "-p", "7000", "ping"],
                        "interval_s": 1,
                        "timeout_s": 60,
                    },
                },
            ],
            "database_service": "pg",
            "runtime": {"cpu_cores": 2, "memory_mib": 2048, "pids": 1024, "ttl_seconds": 900},
            "composite": {
                "stores": [
                    {"service": "pg", "schema_ref": "db/schema.sql"},
                    {"service": "mongo", "schema_ref": "db/mongo-schema.json"},
                    {"service": "cache"},
                ],
                "logical_entity_map_ref": "bugclone/entity-map.json",
                "fixture_set_ref": "bugclone/fixture-set.json",
            },
        }
    )


class _Metrics:
    def sandbox_denied(self, rule: str) -> None:  # pragma: no cover - the manifest is allowed
        raise AssertionError(rule)


class _Ctx:
    metrics = _Metrics()


async def _startup_view(runner: Any, runtime_id: str) -> list[str]:
    record = runner._record(runtime_id)
    result = await runner._exec_service(record, "app", ["cat", "/tmp/startup-view"], timeout_s=60)
    assert result.ok, result.err_text(2000)
    return [line for line in result.text().splitlines() if line]


async def _restore_with_retry(restore: CompositeRestorer) -> Any:
    """MongoDB may still be finishing its first start right after the health check: retry briefly."""
    from bugclone_domain.errors import BackendUnavailableError

    for attempt in range(10):
        try:
            return await restore()
        except CompositeBarrierFailed as failed:
            pytest.fail(f"barrier stayed closed: {failed.details['findings']}")
        except BackendUnavailableError:
            if attempt == 9:
                raise
            await asyncio.sleep(3)
    raise AssertionError("unreachable")


@pytest.mark.req("FP-06", "FT-04")
def test_three_store_dataset_is_restored_behind_the_barrier_before_the_application_starts(
    tmp_path: Path, executor_id: str
) -> None:
    from bugclone_runner.docker_runner import DockerRunner

    app = _app()
    manifest = compile_manifest(
        _Ctx(),
        app=app,
        project_id="prj-composite",
        run_id=f"run-{new_id()[-8:]}",
        policy=ProjectPolicy(allowed_profiles=[RunProfile.LOCAL_TRUSTED]),
        granted=set(),
    )
    assert manifest.held_services == ["app"]
    good = load_composite(app, _snapshot(tmp_path / "good", GOOD_CARTS))
    dangling = load_composite(app, _snapshot(tmp_path / "dangling", DANGLING_CARTS))
    assert good is not None and dangling is not None
    runner = DockerRunner(
        home=tmp_path / "home", executor_id=executor_id, runner_image="bctest/none:0", browser_image="bctest/none:0"
    )
    lease = LeaseToken(lease_id=new_id(), holder="pytest", expires_at=datetime.now(UTC) + timedelta(minutes=30))
    approved = ApprovedLaunchManifest(manifest=manifest, approval_id=None, scope_hash="sha256:" + "1" * 64)

    async def scenario() -> None:
        ref = await runner.provision(approved, lease)
        rid = ref.runtime_id
        try:
            assert ref.status is SandboxState.READY, ref.resource_usage
            assert await runner.services_running(rid) is False  # held: not even created
            reports: list[Any] = []

            async def keep(report: Any) -> None:
                reports.append(report)

            restore = CompositeRestorer(good, runner, rid, on_report=keep)
            first = await _restore_with_retry(restore)
            assert first.state == "released", first.findings
            assert {r.store_id: r.records for r in first.stores} == {"pg": 2, "mongo": 2, "cache": 2}
            assert await runner.services_running(rid) is True
            assert await _startup_view(runner, rid) == ["shop:cart:k1", "shop:cart:k2"]

            # the run mutates a store; the next evaluation stops the app, restores and starts it again
            record = runner._record(rid)
            await runner._exec_service(
                record, "cache", ["redis-cli", "HSET", "shop:cart:k9", "customer_id", "1"], timeout_s=60
            )
            second = await restore()
            assert second.state == "released" and second.barrier_digest == first.barrier_digest
            assert second.generation == 2
            assert await _startup_view(runner, rid) == ["shop:cart:k1", "shop:cart:k2"]

            # a dangling cart keeps the barrier closed: the application is stopped and stays stopped
            with pytest.raises(CompositeBarrierFailed) as failed:
                await CompositeRestorer(dangling, runner, rid, on_report=keep)()
            findings = failed.value.details["findings"]
            assert [(f["code"], f["store_id"]) for f in findings] == [("dangling_reference", "cache")], findings
            assert await runner.services_running(rid) is False
            assert [r.state for r in reports] == ["released", "released", "failed"]
            assert "example.test" not in json.dumps([r.model_dump(mode="json") for r in reports])
        finally:
            await runner.cleanup(rid, "test_done")

    asyncio.run(scenario())
