# SPDX-License-Identifier: Apache-2.0
"""Test kit for bugclone-orchestrator: in-memory runner/engine doubles and an API + worker stack.

``FakeRunner`` implements the runner surface the orchestrator uses (provision, leases, cleanup,
database reset/load/introspection, plan execution) on SQLite, and simulates the fictional Demo Order
System: ``GET /orders/{id}`` and ``POST /orders/{id}/ship`` with the planted over-shipment bug, fixed
when the snapshot contains the known-good patch. Receipts are judged by the *real* oracle.
``FakeEngine`` delegates graph closure to the pure-Python reference implementation of the Rust engine
and performs a deterministic one-row-at-a-time reduction. Everything is synthetic.
"""

from __future__ import annotations

import asyncio
import contextlib
import dataclasses
import json
import os
import re
import shutil
import sqlite3
import subprocess
from collections.abc import AsyncIterator
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import httpx
import yaml

from bugclone_api.app import create_app
from bugclone_api.bootstrap import bootstrap
from bugclone_api.settings import Settings
from bugclone_domain.compile import ExecutablePlan
from bugclone_domain.enums import SandboxState
from bugclone_domain.errors import ConflictError, NotFoundError, ValidationFailedError
from bugclone_domain.ids import new_id
from bugclone_domain.models.app import ApprovedLaunchManifest, CleanupReceipt, LaunchManifest, LeaseToken, RuntimeRef
from bugclone_domain.models.dataset import DatasetSchema, Fixture, RowRef
from bugclone_domain.models.engine import (
    BestCandidate,
    CandidateGenerateInput,
    CandidateGenerateResult,
    CandidateProposal,
    GenerationProvenance,
    GraphClosureResult,
    ReduceCoverage,
    ReduceNextInput,
    ReduceNextResult,
)
from bugclone_domain.models.oracle import (
    ExecutionReceipt,
    HttpAction,
    HttpObservation,
    InfraStatus,
    OracleSpec,
    SqlObservationResult,
    SqlObserveAction,
)
from bugclone_engine import reference as engine_reference
from bugclone_orchestrator.config import OrchestratorConfig
from bugclone_orchestrator.context import WorkerContext, build_context
from bugclone_orchestrator.executor import LocalExecutor

REPO_ROOT = Path(__file__).resolve().parents[3]
DEMO_DIR = REPO_ROOT / "examples" / "demo-order-system"
WAREHOUSE_DIR = REPO_ROOT / "examples" / "warehouse-crm"
DATA_DIR = Path(__file__).resolve().parent / "data"
FIX_MARKER = "QUANTITY_EXCEEDS_REMAINING"
API = "/api/v1"

SQLITE_DDL = """
CREATE TABLE customers (id INTEGER PRIMARY KEY, name TEXT NOT NULL, contact_email TEXT NOT NULL UNIQUE,
    region TEXT NOT NULL, created_at TEXT NOT NULL);
CREATE TABLE products (id INTEGER PRIMARY KEY, sku TEXT NOT NULL UNIQUE, name TEXT NOT NULL,
    unit_price NUMERIC NOT NULL CHECK (unit_price > 0));
CREATE TABLE orders (id INTEGER PRIMARY KEY, customer_id INTEGER NOT NULL REFERENCES customers (id),
    product_id INTEGER NOT NULL REFERENCES products (id), ordered_quantity INTEGER NOT NULL CHECK (ordered_quantity > 0),
    status TEXT NOT NULL CHECK (status IN ('open', 'fulfilled', 'cancelled')), placed_at TEXT NOT NULL);
CREATE TABLE shipments (id INTEGER PRIMARY KEY, order_id INTEGER NOT NULL REFERENCES orders (id),
    quantity INTEGER NOT NULL CHECK (quantity > 0), shipped_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP);
"""


def now() -> datetime:
    return datetime.now(UTC)


def synthetic_png(width: int = 64, height: int = 32) -> bytes:
    """A small synthetic PNG (solid colour, no metadata)."""
    import io

    from PIL import Image

    buffer = io.BytesIO()
    Image.new("RGB", (width, height), (240, 240, 240)).save(buffer, format="PNG")
    return buffer.getvalue()


def demo_oracle() -> OracleSpec:
    return OracleSpec.model_validate(yaml.safe_load((DEMO_DIR / "oracle.yaml").read_text(encoding="utf-8")))


# ------------------------------------------------------------------------------------------ runner
@dataclass
class FakeSandbox:
    manifest: LaunchManifest
    lease: LeaseToken
    status: SandboxState
    fixed: bool
    expires_at: datetime
    db: sqlite3.Connection | None = None
    schema_resets: int = 0


@dataclass
class FakeRunner:
    """Runner double (same method surface as ``bugclone_runner.DockerRunner``)."""

    executor_id: str = "worker-test"
    needs_egress: bool = False
    unhealthy: bool = False
    infra_failures: int = 0
    home: Path | None = None
    records: dict[str, FakeSandbox] = field(default_factory=dict)
    provisioned: list[str] = field(default_factory=list)
    cleaned: list[str] = field(default_factory=list)
    offline_build_failures: int = 0
    executions: int = 0
    loads: int = 0

    @property
    def live(self) -> list[str]:
        return [rid for rid, rec in self.records.items() if rec.status != SandboxState.CLEANED]

    def _ref(self, runtime_id: str, rec: FakeSandbox) -> RuntimeRef:
        return RuntimeRef(
            runtime_id=runtime_id,
            run_id=rec.manifest.run_id,
            status=rec.status,
            network_name=f"bctest-net-{runtime_id}",
            endpoints={s.name: f"http://{s.name}:8000" for s in rec.manifest.services},
            expires_at=rec.expires_at,
            executor_id=self.executor_id,
        )

    def _record(self, runtime_id: str) -> FakeSandbox:
        rec = self.records.get(runtime_id)
        if rec is None or rec.status == SandboxState.CLEANED:
            raise NotFoundError("sandbox not found")
        return rec

    async def provision(
        self, approved: ApprovedLaunchManifest, lease: LeaseToken, *, snapshot_dir: Path | None
    ) -> RuntimeRef:
        manifest = approved.manifest
        if self.needs_egress and not manifest.build_egress_allowed:
            self.offline_build_failures += 1
            raise ValidationFailedError("image build failed", details={"build_network": "none"})
        orders = (snapshot_dir / "app" / "orders.py") if snapshot_dir else None
        fixed = bool(orders and orders.is_file() and FIX_MARKER in orders.read_text(encoding="utf-8"))
        runtime_id = f"rt{new_id()[:20].lower()}"
        status = SandboxState.UNHEALTHY if self.unhealthy else SandboxState.READY
        rec = FakeSandbox(
            manifest=manifest,
            lease=lease,
            status=status,
            fixed=fixed,
            expires_at=now() + timedelta(seconds=manifest.runtime.ttl_seconds),
        )
        self.records[runtime_id] = rec
        self.provisioned.append(runtime_id)
        return self._ref(runtime_id, rec)

    def runtime_ref(self, runtime_id: str) -> RuntimeRef:
        return self._ref(runtime_id, self._record(runtime_id))

    async def renew_lease(self, runtime_id: str, lease: LeaseToken) -> RuntimeRef:
        rec = self._record(runtime_id)
        if lease.lease_id != rec.lease.lease_id:
            raise ConflictError("lease mismatch")
        rec.lease = lease
        return self._ref(runtime_id, rec)

    async def cleanup(self, runtime_id: str, reason: str) -> CleanupReceipt:
        rec = self.records.get(runtime_id)
        if rec is not None and rec.status != SandboxState.CLEANED:
            if rec.db is not None:
                rec.db.close()
                rec.db = None
            rec.status = SandboxState.CLEANED
            self.cleaned.append(runtime_id)
        return CleanupReceipt(runtime_id=runtime_id, cleaned=True, reason=reason)

    async def reap_expired(self, *, now: datetime | None = None) -> list[CleanupReceipt]:
        moment = now or datetime.now(UTC)
        expired = [
            rid for rid, rec in self.records.items() if rec.status != SandboxState.CLEANED and rec.expires_at <= moment
        ]
        return [await self.cleanup(rid, "ttl_expired") for rid in expired]

    # -------------------------------------------------------------- database
    async def reset_database(self, runtime_id: str, *, schema_sql: str, service: str) -> None:
        rec = self._record(runtime_id)
        assert "CREATE TABLE public.orders" in schema_sql
        if rec.db is not None:
            rec.db.close()
        db = sqlite3.connect(":memory:", isolation_level=None)
        db.execute("PRAGMA foreign_keys = ON")
        db.executescript(SQLITE_DDL)
        rec.db = db
        rec.schema_resets += 1

    async def introspect_postgres(self, runtime_id: str, *, service: str, query: str) -> list[dict[str, Any]]:
        self._record(runtime_id)
        doc = json.loads((DATA_DIR / "demo-pg-introspection.json").read_text(encoding="utf-8"))
        return [{"bugclone_introspection": doc}]

    async def load_fixture_sql(
        self, runtime_id: str, sql: str, *, service: str, timeout_s: float | None = None
    ) -> dict[str, Any]:
        rec = self._record(runtime_id)
        assert rec.db is not None, "load before reset"
        self.loads += 1
        lines = []
        for line in sql.splitlines():
            head = line.strip().upper()
            if not head or head.startswith(("--", "SET ", "BEGIN", "COMMIT")):
                continue
            lines.append(line)
        script = "\n".join(lines).replace('"public".', "")
        try:
            rec.db.execute("BEGIN")
            _exec_script(rec.db, script)
            rec.db.execute("COMMIT")
        except sqlite3.DatabaseError as exc:
            with contextlib.suppress(sqlite3.Error):
                rec.db.execute("ROLLBACK")
            return {"loaded": False, "error_class": "integrity_error", "detail": type(exc).__name__}
        counts = {
            f"public.{t}": int(rec.db.execute(f"SELECT COUNT(*) FROM {t}").fetchone()[0])
            for t in ("customers", "products", "orders", "shipments")
        }
        return {"loaded": True, "row_counts": counts, "error_class": None}

    # -------------------------------------------------------------- execution
    async def execute_plan(
        self,
        runtime_id: str,
        plan: ExecutablePlan,
        *,
        run_id: str,
        candidate_hash: str | None = None,
        limits: Any = None,
        bodies: Any = None,
        event_plans: Any = None,
    ) -> ExecutionReceipt:
        rec = self._record(runtime_id)
        self.executions += 1
        started = now()
        if self.infra_failures > 0:
            self.infra_failures -= 1
            return ExecutionReceipt(
                receipt_id=new_id(),
                run_id=run_id,
                runtime_id=runtime_id,
                candidate_hash=candidate_hash,
                started_at=started,
                finished_at=now(),
                infra=InfraStatus(target_healthy=False, runner_ok=False, errors=["target_unreachable"]),
            )
        http: list[HttpObservation] = []
        sql: list[SqlObservationResult] = []
        total = sum(len(actions) for _, actions in plan.phases())
        reached = 0
        for phase, actions in plan.phases():
            for action in actions:
                if isinstance(action, HttpAction):
                    spec = plan.requests[action.request]
                    path = spec.path.format(**{k: v for k, v in plan.variables.items()})
                    status, body = _demo_http(rec, spec.method, path, spec.body or {})
                    http.append(
                        HttpObservation(
                            phase=phase,
                            request=action.request,
                            method=spec.method,
                            path=path,
                            operation_id=spec.operation_id,
                            status=status,
                            json_body=body,
                        )
                    )
                elif isinstance(action, SqlObserveAction):
                    query = re.sub(r"::\w+", "", plan.sql_observations[action.observation].sql)
                    assert rec.db is not None
                    cur = rec.db.execute(query)
                    names = [d[0] for d in cur.description or []]
                    rows = [dict(zip(names, row, strict=True)) for row in cur.fetchall()]
                    sql.append(SqlObservationResult(phase=phase, name=action.observation, rows=rows))
                reached += 1
        return ExecutionReceipt(
            receipt_id=new_id(),
            run_id=run_id,
            runtime_id=runtime_id,
            candidate_hash=candidate_hash,
            started_at=started,
            finished_at=now(),
            http=http,
            sql=sql,
            reached_actions=reached,
            total_actions=total,
        )


PG_ONLY_STATEMENTS = ("SELECT PG_CATALOG.SETVAL", "SET ")


def _exec_script(db: sqlite3.Connection, script: str) -> None:
    """Execute PostgreSQL fixture SQL on SQLite: identity overrides and sequence resets are
    PostgreSQL-only bookkeeping and are dropped."""
    statement = ""
    for line in script.splitlines(keepends=True):
        statement += line
        if sqlite3.complete_statement(statement):
            _exec_one(db, statement)
            statement = ""
    if statement.strip():
        _exec_one(db, statement)


def _exec_one(db: sqlite3.Connection, statement: str) -> None:
    if statement.strip().upper().startswith(PG_ONLY_STATEMENTS):
        return
    db.execute(statement.replace(" OVERRIDING SYSTEM VALUE", ""))


def _demo_http(rec: FakeSandbox, method: str, path: str, body: dict[str, Any]) -> tuple[int, Any]:
    """The Demo Order System's two endpoints used by the oracle (bugged unless the fix is present)."""
    db = rec.db
    if db is None:
        return 503, {"error": {"code": "DB_UNAVAILABLE"}}
    match = re.fullmatch(r"/orders/(\d+)(/ship)?", path)
    if match is None:
        return 404, {"error": {"code": "NOT_FOUND"}}
    order_id = int(match.group(1))
    row = db.execute(
        "SELECT o.id, o.ordered_quantity, o.status FROM orders o JOIN customers c ON c.id = o.customer_id "
        "JOIN products p ON p.id = o.product_id WHERE o.id = ?",
        (order_id,),
    ).fetchone()
    if row is None:
        return 404, {"error": {"code": "ORDER_NOT_FOUND"}}
    shipped = int(
        db.execute("SELECT COALESCE(SUM(quantity), 0) FROM shipments WHERE order_id = ?", (order_id,)).fetchone()[0]
    )
    ordered, status = int(row[1]), str(row[2])
    if method.upper() == "GET" and match.group(2) is None:
        return 200, {
            "id": order_id,
            "ordered": ordered,
            "shipped": shipped,
            "remaining": ordered - shipped,
            "status": status,
        }
    if method.upper() == "POST" and match.group(2):
        quantity = int(body.get("quantity", 0))
        if status != "open":
            return 409, {"error": {"code": "ORDER_NOT_OPEN"}}
        limit = ordered - shipped if rec.fixed else ordered
        if quantity > limit:
            code = "QUANTITY_EXCEEDS_REMAINING" if rec.fixed else "QUANTITY_EXCEEDS_ORDER"
            return 409, {"error": {"code": code}}
        db.execute(
            "INSERT INTO shipments (order_id, quantity, shipped_at) VALUES (?, ?, '2026-04-17T10:00:00Z')",
            (order_id, quantity),
        )
        return 201, {"order_id": order_id, "quantity": quantity}
    return 405, {"error": {"code": "METHOD_NOT_ALLOWED"}}


# ------------------------------------------------------------------------------------------ engine
def _key(table: Any, row: dict[str, Any]) -> list[Any]:
    return [row.get(c) for c in table.primary_key]


def demo_trigger_holds(fixture: Fixture) -> bool:
    """The demo trigger: some open order of at least 6 units has fewer than 6 units left to ship."""
    shipped: dict[Any, int] = {}
    for row in fixture.tables.get("public.shipments", []):
        shipped[row["order_id"]] = shipped.get(row["order_id"], 0) + int(row["quantity"])  # type: ignore[call-overload]
    return any(
        o["status"] == "open"
        and int(o["ordered_quantity"]) >= 6  # type: ignore[call-overload]
        and int(o["ordered_quantity"]) - shipped.get(o["id"], 0) < 6  # type: ignore[call-overload]
        for o in fixture.tables.get("public.orders", [])
    )


def demo_rule_holds(fixture: Fixture) -> bool:
    """The demo domain rule: no stored order has more shipped than ordered."""
    shipped: dict[Any, int] = {}
    for row in fixture.tables.get("public.shipments", []):
        shipped[row["order_id"]] = shipped.get(row["order_id"], 0) + int(row["quantity"])  # type: ignore[call-overload]
    return all(
        shipped.get(o["id"], 0) <= int(o["ordered_quantity"])  # type: ignore[call-overload]
        for o in fixture.tables.get("public.orders", [])
    )


def predicate_truth(
    request: CandidateGenerateInput, fixture: Fixture, witness_holds: bool
) -> tuple[list[str], list[str]]:
    """``(satisfied, unsatisfied)`` ids on ``fixture``: witnesses (``exists``) by ``witness_holds``, rules
    (``forall``) by the demo domain rule."""
    satisfied: list[str] = []
    unsatisfied: list[str] = []
    for p in request.predicates:
        holds = demo_rule_holds(fixture) if p.quantifier == "forall" else witness_holds
        (satisfied if holds != p.negate else unsatisfied).append(p.id)
    return satisfied, unsatisfied


@dataclass
class FakeEngine:
    """Engine double: reference closure + deterministic single-row ddmin; demo negative control."""

    calls: list[str] = field(default_factory=list)
    closed: bool = False

    async def closure(
        self, schema: DatasetSchema, fixture: Fixture, roots: list[RowRef], include_children_via: list[str]
    ) -> GraphClosureResult:
        self.calls.append("closure")
        return engine_reference.closure(schema, fixture, roots, include_children_via)

    async def reduce_next(self, request: ReduceNextInput) -> ReduceNextResult:
        self.calls.append("reduce")
        schema = request.db_schema
        state = dict(request.state or {})
        current = Fixture.model_validate(state.get("current") or request.reference_fixture.model_dump(mode="json"))
        pos = int(state.get("pos", 0))
        tested = int(state.get("tested", 0))
        pending = state.get("pending")
        if request.last_result is not None and pending is not None:
            tested += 1
            if request.last_result.outcome == "matched":
                current = Fixture.model_validate(pending)
            else:
                pos += 1
        roots = {(r.table, json.dumps(r.key)) for r in request.roots}
        removable: list[tuple[str, int]] = []
        for name in sorted(current.tables):
            table = schema.table(name)
            for index, row in enumerate(current.tables[name]):
                if (name, json.dumps(_key(table, row))) not in roots:
                    removable.append((name, index))
        best_hash, best_bytes = engine_reference.fixture_hash(current)
        best = BestCandidate(candidate_hash=best_hash, fixture=current, row_count=current.row_count(), bytes=best_bytes)
        coverage = ReduceCoverage(tested_removals=tested, total_removals=tested + max(0, len(removable) - pos))
        if pos >= len(removable):
            return ReduceNextResult(
                state={"current": current.model_dump(mode="json"), "pos": pos, "tested": tested, "pending": None},
                candidate=None,
                done=True,
                status="one_minimal",
                best=best,
                coverage=coverage,
                evaluations=tested,
            )
        table_name, index = removable[pos]
        tables = {k: list(v) for k, v in current.tables.items()}
        removed_row = tables[table_name].pop(index)
        if not tables[table_name]:
            del tables[table_name]
        candidate = Fixture(tables=tables)
        cand_hash, cand_bytes = engine_reference.fixture_hash(candidate)
        return ReduceNextResult(
            state={
                "current": current.model_dump(mode="json"),
                "pos": pos,
                "tested": tested,
                "pending": candidate.model_dump(mode="json"),
            },
            candidate=CandidateProposal(
                candidate_hash=cand_hash,
                fixture=candidate,
                row_count=candidate.row_count(),
                bytes=cand_bytes,
                removed=[RowRef(table=table_name, key=_key(schema.table(table_name), removed_row))],
            ),
            done=False,
            status="searching",
            best=best,
            coverage=coverage,
            evaluations=tested,
        )

    async def generate(self, request: CandidateGenerateInput) -> CandidateGenerateResult:
        self.calls.append(f"generate:{request.strategy}")
        if request.strategy != "negative_control" or request.base_fixture is None:
            raise ValidationFailedError("the fake engine only generates negative controls")
        # Like the real solver on the demo trigger: it cannot falsify the aggregate arithmetic, so
        # the base comes back unchanged and the trigger is reported as still holding when it does.
        fixture = request.base_fixture
        satisfied, unsatisfied = predicate_truth(request, fixture, demo_trigger_holds(fixture))
        digest, size = engine_reference.fixture_hash(fixture)
        return CandidateGenerateResult(
            fixture=fixture,
            candidate_hash=digest,
            row_count=fixture.row_count(),
            bytes=size,
            satisfied=satisfied,
            unsatisfied=unsatisfied,
            provenance=GenerationProvenance(seed=request.seed, generator_version="fake-1", strategy=request.strategy),
        )

    async def close(self) -> None:
        self.closed = True


# ------------------------------------------------------------------------------------------ demo repo
@dataclass(frozen=True)
class DemoRepo:
    path: Path
    bugged_sha: str
    fixed_sha: str

    def checkout(self, sha: str, dest: Path) -> Path:
        """``git archive`` of one revision into ``dest`` (an independent source tree)."""
        dest.mkdir(parents=True, exist_ok=True)
        archive = dest.parent / f"{dest.name}.tar"
        git_env = {k: v for k, v in os.environ.items() if not k.startswith("GIT_")}
        subprocess.run(
            ["git", "-C", str(self.path), "archive", "--format=tar", "-o", str(archive), sha],
            check=True,
            env=git_env,
            capture_output=True,
        )
        import tarfile

        with tarfile.open(archive) as tar:
            tar.extractall(dest, filter="data")
        archive.unlink()
        return dest


def _git(repo: Path, *args: str, scratch: Path) -> str:
    env = {k: v for k, v in os.environ.items() if not k.startswith("GIT_")}
    env.update(
        {
            "GIT_CONFIG_GLOBAL": str(scratch / "gitconfig"),
            "GIT_CONFIG_NOSYSTEM": "1",
            "GIT_AUTHOR_NAME": "BugClone Demo",
            "GIT_AUTHOR_EMAIL": "demo@example.invalid",
            "GIT_COMMITTER_NAME": "BugClone Demo",
            "GIT_COMMITTER_EMAIL": "demo@example.invalid",
            "GIT_AUTHOR_DATE": "2026-01-05T09:00:00+00:00",
            "GIT_COMMITTER_DATE": "2026-01-05T09:00:00+00:00",
        }
    )
    argv = [
        "git",
        "-c",
        "commit.gpgsign=false",
        "-c",
        "core.autocrlf=false",
        "-c",
        f"core.hooksPath={scratch / 'hooks'}",
    ]
    out = subprocess.run([*argv, "-C", str(repo), *args], check=True, capture_output=True, text=True, env=env)
    return out.stdout.strip()


def make_example_repo(root: Path, example: Path, patches: tuple[str, ...]) -> DemoRepo:
    """Two-commit git repository of an example app: bugged, then its known-good patches applied.

    ``scripts/demo/setup_demo_repos.py`` builds the same history but drops ``patches/`` while
    ``bugclone.app.yaml`` still lists the patch, which the app adapter rejects (see README,
    cross-package requests); the manifest is therefore committed unchanged here."""
    scratch = root / "git-scratch"
    (scratch / "hooks").mkdir(parents=True)
    (scratch / "gitconfig").write_text("", encoding="utf-8")
    repo = root / example.name
    shutil.copytree(example, repo, ignore=shutil.ignore_patterns("__pycache__", "*.pyc", ".pytest_cache"))
    _git(repo, "init", "-q", "-b", "main", scratch=scratch)
    _git(repo, "add", "-A", scratch=scratch)
    _git(repo, "commit", "-q", "-m", f"{example.name} (bugged)", scratch=scratch)
    bugged = _git(repo, "rev-parse", "HEAD", scratch=scratch)
    for patch in patches:
        _git(repo, "apply", "--whitespace=nowarn", f"patches/{patch}", scratch=scratch)
    _git(repo, "add", "-A", scratch=scratch)
    _git(repo, "commit", "-q", "-m", "Known-good fix", scratch=scratch)
    fixed = _git(repo, "rev-parse", "HEAD", scratch=scratch)
    return DemoRepo(repo, bugged, fixed)


def make_demo_repo(root: Path) -> DemoRepo:
    """The Demo Order System: bugged, then ``fix-overshipment.patch``."""
    return make_example_repo(root, DEMO_DIR, ("fix-overshipment.patch",))


def make_warehouse_repo(root: Path) -> DemoRepo:
    """``examples/warehouse-crm``: both planted defects, then both known-good patches."""
    return make_example_repo(
        root, WAREHOUSE_DIR, ("fix-allocation-overcommit.patch", "fix-idempotent-shipment-event.patch")
    )


# ------------------------------------------------------------------------------------------ stack
FAST_CONFIG = OrchestratorConfig(
    concurrency=1,
    poll_interval_s=0.05,
    heartbeat_interval_s=5,
    run_lease_s=30,
    activity_lease_s=60,
    outbox_lease_s=60,
    reaper_interval_s=60,
    cleanup_timeout_s=30,
    max_run_retries=2,
    retry_base_s=0.0,
    retry_max_s=0.0,
    max_synthesis_candidates=1,
)


@dataclass
class Stack:
    """The real API (httpx ASGI, owner token) and a worker context over one temporary home."""

    home: Path
    settings: Settings
    client: httpx.AsyncClient
    ctx: WorkerContext
    runner: Any
    engine: Any
    repo: DemoRepo
    app: Any

    def executor(self, **kwargs: Any) -> LocalExecutor:
        return LocalExecutor(self.ctx, plugin_entry_points=kwargs.pop("plugin_entry_points", []), **kwargs)

    def with_context(self, **changes: Any) -> WorkerContext:
        return dataclasses.replace(self.ctx, **changes)

    # -------------------------------------------------------------- API helpers
    async def post(self, path: str, body: dict[str, Any], expect: int | tuple[int, ...] = (200, 201, 202)) -> Any:
        response = await self.client.post(f"{API}{path}", json=body)
        codes = (expect,) if isinstance(expect, int) else expect
        assert response.status_code in codes, response.text
        return response.json()

    async def get(self, path: str) -> Any:
        response = await self.client.get(f"{API}{path}")
        assert response.status_code == 200, response.text
        return response.json()

    async def project(self) -> str:
        return str((await self.post("/projects", {"name": f"Demo {new_id()[:6]}"}))["id"])

    async def source(self, project_id: str, sha: str) -> str:
        body = {"kind": "git_revision", "repo_path": str(self.repo.path), "commit": sha}
        return str((await self.post(f"/projects/{project_id}/sources", body))["id"])

    async def case(self, project_id: str, source_id: str, **extra: Any) -> str:
        body = {
            "title": "Shipping an open order ships more than was ordered",
            "description": (
                "Order 1042 was ordered 15 units and 12 were already shipped. Shipping 6 more units succeeded "
                "and the order now shows Shipped 18 / Ordered 15. Shipped must never exceed ordered."
            ),
            "expected": {"kind": "text", "text": "shipped <= ordered after shipping"},
            "observed": {"kind": "text", "text": "Shipped 18 / Ordered 15"},
            "source_id": source_id,
            **extra,
        }
        return str((await self.post(f"/projects/{project_id}/cases", body))["id"])

    async def attach_evidence(self, case_id: str, content: bytes, *, role: str, name: str, media_type: str) -> str:
        """Upload ``content`` to the case's project, attach it to the case and validate it (worker)."""
        case = await self.get(f"/cases/{case_id}")
        response = await self.client.post(
            f"{API}/projects/{case['project_id']}/artifacts",
            files={"file": (name, content, media_type)},
            data={"role": role},
        )
        assert response.status_code in (201, 202), response.text
        artifact_id = str(response.json()["id"])
        await self.post(f"/cases/{case_id}/artifacts", {"artifact_id": artifact_id, "role": role})
        await self.drain()
        artifact = await self.get(f"/artifacts/{artifact_id}")
        assert artifact["status"] == "VALIDATED", artifact
        return artifact_id

    async def submit_plan(self, case_id: str, *, approve: bool = True) -> tuple[str, str]:
        plan = {
            "plan_id": "overshipment-plan",
            "case_id": case_id,
            "oracle": demo_oracle().model_dump(mode="json", by_alias=True, exclude_none=True),
            "fixture_strategy": {"data_mode": "synthetic_only", "root_tables": ["public.orders"]},
            "provenance": {"planner": "human"},
        }
        out = await self.post(f"/cases/{case_id}/plans", {"plan": plan})
        approval_id = str(out["plan_approval_id"])
        if approve:
            await self.approve(approval_id)
        return str(out["plan"]["plan_id"]), approval_id

    async def approve(self, approval_id: str, decision: str = "approve") -> dict[str, Any]:
        approval = await self.get(f"/approvals/{approval_id}")
        body = {"decision": decision, "reviewed_scope_hash": approval["scope_hash"]}
        return dict(await self.post(f"/approvals/{approval_id}/decide", body))

    async def start_run(self, case_id: str, *, plan_id: str | None = None, key: str | None = None, **extra: Any) -> str:
        body: dict[str, Any] = {"idempotency_key": key or new_id(), **extra}
        if plan_id:
            body["plan_id"] = plan_id
        return str((await self.post(f"/cases/{case_id}/runs", body))["id"])

    async def run(self, run_id: str) -> dict[str, Any]:
        return dict(await self.get(f"/runs/{run_id}"))

    async def explain(self, run_id: str) -> str:
        """Run status, report and event trail (assertion messages)."""
        from sqlalchemy import select

        from bugclone_api.db.models import Run, RunEvent

        async with self.ctx.database.session() as session:
            run = await session.get(Run, run_id)
            events = (
                (await session.execute(select(RunEvent).where(RunEvent.run_id == run_id).order_by(RunEvent.seq)))
                .scalars()
                .all()
            )
            report = dict(run.report or {})
            if isinstance(report.get("dataset"), dict):
                report["dataset"] = {k: v for k, v in report["dataset"].items() if k != "candidates"}
            lines = [f"status={run.status} verdict={run.verdict} report={json.dumps(report, default=str)[:6000]}"]
            for e in events:
                lines.append(f"  {e.seq} {e.event_type} {e.stage} {e.state} {json.dumps(e.payload_sanitized)[:400]}")
        return "\n".join(lines)

    async def drain(self, executor: LocalExecutor | None = None, *, rounds: int = 10) -> LocalExecutor:
        """Process outbox messages and runs until nothing is claimable."""
        executor = executor or self.executor()
        for _ in range(rounds):
            report = await executor.run_once()
            if not report.runs and not (report.messages_done + report.messages_failed + report.messages_dead):
                break
        return executor


@contextlib.asynccontextmanager
async def open_stack(
    root: Path,
    repo: DemoRepo,
    *,
    runner: Any | None = None,
    engine: Any | None = None,
    config: OrchestratorConfig = FAST_CONFIG,
    use_real_backends: bool = False,
    executor_id: str = "worker-test",
    **settings_overrides: Any,
) -> AsyncIterator[Stack]:
    home = root / "home"
    settings = Settings(
        home=home,
        api_url="http://testserver",
        rate_limit_per_second=1000.0,
        rate_limit_burst=10_000,
        auth_failure_burst=1000,
        oidc_issuer=None,
        oidc_audience=None,
        oidc_jwks_url=None,
        **settings_overrides,
    )
    await bootstrap(settings)
    token = settings.token_file.read_text(encoding="utf-8").strip()
    app = create_app(settings)
    state = app.state.bugclone
    await state.ensure_ready()
    ctx = build_context(settings, config=config, executor_id=executor_id)
    if not use_real_backends:
        fake_runner = runner if runner is not None else FakeRunner()
        fake_engine = engine if engine is not None else FakeEngine()
        ctx = dataclasses.replace(ctx, runner_factory=lambda: fake_runner, engine_factory=lambda: fake_engine)
    else:
        fake_runner, fake_engine = None, None
    transport = httpx.ASGITransport(app=app, client=("127.0.0.1", 50123))
    async with httpx.AsyncClient(
        transport=transport, base_url="http://testserver", headers={"Authorization": f"Bearer {token}"}, timeout=60
    ) as client:
        try:
            yield Stack(
                home=home,
                settings=settings,
                client=client,
                ctx=ctx,
                runner=fake_runner,
                engine=fake_engine,
                repo=repo,
                app=app,
            )
        finally:
            await state.close()
            await ctx.database.dispose()
            await asyncio.sleep(0)


# ------------------------------------------------------------------------------------------ model calls
class ModelCallCounter:
    """Counts (and refuses) every model call path: provider factories, providers and the guarded caller."""

    def __init__(self, monkeypatch: Any) -> None:
        import bugclone_llm
        import bugclone_llm.factory
        from bugclone_llm.providers.base import BaseProvider
        from bugclone_llm.providers.mock import MockProvider

        self.calls = 0

        def refuse(*_args: Any, **_kwargs: Any) -> Any:
            self.calls += 1
            raise AssertionError("replay must not call a model")

        async def refuse_async(*_args: Any, **_kwargs: Any) -> Any:
            return refuse()

        for target, name in (
            (bugclone_llm.factory, "get_provider"),
            (bugclone_llm.factory, "provider_from_env"),
            (bugclone_llm, "get_provider"),
            (bugclone_llm, "provider_from_env"),
        ):
            monkeypatch.setattr(target, name, refuse)
        monkeypatch.setattr(MockProvider, "generate", refuse_async)
        monkeypatch.setattr(BaseProvider, "generate", refuse_async)
        monkeypatch.setattr(bugclone_llm.StructuredCaller, "call", refuse_async)
