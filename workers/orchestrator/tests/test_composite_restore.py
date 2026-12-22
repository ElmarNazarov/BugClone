# SPDX-License-Identifier: Apache-2.0
"""Composite datasets in the reproduction path (FP-06, FT-04, S6-S7).

Unit tests of the orchestrator's composite restore (declaration loading, the barrier over sandbox stores,
the evaluator hook) with recording runner doubles, and the ReproduceWorkflow end to end on a composite
variant of the Demo Order System (PostgreSQL + Redis) with the runner double and the real oracle.
Synthetic data only.
"""

from __future__ import annotations

import json
import shutil
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import pytest
import yaml
from orch_testkit import DEMO_DIR, DemoRepo, FakeRunner, _git, open_stack
from sqlalchemy import select

from bugclone_api.db.models import Run, RunEvent
from bugclone_domain.enums import RunStatus
from bugclone_domain.errors import ValidationFailedError
from bugclone_domain.models.app import AppSpec
from bugclone_orchestrator.composite import (
    COMPOSITE_LIMITATION,
    CompositeBarrierFailed,
    CompositeRestorer,
    load_composite,
)

# ------------------------------------------------------------------------------------ the dataset
PG_PAYLOAD = """BEGIN;
INSERT INTO customers (id, name, contact_email, region, created_at) VALUES
  (115, 'Synthetic Buyer', 'buyer115@example.test', 'north', '2026-01-02');
INSERT INTO products (id, sku, name, unit_price) VALUES (34, 'SKU-34', 'Synthetic Widget', 4.50);
INSERT INTO orders (id, customer_id, product_id, ordered_quantity, status, placed_at) VALUES
  (1042, 115, 34, 15, 'open', '2026-05-02');
INSERT INTO shipments (id, order_id, quantity, shipped_at) VALUES
  (61, 1042, 8, '2026-05-03T14:00:00+00:00'),
  (62, 1042, 4, '2026-05-04T12:51:00+00:00');
COMMIT;
"""
GOOD_CARTS = '["HSET","shop:cart:k1","customer_id","115","items","2"]\n'
DANGLING_CARTS = '["HSET","shop:cart:k1","customer_id","999","items","2"]\n'
ENTITY_MAP = {
    "map_id": "demo-orders-cache",
    "stores": ["db", "cache"],
    "entities": [
        {"name": "customer", "bindings": [{"store_id": "db", "locator": "public.customers", "key_field": "id"}]},
        {"name": "order", "bindings": [{"store_id": "db", "locator": "public.orders", "key_field": "id"}]},
        {"name": "cart", "bindings": [{"store_id": "cache", "locator": "shop:cart:{id}", "key_field": "$key"}]},
    ],
    "references": [
        {
            "store_id": "cache",
            "locator": "shop:cart:{id}",
            "field": "customer_id",
            "target_entity": "customer",
            "target_store_id": "db",
        }
    ],
}
FIXTURE_SET = {
    "fixture_set_id": "fs-demo-orders-cache",
    "plans": [
        {"store_id": "db", "engine": "postgresql", "payload_ref": "bugclone/fixtures/db.sql", "format": "sql"},
        {
            "store_id": "cache",
            "engine": "redis",
            "payload_ref": "bugclone/fixtures/cache.jsonl",
            "format": "redis_commands",
        },
    ],
    "identity_map": {"customer:c115": {"db": "115"}, "order:o1042": {"db": "1042"}, "cart:k1": {"cache": "k1"}},
    "logical_entity_map_ref": "demo-orders-cache",
    "provenance": {"generator": "bctest-synthetic", "generator_version": "1", "seed": 3},
    "seed_versions": {"db": "1", "cache": "1"},
}
COMPOSITE = {
    "stores": [{"service": "db", "schema_ref": "schema.sql"}, {"service": "cache"}],
    "logical_entity_map_ref": "bugclone/entity-map.json",
    "fixture_set_ref": "bugclone/fixture-set.json",
}


def write_dataset(root: Path, *, carts: str = GOOD_CARTS, fixture_set: dict[str, Any] | None = None) -> None:
    (root / "bugclone" / "fixtures").mkdir(parents=True, exist_ok=True)
    (root / "bugclone" / "entity-map.json").write_text(json.dumps(ENTITY_MAP), encoding="utf-8")
    (root / "bugclone" / "fixture-set.json").write_text(json.dumps(fixture_set or FIXTURE_SET), encoding="utf-8")
    (root / "bugclone" / "fixtures" / "db.sql").write_text(PG_PAYLOAD, encoding="utf-8")
    (root / "bugclone" / "fixtures" / "cache.jsonl").write_text(carts, encoding="utf-8")
    if not (root / "schema.sql").exists():
        shutil.copy(DEMO_DIR / "schema.sql", root / "schema.sql")


def composite_app() -> AppSpec:
    return AppSpec.model_validate(
        {
            "source": {},
            "adapter": "generic",
            "services": [
                {"name": "db", "role": "target_database", "image": "postgres:16-alpine"},
                {"name": "cache", "role": "cache", "image": "redis:7.4-alpine"},
                {"name": "api", "role": "backend", "image": "example.test/api:1", "depends_on": ["db", "cache"]},
            ],
            "database_service": "db",
            "composite": COMPOSITE,
        }
    )


# ------------------------------------------------------------------------------------ runner double
@dataclass
class CompositeStores:
    """In-memory PostgreSQL-ish and Redis stores plus the held application, recording every call."""

    calls: list[str] = field(default_factory=list)
    tables: dict[str, list[dict[str, Any]]] = field(default_factory=dict)
    redis: dict[str, dict[str, str]] = field(default_factory=dict)
    running: bool = False
    starts: int = 0
    reject_db: bool = False

    def _stopped(self, what: str) -> None:
        assert not self.running, f"{what} while the application runs"
        self.calls.append(what)

    async def composite_reset(self, runtime_id: str, service: str, *, schema: str | None = None) -> str:
        self._stopped(f"reset:{service}")
        if service == "db":
            assert schema and "CREATE TABLE public.orders" in schema
            self.tables = {}
            return "postgresql"
        self.redis = {}
        return "redis"

    async def composite_load(
        self, runtime_id: str, service: str, *, fmt: str, payload: str, schema: str | None = None
    ) -> dict[str, Any]:
        self._stopped(f"load:{service}")
        if service == "db":
            if self.reject_db:
                return {"loaded": False, "error_class": "unique_violation"}
            self.tables = {"public.customers": [{"id": "115"}], "public.orders": [{"id": "1042"}]}
            return {"loaded": True}
        for line in payload.splitlines():
            argv = json.loads(line)
            self.redis[argv[1]] = dict(zip(argv[2::2], argv[3::2], strict=True))
        return {"loaded": True}

    async def composite_observe(self, runtime_id: str, service: str, *, locator: str, field: str) -> list[str | None]:
        self._stopped(f"observe:{service}")
        if service == "db":
            return [row.get(field) for row in self.tables.get(locator, [])]
        prefix = locator.split("{id}")[0]
        keys = sorted(k for k in self.redis if k.startswith(prefix))
        if field == "$key":
            return [k[len(prefix) :] for k in keys]
        return [self.redis[k].get(field) for k in keys]

    async def services_running(self, runtime_id: str, services: list[str] | None = None) -> bool:
        return self.running

    async def start_services(self, runtime_id: str, services: list[str] | None = None) -> dict[str, Any]:
        assert not self.running
        self.calls.append("start")
        self.running = True
        self.starts += 1
        return {"api": {"healthy": True}}

    async def stop_services(self, runtime_id: str, services: list[str] | None = None) -> list[str]:
        self.calls.append("stop")
        self.running = False
        return ["api"]


# ------------------------------------------------------------------------------------ declaration
@pytest.mark.req("FP-06", "FT-04")
def test_load_composite_reads_and_validates_the_declared_dataset(tmp_path: Path) -> None:
    write_dataset(tmp_path)
    dataset = load_composite(composite_app(), tmp_path)
    assert dataset is not None
    assert dataset.entity_map.map_id == "demo-orders-cache"
    assert set(dataset.payloads) == {"bugclone/fixtures/db.sql", "bugclone/fixtures/cache.jsonl"}
    assert dataset.schemas["cache"] is None and "CREATE TABLE public.orders" in (dataset.schemas["db"] or "")
    plain = composite_app().model_copy(update={"composite": None})
    assert load_composite(plain, tmp_path) is None


@pytest.mark.req("FP-06", "FT-04")
@pytest.mark.parametrize(
    ("change", "kind"),
    [
        ({"provenance": None}, "provenance"),
        (
            {"identity_map": {"customer:c115": {"db": "115"}, "cart:k1": {"cache": "k1"}, "ghost:g1": {"db": "1"}}},
            "unknown_entity",
        ),
        ({"plans": FIXTURE_SET["plans"][:1]}, "store_mismatch"),
    ],
)
def test_load_composite_refuses_an_inconsistent_declaration(tmp_path: Path, change: dict[str, Any], kind: str) -> None:
    write_dataset(tmp_path, fixture_set={**FIXTURE_SET, **change})
    with pytest.raises(ValidationFailedError) as refused:
        load_composite(composite_app(), tmp_path)
    assert refused.value.details["kind"] == kind


@pytest.mark.req("FP-06", "FT-04")
def test_load_composite_refuses_missing_files_and_a_map_over_other_stores(tmp_path: Path) -> None:
    with pytest.raises(ValidationFailedError):
        load_composite(composite_app(), tmp_path)  # nothing written yet
    write_dataset(tmp_path)
    other = {**ENTITY_MAP, "stores": ["db", "queue"]}
    other["entities"] = [
        *ENTITY_MAP["entities"][:2],
        {"name": "cart", "bindings": [{"store_id": "queue", "locator": "q:{id}", "key_field": "$key"}]},
    ]
    other["references"] = []
    (tmp_path / "bugclone" / "entity-map.json").write_text(json.dumps(other), encoding="utf-8")
    with pytest.raises(ValidationFailedError) as refused:
        load_composite(composite_app(), tmp_path)
    assert refused.value.details["kind"] == "store_mismatch"


# ------------------------------------------------------------------------------------ restore
@pytest.mark.req("FP-06", "FT-04")
async def test_restorer_stops_restores_every_store_then_starts_the_application(tmp_path: Path) -> None:
    write_dataset(tmp_path)
    dataset = load_composite(composite_app(), tmp_path)
    assert dataset is not None
    stores = CompositeStores(running=True)  # e.g. a reused sandbox after an earlier evaluation
    seen: list[str] = []

    async def on_report(report: Any) -> None:
        seen.append(report.state)

    restore = CompositeRestorer(dataset, stores, "rt-1", on_report=on_report)
    first = await restore()
    assert first.state == "released" and first.findings == []
    assert {r.store_id: r.records for r in first.stores} == {"db": 2, "cache": 1}
    assert stores.calls[:5] == ["stop", "reset:db", "reset:cache", "load:db", "load:cache"]
    assert stores.calls[-1] == "start" and stores.running
    second = await restore()
    assert second.generation == 2 and second.barrier_digest == first.barrier_digest
    assert stores.starts == 2 and seen == ["released", "released"]


@pytest.mark.req("FP-06", "FT-04")
async def test_a_dangling_reference_keeps_the_application_stopped(tmp_path: Path) -> None:
    write_dataset(tmp_path, carts=DANGLING_CARTS)
    dataset = load_composite(composite_app(), tmp_path)
    assert dataset is not None
    stores = CompositeStores()
    reports: list[Any] = []

    async def on_report(report: Any) -> None:
        reports.append(report)

    with pytest.raises(CompositeBarrierFailed) as failed:
        await CompositeRestorer(dataset, stores, "rt-1", on_report=on_report)()
    assert stores.starts == 0 and not stores.running
    assert [(f["code"], f["store_id"]) for f in failed.value.details["findings"]] == [("dangling_reference", "cache")]
    assert reports and reports[0].state == "failed"
    assert "999" in reports[0].findings[0].sample_ids  # a synthetic id, never a stored value


@pytest.mark.req("FP-06", "FT-04")
async def test_a_store_that_rejects_its_payload_fails_the_barrier(tmp_path: Path) -> None:
    write_dataset(tmp_path)
    dataset = load_composite(composite_app(), tmp_path)
    assert dataset is not None
    stores = CompositeStores(reject_db=True)
    with pytest.raises(CompositeBarrierFailed) as failed:
        await CompositeRestorer(dataset, stores, "rt-1")()
    assert failed.value.details["findings"] == [
        {"code": "load_failed", "store_id": "db", "count": 1, "error_type": "StoreLoadRejected"}
    ]
    assert stores.starts == 0


# ------------------------------------------------------------------------------------ evaluator hook
@pytest.mark.req("FP-06", "FT-04")
async def test_the_evaluator_restores_before_it_executes(tmp_path: Path) -> None:
    from datetime import UTC, datetime, timedelta

    from bugclone_domain.enums import SandboxState
    from bugclone_domain.ids import new_id
    from bugclone_domain.models.app import RuntimeRef
    from bugclone_domain.models.oracle import ExecutionReceipt, InfraStatus, OracleSpec
    from bugclone_orchestrator.config import OrchestratorConfig
    from bugclone_orchestrator.replay import StandaloneContext
    from bugclone_orchestrator.workflow.target import compile_oracle, make_evaluator

    write_dataset(tmp_path)
    dataset = load_composite(composite_app(), tmp_path)
    assert dataset is not None

    class Runner(CompositeStores):
        async def execute_plan(self, runtime_id: str, plan: Any, *, run_id: str, **_: Any) -> ExecutionReceipt:
            assert self.running, "the application must be started before the plan runs"
            self.calls.append("execute")
            now = datetime.now(UTC)
            return ExecutionReceipt(
                receipt_id=new_id(),
                run_id=run_id,
                runtime_id=runtime_id,
                started_at=now,
                finished_at=now,
                infra=InfraStatus(target_healthy=True, runner_ok=True),
            )

    runner = Runner()
    ctx = StandaloneContext(tmp_path / "home", OrchestratorConfig(infra_retries=0))
    spec = OracleSpec.model_validate(yaml.safe_load((DEMO_DIR / "oracle.yaml").read_text(encoding="utf-8")))
    ref = RuntimeRef(
        runtime_id="rt-1",
        run_id="run-composite",
        status=SandboxState.READY,
        network_name="bctest-composite",
        expires_at=datetime.now(UTC) + timedelta(hours=1),
    )
    evaluator = make_evaluator(
        ctx,
        run_id="run-composite",
        runner=runner,
        ref=ref,
        oracle=compile_oracle(spec),
        schema_sql=None,
        dataset_schema=None,
        db_service=None,
        checkpoint=None,
        record=False,
        restore_state=CompositeRestorer(dataset, runner, "rt-1"),
    )
    rec = await evaluator.evaluate(key="eval:composite:1", fixture=None, candidate_hash="app-state", reference=None)
    assert runner.calls.index("start") < runner.calls.index("execute")
    assert rec.composite_barrier is not None and rec.composite_barrier.state == "released"
    assert rec.row_counts == {"db.records": 2, "cache.records": 1}
    await evaluator.evaluate(key="eval:composite:2", fixture=None, candidate_hash="app-state", reference=None)
    assert runner.calls.count("stop") == 1 and runner.starts == 2  # stopped before the second restore


# ------------------------------------------------------------------------------------ workflow
class CompositeFakeRunner(FakeRunner):
    """The orchestrator's runner double with held services and composite store commands.

    The PostgreSQL store is the double's SQLite database (reset with the demo schema, loaded with the
    composite SQL payload); Redis is a dict. The application must be running when a plan executes and
    stopped while any store is reset, loaded or observed."""

    def __init__(self) -> None:
        super().__init__()
        self.running: dict[str, bool] = {}
        self.redis: dict[str, dict[str, dict[str, str]]] = {}
        self.calls: list[str] = []
        self.held: list[list[str]] = []

    async def provision(self, approved: Any, lease: Any, *, snapshot_dir: Path | None) -> Any:
        self.held.append(list(approved.manifest.held_services))
        ref = await super().provision(approved, lease, snapshot_dir=snapshot_dir)
        self.running[ref.runtime_id] = False
        return ref

    def _stopped(self, runtime_id: str, what: str) -> None:
        assert not self.running[runtime_id], f"{what} while the application runs"
        self.calls.append(what)

    async def composite_reset(self, runtime_id: str, service: str, *, schema: str | None = None) -> str:
        self._stopped(runtime_id, f"reset:{service}")
        if service == "db":
            assert schema is not None
            await self.reset_database(runtime_id, schema_sql=schema, service=service)
            return "postgresql"
        self.redis[runtime_id] = {}
        return "redis"

    async def composite_load(
        self, runtime_id: str, service: str, *, fmt: str, payload: str, schema: str | None = None
    ) -> dict[str, Any]:
        self._stopped(runtime_id, f"load:{service}")
        if service == "db":
            return await self.load_fixture_sql(runtime_id, payload, service=service)
        for line in payload.splitlines():
            argv = json.loads(line)
            self.redis[runtime_id][argv[1]] = dict(zip(argv[2::2], argv[3::2], strict=True))
        return {"loaded": True}

    async def composite_observe(self, runtime_id: str, service: str, *, locator: str, field: str) -> list[str | None]:
        self._stopped(runtime_id, f"observe:{service}")
        if service == "db":
            db = self._record(runtime_id).db
            assert db is not None
            table = locator.split(".")[-1]
            return [None if r[0] is None else str(r[0]) for r in db.execute(f"SELECT {field} FROM {table}")]
        prefix = locator.split("{id}")[0]
        keys = sorted(k for k in self.redis[runtime_id] if k.startswith(prefix))
        if field == "$key":
            return [k[len(prefix) :] for k in keys]
        return [self.redis[runtime_id][k].get(field) for k in keys]

    async def services_running(self, runtime_id: str, services: list[str] | None = None) -> bool:
        return self.running[runtime_id]

    async def start_services(self, runtime_id: str, services: list[str] | None = None) -> dict[str, Any]:
        self.calls.append("start")
        self.running[runtime_id] = True
        return {}

    async def stop_services(self, runtime_id: str, services: list[str] | None = None) -> list[str]:
        self.calls.append("stop")
        self.running[runtime_id] = False
        return ["api"]

    async def execute_plan(self, runtime_id: str, plan: Any, **kwargs: Any) -> Any:
        assert self.running[runtime_id], "a plan executed before the barrier released the application"
        self.calls.append("execute")
        return await super().execute_plan(runtime_id, plan, **kwargs)


def make_composite_repo(root: Path, *, carts: str = GOOD_CARTS) -> DemoRepo:
    """The Demo Order System with a Redis cart store and a composite dataset declared in bugclone.app.yaml."""
    scratch = root / "git-scratch"
    (scratch / "hooks").mkdir(parents=True)
    (scratch / "gitconfig").write_text("", encoding="utf-8")
    repo = root / "demo-composite"
    shutil.copytree(DEMO_DIR, repo, ignore=shutil.ignore_patterns("__pycache__", "*.pyc", ".pytest_cache"))
    manifest = yaml.safe_load((repo / "bugclone.app.yaml").read_text(encoding="utf-8"))
    manifest["services"].insert(
        1, {"name": "cache", "role": "cache", "image": "redis:7.4-alpine", "internal_port": 6379}
    )
    manifest["services"][-1]["depends_on"] = ["db", "cache"]
    manifest["composite"] = COMPOSITE
    (repo / "bugclone.app.yaml").write_text(yaml.safe_dump(manifest, sort_keys=False), encoding="utf-8")
    write_dataset(repo, carts=carts)
    _git(repo, "init", "-q", "-b", "main", scratch=scratch)
    _git(repo, "add", "-A", scratch=scratch)
    _git(repo, "commit", "-q", "-m", "demo with a composite dataset", scratch=scratch)
    sha = _git(repo, "rev-parse", "HEAD", scratch=scratch)
    return DemoRepo(repo, sha, sha)


async def _run(stack: Any) -> str:
    project = await stack.project()
    source = await stack.source(project, stack.repo.bugged_sha)
    case = await stack.case(project, source)
    plan_id, _ = await stack.submit_plan(case)
    run_id = await stack.start_run(case, plan_id=plan_id)
    await stack.drain()
    return run_id


async def _run_report(stack: Any, run_id: str) -> dict[str, Any]:
    async with stack.ctx.database.session() as session:
        report = (await session.execute(select(Run.report).where(Run.id == run_id))).scalar_one()
    return dict(report or {})


async def _barrier_events(stack: Any, run_id: str) -> list[dict[str, Any]]:
    async with stack.ctx.database.session() as session:
        rows = (await session.execute(select(RunEvent.payload_sanitized).where(RunEvent.run_id == run_id))).scalars()
        payloads = [dict(p or {}) for p in rows]
    return [p["composite_barrier"] for p in payloads if "composite_barrier" in p]


@pytest.mark.req("FP-06", "FT-04")
async def test_reproduce_restores_the_composite_dataset_before_every_evaluation(short_tmp: Path) -> None:
    runner = CompositeFakeRunner()
    async with open_stack(short_tmp / "s", make_composite_repo(short_tmp / "repo"), runner=runner) as stack:
        run_id = await _run(stack)
        run = await stack.run(run_id)
        assert run["status"] == RunStatus.COMPLETED.value, await stack.explain(run_id)
        assert runner.held and all(held == ["api"] for held in runner.held)
        executions = runner.calls.count("execute")
        assert executions >= 4  # baseline + three verification replays
        # every execution is preceded by a full restore behind the barrier and an application start
        for index, call in enumerate(runner.calls):
            if call == "execute":
                before = runner.calls[:index]
                last_start = len(before) - 1 - before[::-1].index("start")
                window = before[: last_start + 1]
                last_reset = len(window) - 1 - window[::-1].index("reset:db")
                assert {"reset:cache", "load:db", "load:cache", "observe:db", "observe:cache"} <= set(
                    window[last_reset:]
                )
        report = await _run_report(stack, run_id)
        text = json.dumps(report)
        assert COMPOSITE_LIMITATION in text
        events = await _barrier_events(stack, run_id)
        assert len(events) == runner.calls.count("start")
        assert all(e["state"] == "released" and e["fixture_set_id"] == "fs-demo-orders-cache" for e in events)
        assert len(report["composite_barriers"]) == len(events), await stack.explain(run_id)


@pytest.mark.req("FP-06", "FT-04")
async def test_reproduce_fails_without_starting_the_application_when_the_barrier_stays_closed(short_tmp: Path) -> None:
    runner = CompositeFakeRunner()
    repo = make_composite_repo(short_tmp / "repo", carts=DANGLING_CARTS)
    async with open_stack(short_tmp / "s", repo, runner=runner) as stack:
        run_id = await _run(stack)
        run = await stack.run(run_id)
        assert run["status"] == RunStatus.FAILED.value, await stack.explain(run_id)
        assert "start" not in runner.calls and "execute" not in runner.calls
        events = await _barrier_events(stack, run_id)
        assert events and events[0]["state"] == "failed"
        assert events[0]["findings"][0]["code"] == "dangling_reference"
        error = (await _run_report(stack, run_id))["error"]
        assert error["type"] == "CompositeBarrierFailed" and error["code"] == "VALIDATION_FAILED"
