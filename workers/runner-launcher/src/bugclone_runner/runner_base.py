# SPDX-License-Identifier: Apache-2.0
"""Backend-independent sandbox runner logic shared by the Docker and Kubernetes runners.

Subclasses provide the container primitives (run a runner-image segment, exec in a service, run a
browser segment, list running services, collect logs, pipe SQL into the database service); this
base implements plan execution (segments, ordering, variables, receipt merging), database
reset/load/introspection, leases and the sandbox state record.
"""

from __future__ import annotations

import asyncio
import json
import secrets
import time
from abc import ABC, abstractmethod
from collections import Counter
from collections.abc import Mapping
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any

from pydantic import ValidationError as PydanticValidationError

from bugclone_domain.compile import ExecutablePlan, compile_executable_plan
from bugclone_domain.enums import SandboxState
from bugclone_domain.errors import (
    BackendUnavailableError,
    ConflictError,
    PolicyDeniedError,
    UnsupportedError,
    ValidationFailedError,
)
from bugclone_domain.ids import new_id
from bugclone_domain.models.app import LeaseToken, RuntimeRef, ServiceRole, ServiceSpec
from bugclone_domain.models.oracle import (
    ApprovedTestPlan,
    CommandAction,
    CommandObservation,
    ExecutionReceipt,
    InfraStatus,
    UiAction,
    UiObservation,
)
from bugclone_domain.models.platform import redis_key_glob, redis_key_id
from bugclone_domain.protocols import ExecutionLimits, SeedPlan
from bugclone_runner.auth import MAX_TOKEN_OUTPUT, AuthDeclaration, TokenVault, parse_token_map
from bugclone_runner.composite_stores import (
    is_redis_key_field,
    mongo_observe_script,
    mongo_observed_values,
    parse_redis_values,
    pg_observe_query,
    pg_observed_values,
    redis_scan_keys,
)
from bugclone_runner.constants import MAX_SANDBOX_LIFETIME_SECONDS
from bugclone_runner.context import ActorCredential, EventPlanBinding, SandboxContext
from bugclone_runner.envs import (
    ActorCredentials,
    ActorCredentialSource,
    EnvValueSource,
    SyntheticEnv,
    is_postgres,
    load_or_create_key,
)
from bugclone_runner.postgres import (
    COUNTS_MARKER,
    INTROSPECTION_QUERY,
    JSON_MARKER,
    LOAD_PREAMBLE_LINES,
    OWN_TX_PREAMBLE_LINES,
    load_script,
    own_transaction_script,
    parse_marker_json,
    parse_psql_error,
    psql_argv,
    query_script,
    reset_script,
    row_counts_script,
)
from bugclone_runner.proc import ProcResult
from bugclone_runner.receipts import bound_receipt, excerpt, infra_error_receipt, merge_receipts, utcnow
from bugclone_runner.sandbox_state import (
    SandboxRecord,
    read_record,
    sandbox_dir,
    sandboxes_root,
    write_record,
)
from bugclone_runner.seeding import (
    ENGINE_MONGO,
    ENGINE_MYSQL,
    ENGINE_POSTGRES,
    ENGINE_REDIS,
    FORMAT_REDIS_COMMANDS,
    FORMAT_SQL,
    REDIS_RESET_COMMAND,
    as_json,
    as_text,
    check_format,
    last_json_line,
    mongo_client_argv,
    mysql_client_argv,
    parse_load_order,
    parse_mongo_error,
    parse_mysql_error,
    parse_redis_commands,
    parse_redis_replies,
    redis_cli_argv,
    redis_cli_line,
    redis_fixture_commands,
    service_engine,
    write_file_argv,
)
from bugclone_runner.segments import Segment, plan_segments, sub_plan, total_actions
from bugclone_runner.sqltext import SqlTextError, has_transaction_control

SHELL_EXIT_CODES = (125, 126, 127)

_MONGO_COUNTS_SCRIPT = """const bugcloneCounts = {};
for (const name of db.getCollectionNames()) {
  if (!name.startsWith('system.')) bugcloneCounts[name] = db.getCollection(name).countDocuments({});
}
print(EJSON.stringify(bugcloneCounts, { relaxed: true }));
"""


class _FixtureRejected(Exception):
    """A fixture the datastore adapter refused to render (an invalid candidate, not an error)."""

    def __init__(self, error_class: str, **detail: Any) -> None:
        super().__init__(error_class)
        self.result: dict[str, Any] = {
            "loaded": False,
            "error_class": error_class,
            "sqlstate": None,
            "line": None,
            "detail": {k: v for k, v in detail.items() if v is not None},
        }


def _schema_from_rows(datastores: Any, adapter: Any, rows: list[dict[str, Any]]) -> Any:
    """DatasetSchema from the sandbox introspection; a malformed document is a backend failure."""
    try:
        return adapter.schema_from_introspection(rows)
    except datastores.IntrospectionFormatError as exc:
        raise BackendUnavailableError("database introspection returned an unexpected document") from exc


def _datastores() -> Any:
    """``bugclone_datastores`` (host-side only; never part of the in-sandbox runner image)."""
    try:
        import bugclone_datastores
    except ImportError as exc:  # pragma: no cover - the workspace always installs it
        raise UnsupportedError(
            "seed plans need the bugclone-datastores package on the launcher host",
            details={"remediation": "install bugclone-runner[host] (uv sync --all-packages in the workspace)"},
        ) from exc
    return bugclone_datastores


class SandboxRunnerBase(ABC):
    """Shared implementation; see :class:`bugclone_runner.DockerRunner` for the local backend."""

    backend = "base"

    def __init__(
        self,
        *,
        home: Path,
        executor_id: str,
        env_values: EnvValueSource | None,
        actor_credentials: ActorCredentialSource | None,
        receipt_log_bytes: int,
    ) -> None:
        self.home = Path(home)
        self.executor_id = executor_id
        self.env = SyntheticEnv(load_or_create_key(sandboxes_root(self.home) / ".launcher.key"), env_values)
        self.actors = ActorCredentials(actor_credentials)
        self.tokens = TokenVault()
        self.receipt_log_bytes = receipt_log_bytes
        self._locks: dict[str, asyncio.Lock] = {}
        self._timeout_support: dict[tuple[str, str], bool] = {}

    # ------------------------------------------------------------------ primitives (backend specific)
    @abstractmethod
    async def _runner_segment(
        self,
        record: SandboxRecord,
        seg_plan: ExecutablePlan,
        context: SandboxContext,
        remaining_s: float,
        limits: ExecutionLimits,
    ) -> ExecutionReceipt: ...

    @abstractmethod
    async def _ui_segment(
        self, record: SandboxRecord, segment: Segment, remaining_s: float, run_id: str, candidate_hash: str | None
    ) -> ExecutionReceipt: ...

    @abstractmethod
    async def _exec_service(
        self,
        record: SandboxRecord,
        service: str,
        argv: list[str],
        *,
        timeout_s: float,
        input_bytes: bytes | None = None,
        workdir: str | None = None,
        max_output: int = 1024 * 1024,
        env: Mapping[str, str] | None = None,
    ) -> ProcResult:
        """Run ``argv`` inside ``service``; ``env`` adds non-secret literal variables for this exec only."""

    @abstractmethod
    async def _container_workdir(self, record: SandboxRecord, service: str) -> str: ...

    @abstractmethod
    async def _running_services(self, record: SandboxRecord) -> set[str]: ...

    @abstractmethod
    async def collect_logs(self, runtime_id: str, *, max_bytes: int = 65536) -> dict[str, str]: ...

    # ------------------------------------------------------------------ record helpers
    def _record(self, runtime_id: str) -> SandboxRecord:
        return read_record(self.home, runtime_id)

    def _lock(self, runtime_id: str) -> asyncio.Lock:
        return self._locks.setdefault(runtime_id, asyncio.Lock())

    def _forget(self, runtime_id: str) -> None:
        self._locks.pop(runtime_id, None)
        self.tokens.forget(runtime_id)
        self._timeout_support = {k: v for k, v in self._timeout_support.items() if k[0] != runtime_id}

    def _redact(self, record: SandboxRecord, text: str) -> str:
        for value in self.tokens.secret_values(record.runtime_id):
            text = text.replace(value, "[REDACTED]")
        for value in self.env.all_injected_values(record.runtime_id, record.manifest):
            text = text.replace(value, "[REDACTED]")
        return text

    def resolve_actor(self, runtime_id: str, actor: str) -> ActorCredential | None:
        """Credentials for ``actor``: tokens minted in this sandbox first, then the static source."""
        return self.tokens.resolve(runtime_id, actor) or self.actors.resolve(runtime_id, actor)

    def _service(self, record: SandboxRecord, name: str) -> ServiceSpec:
        for svc in record.manifest.services:
            if svc.name == name:
                return svc
        raise ValidationFailedError(f"service {name!r} is not part of the sandbox")

    @staticmethod
    def _require_ready(record: SandboxRecord) -> None:
        if record.status is not SandboxState.READY:
            raise ConflictError("sandbox is not ready", details={"status": record.status.value})

    def _save_exchange(self, record: SandboxRecord, name: str, data: bytes) -> None:
        directory = sandbox_dir(self.home, record.runtime_id) / "exchange" / f"{record.exec_seq:04d}"
        directory.mkdir(parents=True, exist_ok=True)
        (directory / name).write_bytes(data)

    def _next_seq(self, record: SandboxRecord) -> int:
        record.exec_seq += 1
        write_record(self.home, record)
        return record.exec_seq

    @staticmethod
    def http_base_urls(record: SandboxRecord) -> dict[str, str]:
        return {
            svc.name: f"http://{svc.name}:{svc.internal_port}"
            for svc in record.manifest.services
            if svc.internal_port and svc.role is not ServiceRole.TARGET_DATABASE
        }

    # ------------------------------------------------------------------ database
    async def _psql(
        self, record: SandboxRecord, service: str, script: str, *, single_transaction: bool, timeout_s: float
    ) -> ProcResult:
        svc = self._service(record, service)
        if not is_postgres(svc):
            raise UnsupportedError(f"service {service!r} is not a PostgreSQL database")
        ep = self.env.database_endpoint(record.runtime_id, record.manifest, svc)
        argv = psql_argv(user=ep.user, dbname=ep.dbname, single_transaction=single_transaction)
        result = await self._exec_service(
            record, service, argv, timeout_s=timeout_s, input_bytes=script.encode("utf-8"), max_output=64 * 1024 * 1024
        )
        if result.returncode in SHELL_EXIT_CODES and not result.stdout:
            raise BackendUnavailableError("database container is not reachable", details={"service": service})
        return result

    async def reset_database(self, runtime_id: str, *, schema_sql: str, service: str = "db") -> None:
        """Drop all user schemas, recreate ``public`` and apply ``schema_sql`` in one transaction."""
        record = self._record(runtime_id)
        self._require_ready(record)
        try:
            script = reset_script(schema_sql)
        except SqlTextError as exc:
            raise ValidationFailedError(f"schema SQL rejected: {exc}") from exc
        async with self._lock(runtime_id):
            result = await self._psql(record, service, script, single_transaction=True, timeout_s=300)
        if result.timed_out:
            raise BackendUnavailableError("database reset timed out", details={"service": service})
        if not result.ok:
            err = parse_psql_error(result.err_text(4000))
            raise ValidationFailedError(
                "database reset failed",
                details={
                    "service": service,
                    "sqlstate": err.sqlstate,
                    "error_class": err.error_class,
                    "line": err.line,
                },
            )

    async def load_fixture_sql(
        self, runtime_id: str, fixture_sql: str, *, service: str = "db", timeout_s: float = 600.0
    ) -> dict[str, Any]:
        """Load a fixture with ``ON_ERROR_STOP``; constraint failures are a normal result.

        A plain INSERT script runs in one transaction with deferred constraints (psql
        ``--single-transaction``). A script that manages its own transaction - a rendered
        ``bugclone_datastores`` fixture or a reference ``seed.sql`` with ``BEGIN; ... COMMIT;`` and
        ``setval`` - runs as-is, never wrapped a second time.

        Returns ``{"loaded": bool, "row_counts": {...}, "total_rows", "duration_ms", "sqlstate",
        "error_class", "line", "own_transaction"}``; constraint failures are a normal result
        (invalid candidate), not an exception, and never include row values.
        """
        record = self._record(runtime_id)
        self._require_ready(record)
        own_tx = has_transaction_control(fixture_sql)
        try:
            script = own_transaction_script(fixture_sql) if own_tx else load_script(fixture_sql)
        except SqlTextError as exc:
            raise ValidationFailedError(f"fixture SQL rejected: {exc}") from exc
        started = time.monotonic()
        async with self._lock(runtime_id):
            result = await self._psql(record, service, script, single_transaction=not own_tx, timeout_s=timeout_s)
            counts_result = None
            if own_tx and result.ok:
                # Counted by a separate session so that a script leaving a transaction open is
                # never reported with rows that were rolled back.
                counts_result = await self._psql(
                    record, service, row_counts_script(), single_transaction=False, timeout_s=120
                )
        duration_ms = int((time.monotonic() - started) * 1000)
        base: dict[str, Any] = {
            "duration_ms": duration_ms,
            "sqlstate": None,
            "error_class": None,
            "line": None,
            "own_transaction": own_tx,
        }
        if result.timed_out:
            return {**base, "loaded": False, "error_class": "timeout"}
        if not result.ok:
            offset = OWN_TX_PREAMBLE_LINES if own_tx else LOAD_PREAMBLE_LINES
            err = parse_psql_error(result.err_text(4000), line_offset=offset)
            return {**base, "loaded": False, "error_class": err.error_class, "sqlstate": err.sqlstate, "line": err.line}
        counted = counts_result if counts_result is not None else result
        try:
            counts = parse_marker_json(counted.text(), COUNTS_MARKER) if counted.ok else {}
        except ValueError:
            counts = {}
        row_counts = {str(k): int(v) for k, v in (counts or {}).items()}
        return {**base, "loaded": True, "row_counts": row_counts, "total_rows": sum(row_counts.values())}

    async def introspect_postgres(
        self, runtime_id: str, *, service: str = "db", query: str | None = None
    ) -> list[dict[str, Any]]:
        """Catalog rows for ``bugclone_datastores``.

        Without ``query`` the built-in catalog query returns one object per catalog item with a
        ``kind`` of column | constraint | index | enum | sequence | trigger | extension. A datastore
        adapter may pass its own single read-only SELECT; its rows are returned as column dicts.
        """
        record = self._record(runtime_id)
        self._require_ready(record)
        try:
            script = query_script(query or INTROSPECTION_QUERY)
        except SqlTextError as exc:
            raise ValidationFailedError(f"introspection query rejected: {exc}") from exc
        async with self._lock(runtime_id):
            result = await self._psql(record, service, script, single_transaction=False, timeout_s=120)
        if not result.ok:
            err = parse_psql_error(result.err_text(4000))
            details = {"service": service, "sqlstate": err.sqlstate, "error_class": err.error_class}
            if err.sqlstate is not None and not result.timed_out:
                # The database rejected the query (syntax, permissions, read-only violation).
                raise ValidationFailedError("introspection query failed", details=details)
            raise BackendUnavailableError("database introspection failed", details=details)
        rows = parse_marker_json(result.text(), JSON_MARKER)
        if not isinstance(rows, list):
            raise BackendUnavailableError("database introspection returned an unexpected payload")
        if query is None:
            return [row["r"] for row in rows if isinstance(row, dict) and isinstance(row.get("r"), dict)]
        return [row for row in rows if isinstance(row, dict)]

    # ------------------------------------------------------------------ synthetic auth
    async def issue_actor_tokens(self, runtime_id: str, auth: Any = None) -> list[str]:
        """Run the app's trusted token-issue command and keep the tokens in memory for this sandbox.

        ``auth`` is an :class:`~bugclone_runner.auth.AuthDeclaration`, a domain ``AppSpec`` or
        ``AuthSpec``, or an adapter-SDK ``AppManifest`` (legacy ``bugclone.app.yaml`` path). ``None``
        uses the sandbox's ``LaunchManifest.auth``. Call it after every fixture load (a reset drops the
        app's token table). Returns the account ids that received a token - never the tokens; requests
        whose ``actor`` names one of them get ``<header>: Bearer <token>``.
        """
        if auth is None:
            declaration = AuthDeclaration.from_launch_manifest(self._record(runtime_id).manifest)
        else:
            declaration = AuthDeclaration.coerce(auth)
        if not declaration.issues_tokens:
            self.tokens.forget(runtime_id)
            return []
        record = self._record(runtime_id)
        self._require_ready(record)
        assert declaration.service is not None
        self._service(record, declaration.service)
        argv = list(declaration.argv)
        timeout_s = declaration.timeout_s
        async with self._lock(runtime_id):
            wrapped = await self._supports_timeout(record, declaration.service)
            if wrapped:
                argv = ["timeout", "-s", "KILL", str(max(1, int(timeout_s + 0.999))), *argv]
            extra: dict[str, Any] = {"env": dict(declaration.env)} if declaration.env else {}
            result = await self._exec_service(
                record,
                declaration.service,
                argv,
                timeout_s=timeout_s + 15,
                max_output=MAX_TOKEN_OUTPUT + 1,
                **extra,
            )
        killed = wrapped and result.returncode in (124, 137) and result.duration_ms >= timeout_s * 1000 * 0.95
        if result.timed_out or killed:
            raise BackendUnavailableError(
                "token issue command timed out", details={"service": declaration.service, "timeout_s": timeout_s}
            )
        if result.returncode in SHELL_EXIT_CODES and not result.stdout:
            raise BackendUnavailableError(
                "token issue command could not start", details={"service": declaration.service}
            )
        if result.returncode != 0:
            raise ValidationFailedError(
                "token issue command failed", details={"service": declaration.service, "exit_code": result.returncode}
            )
        if result.stdout_truncated:
            raise ValidationFailedError("token issue output is too large")
        tokens = parse_token_map(result.stdout, expected=declaration.accounts)
        return self.tokens.store(runtime_id, declaration, tokens)

    # ------------------------------------------------------------------ seed plans (bugclone_datastores)
    async def load_seed_plan(
        self,
        runtime_id: str,
        plan: SeedPlan,
        *,
        fixture: bytes | str | Mapping[str, Any],
        schema_sql: str | None = None,
        dataset_schema: Any = None,
        database: str | None = None,
        reset: bool | None = None,
        timeout_s: float = 600.0,
    ) -> dict[str, Any]:
        """Load an app adapter's :class:`~bugclone_domain.protocols.SeedPlan` into its store service.

        ``fixture`` is the content of the plan's fixture artifact; ``schema_sql`` the approved schema
        named by a ``schema_sql:<path>`` phase (the database is reset with it first). Formats:

        * ``sql``: run as-is (own ``BEGIN/COMMIT`` respected, see :meth:`load_fixture_sql`);
        * ``fixture_json`` (relational): rendered by ``bugclone_datastores`` - FK-ordered inserts,
          deferred cyclic groups, identity/sequence advancement - against ``dataset_schema`` or,
          without one, the schema introspected from the sandbox with the adapter's own query;
        * ``json_documents`` / ``fixture_json`` (MongoDB): the database is always reset first (no
          transactions), then loaded with ordered ``insertMany``.
        * ``redis_commands`` / ``fixture_json`` (Redis, FP-13): the dedicated sandbox instance is
          flushed first, then the allowlisted commands (strings, hashes, lists, sets, sorted sets,
          TTLs) run through ``redis-cli`` inside the Redis container.

        Returns the :meth:`load_fixture_sql` result plus ``engine``, ``format``, ``store``,
        ``reset``; an invalid fixture is ``loaded: False`` (never row values).
        """
        record = self._record(runtime_id)
        self._require_ready(record)
        svc = self._service(record, plan.store)
        engine = service_engine(svc)
        if engine is None:
            raise UnsupportedError(
                f"the engine of seed store {plan.store!r} is not supported by the runner",
                details={"remediation": "seed PostgreSQL, MySQL 8, MongoDB or Redis services"},
            )
        check_format(engine, plan.format)
        phases = parse_load_order(plan.load_order)
        if engine == ENGINE_REDIS:
            if phases.schema_paths:
                raise ValidationFailedError("a Redis seed plan has no schema phase")
            loaded = await self._load_redis(record, svc, plan.format, fixture, timeout_s)
            return {"engine": engine, "format": plan.format, "store": plan.store, "reset": True, **loaded}
        if phases.schema_paths and schema_sql is None:
            raise ValidationFailedError(
                "the seed plan applies schema SQL first; pass its content as schema_sql",
                details={"schema_sql": phases.schema_paths},
            )
        do_reset = engine == ENGINE_MONGO or (reset if reset is not None else schema_sql is not None)
        if do_reset and engine != ENGINE_MONGO and schema_sql is None:
            raise ValidationFailedError("a relational reset needs the approved schema_sql")
        meta: dict[str, Any] = {"engine": engine, "format": plan.format, "store": plan.store, "reset": do_reset}
        if engine == ENGINE_POSTGRES:
            if do_reset:
                assert schema_sql is not None
                await self.reset_database(runtime_id, schema_sql=schema_sql, service=plan.store)
            if plan.format == FORMAT_SQL:
                sql = as_text(fixture) if not isinstance(fixture, Mapping) else None
                if sql is None:
                    raise ValidationFailedError("a sql seed plan needs SQL text")
            else:
                try:
                    sql = await self._render_relational_fixture(
                        runtime_id, svc, ENGINE_POSTGRES, fixture, dataset_schema
                    )
                except _FixtureRejected as exc:
                    return {**meta, **exc.result}
            return {**meta, **await self.load_fixture_sql(runtime_id, sql, service=plan.store, timeout_s=timeout_s)}
        if engine == ENGINE_MYSQL:
            return {
                **meta,
                **await self._load_mysql(
                    record, svc, plan.format, fixture, schema_sql, dataset_schema, database, do_reset, timeout_s
                ),
            }
        return {
            **meta,
            **await self._load_mongo(record, svc, fixture, schema_sql, dataset_schema, database, timeout_s),
        }

    # ------------------------------------------------------------------ composite stores (FP-06)
    def _composite_service(self, runtime_id: str, service: str) -> tuple[SandboxRecord, ServiceSpec, str]:
        record = self._record(runtime_id)
        self._require_ready(record)
        svc = self._service(record, service)
        engine = service_engine(svc)
        if engine not in (ENGINE_POSTGRES, ENGINE_MONGO, ENGINE_REDIS):
            raise UnsupportedError(
                f"composite datasets do not support the engine of service {service!r}",
                details={"remediation": "use PostgreSQL, MongoDB or Redis store services"},
            )
        return record, svc, engine

    def _mongo_database(self, record: SandboxRecord, svc: ServiceSpec) -> str:
        dbname = self.env.lookup(record.runtime_id, record.manifest, svc, "MONGO_INITDB_DATABASE")
        if not dbname:
            raise ValidationFailedError(
                "the MongoDB database name is unknown", details={"remediation": "set MONGO_INITDB_DATABASE"}
            )
        return dbname

    async def _redis_cli(
        self, record: SandboxRecord, svc: ServiceSpec, extra: list[str], *, script: str | None = None
    ) -> ProcResult:
        argv = [*redis_cli_argv(svc.healthcheck.port or svc.internal_port or 6379), *extra]
        result = await self._exec_service(
            record,
            svc.name,
            argv,
            timeout_s=300,
            input_bytes=script.encode("utf-8") if script is not None else None,
            max_output=16 * 1024 * 1024,
        )
        if not result.ok or result.timed_out:
            raise BackendUnavailableError("redis-cli failed in the Redis service", details={"service": svc.name})
        return result

    async def composite_reset(self, runtime_id: str, service: str, *, schema: str | None = None) -> str:
        """Reset one store service of a composite dataset to its approved empty state; returns the engine.

        PostgreSQL needs its schema DDL; MongoDB is dropped and recreated from an optional schema dump;
        Redis (the dedicated sandbox instance) is flushed."""
        record, svc, engine = self._composite_service(runtime_id, service)
        if engine == ENGINE_POSTGRES:
            if not schema:
                raise ValidationFailedError("a PostgreSQL composite store needs its schema_ref")
            await self.reset_database(runtime_id, schema_sql=schema, service=service)
        elif engine == ENGINE_MONGO:
            from bugclone_datastores.mongodb import MONGO_SCHEMA_DUMP_FORMAT

            dbname = self._mongo_database(record, svc)
            dump: Any = schema if schema else {"format": MONGO_SCHEMA_DUMP_FORMAT, "collections": []}
            adapter = _datastores().get_datastore_adapter(ENGINE_MONGO, database=dbname)
            async with self._lock(runtime_id):
                result = await self._mongo_script(record, svc, dbname, adapter.reset_script(dump), 300)
            if not result.ok:
                raise ValidationFailedError(
                    "database reset failed", details={"service": service, **parse_mongo_error(result.err_text(4000))}
                )
        else:
            async with self._lock(runtime_id):
                result = await self._redis_cli(record, svc, [], script=redis_cli_line(REDIS_RESET_COMMAND) + "\n")
            if parse_redis_replies(result.text(), expected=1).error_class is not None:
                raise ValidationFailedError("redis reset failed", details={"service": service})
        return engine

    async def composite_load(
        self, runtime_id: str, service: str, *, fmt: str, payload: str, schema: str | None = None
    ) -> dict[str, Any]:
        """Load one store's payload of a composite dataset (the seed-plan loaders, without a relational reset).

        Returns the seed-plan result (``loaded``, ``error_class``, row counts; never values)."""
        _record, _svc, engine = self._composite_service(runtime_id, service)
        plan = SeedPlan(store=service, format=fmt, statements_ref="composite:" + service)
        return await self.load_seed_plan(
            runtime_id, plan, fixture=payload, schema_sql=schema if engine == ENGINE_MONGO else None, reset=False
        )

    async def composite_observe(self, runtime_id: str, service: str, *, locator: str, field: str) -> list[str | None]:
        """Values of ``field`` for every record under ``locator`` in one store service (read-only).

        PostgreSQL: a column of a table; MongoDB: a (dotted) field of a collection; Redis: ``$key`` yields
        the ids a key template matches, any other field is a hash field of every matching key."""
        record, svc, engine = self._composite_service(runtime_id, service)
        if engine == ENGINE_POSTGRES:
            script = query_script(pg_observe_query(locator, field))
            async with self._lock(runtime_id):
                result = await self._psql(record, service, script, single_transaction=False, timeout_s=120)
            if not result.ok:
                raise ValidationFailedError(
                    "store observation failed",
                    details={"service": service, "error_class": parse_psql_error(result.err_text(4000)).error_class},
                )
            return pg_observed_values(parse_marker_json(result.text(), JSON_MARKER))
        if engine == ENGINE_MONGO:
            dbname = self._mongo_database(record, svc)
            async with self._lock(runtime_id):
                result = await self._mongo_script(record, svc, dbname, mongo_observe_script(locator, field), 120)
            if not result.ok:
                raise ValidationFailedError(
                    "store observation failed", details={"service": service, **parse_mongo_error(result.err_text(4000))}
                )
            return mongo_observed_values(last_json_line(result.text()))
        try:
            glob = redis_key_glob(locator)
        except ValueError as exc:
            raise ValidationFailedError("a Redis locator is a key template with one '{id}'") from exc
        async with self._lock(runtime_id):
            scanned = await self._redis_cli(record, svc, ["--scan", "--pattern", glob])
            keys = [k for k in redis_scan_keys(scanned.text()) if k != "__bugclone__:sandbox"]
            if is_redis_key_field(field):
                return [redis_key_id(locator, key) for key in keys]
            if not keys:
                return []
            script = "".join(redis_cli_line(["HGET", key, field]) + "\n" for key in keys)
            replies = await self._redis_cli(record, svc, [], script=script)
        return parse_redis_values(replies.text(), expected=len(keys))

    async def _load_redis(
        self, record: SandboxRecord, svc: ServiceSpec, fmt: str, fixture: Any, timeout_s: float
    ) -> dict[str, Any]:
        """FLUSHALL, then the seed commands, in one redis-cli session inside the Redis container.

        Redis has no transactional bulk load that reports per-command errors, so a failed load can
        leave a partial keyspace; every load starts from a flushed instance (the sandbox's own).
        """
        base: dict[str, Any] = {"sqlstate": None, "error_class": None, "line": None, "own_transaction": False}
        started = time.monotonic()
        try:
            commands = (
                parse_redis_commands(as_text(fixture) if not isinstance(fixture, Mapping) else "")
                if fmt == FORMAT_REDIS_COMMANDS
                else redis_fixture_commands(as_json(fixture))
            )
        except PolicyDeniedError as exc:
            return {**base, "loaded": False, "error_class": "fixture_rejected", "detail": {"reason": exc.message}}
        except ValidationFailedError as exc:
            detail = {"reason": exc.message, **(exc.details or {})}
            return {**base, "loaded": False, "error_class": "fixture_invalid", "detail": detail}
        script = "".join(redis_cli_line(argv) + "\n" for argv in [REDIS_RESET_COMMAND, *commands])
        async with self._lock(record.runtime_id):
            result = await self._exec_service(
                record,
                svc.name,
                redis_cli_argv(svc.healthcheck.port or svc.internal_port or 6379),
                timeout_s=timeout_s,
                input_bytes=script.encode("utf-8"),
                max_output=16 * 1024 * 1024,
            )
        base["duration_ms"] = int((time.monotonic() - started) * 1000)
        if result.timed_out:
            return {**base, "loaded": False, "error_class": "timeout"}
        if not result.ok:
            raise BackendUnavailableError(
                "redis-cli failed in the Redis service",
                details={"service": svc.name, "exit_code": result.returncode},
            )
        report = parse_redis_replies(result.text(), expected=len(commands) + 1)
        if report.error_class is not None:
            # Reply 1 answers FLUSHALL; reply n + 1 answers seed command n.
            line = report.first_error_line - 1 if report.first_error_line else None
            return {**base, "loaded": False, "error_class": report.error_class, "line": line}
        types = Counter(argv[0] for argv in commands)
        keys = len({argv[1] for argv in commands})
        return {
            **base,
            "loaded": True,
            "row_counts": {f"redis.{command.lower()}": n for command, n in sorted(types.items())},
            "total_rows": keys,
        }

    async def _render_relational_fixture(
        self, runtime_id: str, svc: ServiceSpec, engine: str, fixture: Any, dataset_schema: Any, database: str = "app"
    ) -> str:
        """Fixture IR -> one transactional SQL script via ``bugclone_datastores``."""
        datastores = _datastores()
        from bugclone_domain.models.dataset import DatasetSchema, Fixture

        try:
            fx = Fixture.model_validate(as_json(fixture))
        except PydanticValidationError as exc:
            raise _FixtureRejected("fixture_invalid", kind="fixture_model") from exc
        adapter = (
            datastores.get_datastore_adapter(engine)
            if engine == ENGINE_POSTGRES
            else datastores.get_datastore_adapter(engine, database=database)
        )
        try:
            if dataset_schema is not None:
                schema = (
                    dataset_schema
                    if isinstance(dataset_schema, DatasetSchema)
                    else DatasetSchema.model_validate(as_json(dataset_schema))
                )
            elif engine == ENGINE_POSTGRES:
                rows = await self.introspect_postgres(runtime_id, service=svc.name, query=adapter.introspection_query())
                schema = _schema_from_rows(datastores, adapter, rows)
            else:
                document = await self._mysql_introspection(runtime_id, svc, database)
                schema = _schema_from_rows(datastores, adapter, [{"bugclone_introspection": document}])
            load_order = datastores.dependency_groups(schema, list(fx.tables))
            return str(adapter.render_fixture(schema, fx, load_order))
        except PydanticValidationError as exc:
            raise _FixtureRejected("fixture_invalid", kind="dataset_schema") from exc
        except (datastores.FixtureValueError, ValidationFailedError) as exc:
            details = getattr(exc, "details", None) or {}
            raise _FixtureRejected(
                "fixture_rejected",
                kind=str(details.get("kind") or "invalid"),
                table=details.get("table"),
                column=details.get("column"),
            ) from exc

    # ---- MySQL
    def _mysql_endpoint(self, record: SandboxRecord, svc: ServiceSpec, database: str | None) -> tuple[str, str]:
        m = record.manifest
        user = self.env.lookup(record.runtime_id, m, svc, "MYSQL_USER") or "root"
        dbname = database or self.env.lookup(record.runtime_id, m, svc, "MYSQL_DATABASE")
        if not dbname:
            raise ValidationFailedError(
                "the MySQL database name is unknown", details={"remediation": "set MYSQL_DATABASE or pass database="}
            )
        return user, dbname

    async def _mysql_exec(
        self, record: SandboxRecord, svc: ServiceSpec, database: str, user: str, script: str, timeout_s: float
    ) -> ProcResult:
        from bugclone_datastores import mysql_argv

        argv = mysql_client_argv(mysql_argv(database=database, user=user), user)
        result = await self._exec_service(
            record, svc.name, argv, timeout_s=timeout_s, input_bytes=script.encode("utf-8"), max_output=64 * 1024 * 1024
        )
        if result.returncode in SHELL_EXIT_CODES and not result.stdout:
            raise BackendUnavailableError("database container is not reachable", details={"service": svc.name})
        return result

    async def _mysql_introspection(self, runtime_id: str, svc: ServiceSpec, database: str | None) -> str:
        record = self._record(runtime_id)
        user, dbname = self._mysql_endpoint(record, svc, database)
        query = _datastores().get_datastore_adapter(ENGINE_MYSQL, database=dbname).introspection_query()
        result = await self._mysql_exec(record, svc, dbname, user, query.rstrip().rstrip(";") + ";\n", 120)
        if not result.ok:
            details = parse_mysql_error(result.err_text(4000))
            raise BackendUnavailableError("MySQL introspection failed", details=details)
        return result.text().strip()

    async def _load_mysql(
        self,
        record: SandboxRecord,
        svc: ServiceSpec,
        fmt: str,
        fixture: Any,
        schema_sql: str | None,
        dataset_schema: Any,
        database: str | None,
        do_reset: bool,
        timeout_s: float,
    ) -> dict[str, Any]:
        user, dbname = self._mysql_endpoint(record, svc, database)
        adapter = _datastores().get_datastore_adapter(ENGINE_MYSQL, database=dbname)
        started = time.monotonic()
        base: dict[str, Any] = {"sqlstate": None, "error_class": None, "line": None, "own_transaction": True}
        async with self._lock(record.runtime_id):
            if do_reset:
                assert schema_sql is not None
                res = await self._mysql_exec(record, svc, dbname, user, adapter.reset_sql(schema_sql), 300)
                if not res.ok:
                    raise ValidationFailedError(
                        "database reset failed", details={"service": svc.name, **parse_mysql_error(res.err_text(4000))}
                    )
        if fmt == FORMAT_SQL:
            script = as_text(fixture) if not isinstance(fixture, Mapping) else ""
            tables: list[str] = []
        else:
            try:
                script = await self._render_relational_fixture(
                    record.runtime_id, svc, ENGINE_MYSQL, fixture, dataset_schema, dbname
                )
            except _FixtureRejected as exc:
                return {**base, **exc.result}
            from bugclone_domain.models.dataset import Fixture

            tables = sorted(Fixture.model_validate(as_json(fixture)).tables)
        async with self._lock(record.runtime_id):
            res = await self._mysql_exec(record, svc, dbname, user, script, timeout_s)
            counts: dict[str, int] = {}
            if res.ok and tables:
                # Only adapter-quoted identifiers and literals of the fixture's own table names.
                pairs = ", ".join(
                    f"{adapter.string(t)}, (SELECT COUNT(*) FROM {adapter.table_ref(t)})"  # noqa: S608
                    for t in tables
                )
                counted = await self._mysql_exec(record, svc, dbname, user, f"SELECT JSON_OBJECT({pairs});\n", 120)
                try:
                    raw = last_json_line(counted.text()) if counted.ok else {}
                    counts = {str(k): int(v) for k, v in dict(raw).items()}
                except (ValueError, TypeError):
                    counts = {}
        duration_ms = int((time.monotonic() - started) * 1000)
        if res.timed_out:
            return {**base, "loaded": False, "error_class": "timeout", "duration_ms": duration_ms}
        if not res.ok:
            err = parse_mysql_error(res.err_text(4000))
            return {**base, **err, "loaded": False, "duration_ms": duration_ms}
        return {
            **base,
            "loaded": True,
            "row_counts": counts,
            "total_rows": sum(counts.values()),
            "duration_ms": duration_ms,
        }

    # ---- MongoDB
    async def _mongo_script(
        self, record: SandboxRecord, svc: ServiceSpec, database: str, script: str, timeout_s: float
    ) -> ProcResult:
        """Write ``script`` to a private file in the db container and run it with mongosh."""
        path = f"/tmp/bugclone-{secrets.token_hex(8)}.js"  # noqa: S108 - path inside the db container
        wrote = await self._exec_service(
            record, svc.name, write_file_argv(path), timeout_s=120, input_bytes=script.encode("utf-8")
        )
        if not wrote.ok:
            raise BackendUnavailableError("could not stage the mongosh script", details={"service": svc.name})
        names = {*svc.env, *svc.env_keys}
        argv = mongo_client_argv(
            database,
            path,
            authenticated="MONGO_INITDB_ROOT_USERNAME" in names,
            port=svc.internal_port or 27017,
        )
        try:
            result = await self._exec_service(record, svc.name, argv, timeout_s=timeout_s, max_output=16 * 1024 * 1024)
        finally:
            await self._exec_service(record, svc.name, ["rm", "-f", path], timeout_s=60)
        if result.returncode in SHELL_EXIT_CODES and not result.stdout:
            raise BackendUnavailableError("database container is not reachable", details={"service": svc.name})
        return result

    async def _load_mongo(
        self,
        record: SandboxRecord,
        svc: ServiceSpec,
        fixture: Any,
        schema_dump: str | None,
        dataset_schema: Any,
        database: str | None,
        timeout_s: float,
    ) -> dict[str, Any]:
        datastores = _datastores()
        from bugclone_datastores.mongodb import MONGO_SCHEMA_DUMP_FORMAT
        from bugclone_domain.models.dataset import DatasetSchema, Fixture

        base: dict[str, Any] = {"sqlstate": None, "error_class": None, "line": None, "own_transaction": False}
        started = time.monotonic()
        try:
            fx = Fixture.model_validate(as_json(fixture))
        except PydanticValidationError:
            return {**base, "loaded": False, "error_class": "fixture_invalid", "detail": {"kind": "fixture_model"}}
        namespaces = {name.split(".", 1)[0] for name in fx.tables if "." in name}
        dbname = database or self.env.lookup(record.runtime_id, record.manifest, svc, "MONGO_INITDB_DATABASE")
        if not dbname and len(namespaces) == 1:
            dbname = next(iter(namespaces))
        if not dbname:
            raise ValidationFailedError(
                "the MongoDB database name is unknown",
                details={"remediation": "set MONGO_INITDB_DATABASE or pass database="},
            )
        adapter = datastores.get_datastore_adapter(ENGINE_MONGO, database=dbname)
        dump: Any = schema_dump if schema_dump is not None else {"format": MONGO_SCHEMA_DUMP_FORMAT, "collections": []}
        async with self._lock(record.runtime_id):
            # A standalone server has no transactions: always start from a clean database.
            reset = await self._mongo_script(record, svc, dbname, adapter.reset_script(dump), 300)
            if not reset.ok:
                raise ValidationFailedError(
                    "database reset failed", details={"service": svc.name, **parse_mongo_error(reset.err_text(4000))}
                )
            try:
                if dataset_schema is not None:
                    schema = (
                        dataset_schema
                        if isinstance(dataset_schema, DatasetSchema)
                        else DatasetSchema.model_validate(as_json(dataset_schema))
                    )
                else:
                    intro = await self._mongo_script(record, svc, dbname, adapter.introspection_query(), 120)
                    if not intro.ok:
                        raise BackendUnavailableError(
                            "MongoDB introspection failed", details=parse_mongo_error(intro.err_text(4000))
                        )
                    schema = _schema_from_rows(datastores, adapter, [{"bugclone_introspection": intro.text().strip()}])
                script = adapter.render_fixture(schema, fx, datastores.dependency_groups(schema, list(fx.tables)))
            except PydanticValidationError:
                return {**base, "loaded": False, "error_class": "fixture_invalid", "detail": {"kind": "dataset_schema"}}
            except (datastores.FixtureValueError, ValidationFailedError) as exc:
                details = getattr(exc, "details", None) or {}
                return {
                    **base,
                    "loaded": False,
                    "error_class": "fixture_rejected",
                    "detail": {k: details.get(k) for k in ("kind", "table", "column") if details.get(k) is not None},
                }
            res = await self._mongo_script(record, svc, dbname, script, timeout_s)
            counts: dict[str, int] = {}
            if res.ok:
                counted = await self._mongo_script(record, svc, dbname, _MONGO_COUNTS_SCRIPT, 120)
                try:
                    raw = last_json_line(counted.text()) if counted.ok else {}
                    counts = {f"{dbname}.{k}": int(v) for k, v in dict(raw).items()}
                except (ValueError, TypeError):
                    counts = {}
        duration_ms = int((time.monotonic() - started) * 1000)
        if res.timed_out:
            return {**base, "loaded": False, "error_class": "timeout", "duration_ms": duration_ms}
        if not res.ok:
            return {**base, **parse_mongo_error(res.err_text(4000)), "loaded": False, "duration_ms": duration_ms}
        return {
            **base,
            "loaded": True,
            "row_counts": counts,
            "total_rows": sum(counts.values()),
            "duration_ms": duration_ms,
        }

    # ------------------------------------------------------------------ execution
    async def execute(self, runtime_id: str, plan: ApprovedTestPlan, limits: ExecutionLimits) -> ExecutionReceipt:
        """Compile the approved plan's oracle and execute it (plan must match the running AppSpec)."""
        record = self._record(runtime_id)
        expected = plan.plan.app_spec_hash
        if expected is not None and expected != record.manifest.app_spec_hash:
            raise PolicyDeniedError(
                "test plan was approved for a different AppSpec than the one running in this sandbox",
                details={"runtime_id": runtime_id},
            )
        _, executable = compile_executable_plan(plan.plan.oracle)
        return await self.execute_plan(runtime_id, executable, run_id=record.run_id, candidate_hash=None, limits=limits)

    def _context(
        self,
        record: SandboxRecord,
        plan: ExecutablePlan,
        *,
        run_id: str,
        candidate_hash: str | None,
        variables: Mapping[str, Any],
        timeout_ms: int,
        limits: ExecutionLimits,
        bodies: Mapping[str, Any] | None,
        event_plans: Mapping[str, EventPlanBinding] | None,
    ) -> SandboxContext:
        m = record.manifest
        databases = {
            svc.name: self.env.database_endpoint(record.runtime_id, m, svc) for svc in m.services if is_postgres(svc)
        }
        actors = {}
        for actor in sorted({spec.actor for spec in plan.requests.values() if spec.actor}):
            cred = self.resolve_actor(record.runtime_id, actor)
            if cred is not None:
                actors[actor] = cred
        return SandboxContext(
            run_id=run_id,
            runtime_id=record.runtime_id,
            candidate_hash=candidate_hash,
            base_urls=self.http_base_urls(record),
            databases=databases,
            actors=actors,
            bodies=dict(bodies or {}),
            event_plans=dict(event_plans or {}),
            variables=dict(variables),
            timeout_ms=max(1000, timeout_ms),
            max_output_bytes=limits.max_output_bytes,
        )

    async def execute_plan(
        self,
        runtime_id: str,
        plan: ExecutablePlan,
        *,
        run_id: str,
        candidate_hash: str | None,
        limits: ExecutionLimits,
        bodies: Mapping[str, Any] | None = None,
        event_plans: Mapping[str, EventPlanBinding] | None = None,
    ) -> ExecutionReceipt:
        """Execute ``plan`` segment by segment and merge everything into one ExecutionReceipt.

        Never raises for sandbox-side problems: an unknown, unhealthy or expired sandbox yields an
        infrastructure-error receipt (FR-14: infra failures are never a reproduction).
        """
        started = utcnow()
        total = total_actions(plan)
        try:
            record = self._record(runtime_id)
        except Exception:
            return infra_error_receipt(
                run_id=run_id,
                runtime_id=runtime_id,
                candidate_hash=candidate_hash,
                errors=["sandbox_not_found"],
                started_at=started,
                target_healthy=False,
                total_actions=total,
            )
        if record.status is not SandboxState.READY:
            return infra_error_receipt(
                run_id=run_id,
                runtime_id=runtime_id,
                candidate_hash=candidate_hash,
                errors=[f"sandbox_not_ready:{record.status.value}"],
                started_at=started,
                target_healthy=False,
                total_actions=total,
            )
        if record.expires_at <= started:
            return infra_error_receipt(
                run_id=run_id,
                runtime_id=runtime_id,
                candidate_hash=candidate_hash,
                errors=["sandbox_expired"],
                started_at=started,
                total_actions=total,
            )
        deadline = time.monotonic() + limits.timeout_ms / 1000
        parts: list[ExecutionReceipt] = []
        extra: list[InfraStatus] = []
        variables: dict[str, Any] = {}
        async with self._lock(runtime_id):
            for segment in plan_segments(plan):
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    extra.append(InfraStatus(timed_out=True, errors=["execution_timeout"]))
                    break
                if segment.kind == "runner":
                    seg_plan = sub_plan(plan, segment, variables)
                    context = self._context(
                        record,
                        seg_plan,
                        run_id=run_id,
                        candidate_hash=candidate_hash,
                        variables=variables,
                        timeout_ms=int(remaining * 1000),
                        limits=limits,
                        bodies=bodies,
                        event_plans=event_plans,
                    )
                    part = await self._runner_segment(record, seg_plan, context, remaining, limits)
                elif segment.kind == "command":
                    part = await self._command_segment(record, plan, segment, deadline, run_id, candidate_hash)
                else:
                    part = await self._ui_segment(record, segment, remaining, run_id, candidate_hash)
                parts.append(part)
                variables.update(part.variables)
                if part.infra.timed_out or part.infra.cancelled:
                    break
            running = await self._running_services(record)
            dead = [svc.name for svc in record.manifest.services if svc.name not in running]
            if dead:
                extra.append(InfraStatus(target_healthy=False, errors=[f"service_not_running:{n}" for n in dead]))
        logs = await self.collect_logs(runtime_id, max_bytes=self.receipt_log_bytes)
        receipt = merge_receipts(
            parts,
            run_id=run_id,
            runtime_id=runtime_id,
            candidate_hash=candidate_hash,
            started_at=started,
            finished_at=utcnow(),
            total_actions=total,
            extra_infra=extra,
            logs_excerpt=logs,
        )
        receipt.variables = {**plan.variables, **receipt.variables}
        receipt = bound_receipt(receipt, limits.max_output_bytes)
        self._save_exchange(record, "receipt.json", receipt.model_dump_json(indent=2).encode("utf-8"))
        return receipt

    async def _supports_timeout(self, record: SandboxRecord, service: str) -> bool:
        key = (record.runtime_id, service)
        if key not in self._timeout_support:
            res = await self._exec_service(record, service, ["timeout", "5", "true"], timeout_s=30)
            self._timeout_support[key] = res.ok
        return self._timeout_support[key]

    async def _command_segment(
        self,
        record: SandboxRecord,
        plan: ExecutablePlan,
        segment: Segment,
        deadline: float,
        run_id: str,
        candidate_hash: str | None,
    ) -> ExecutionReceipt:
        """Approved commands run inside their named service with a hard timeout (``timeout -s KILL``
        when the image provides it; otherwise the client is killed and the receipt says so)."""
        started = utcnow()
        infra = InfraStatus()
        observations: list[CommandObservation] = []
        reached = 0
        service_names = {s.name for s in record.manifest.services}
        for item in segment.items:
            action = item.action
            assert isinstance(action, CommandAction)
            cmd = plan.commands.get(action.command)
            if cmd is None or cmd.service not in service_names:
                infra.errors.append(f"unknown_command_or_service:{action.command}")
                observations.append(CommandObservation(phase=item.phase, command=action.command))
                reached += 1
                continue
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                infra.timed_out = True
                infra.errors.append("execution_timeout")
                break
            timeout_s = min(cmd.timeout_ms / 1000, remaining)
            workdir = None
            if cmd.cwd_relative not in ("", "."):
                base = await self._container_workdir(record, cmd.service)
                workdir = base.rstrip("/") + "/" + cmd.cwd_relative.replace("\\", "/")
            argv = list(cmd.argv)
            wrapped = await self._supports_timeout(record, cmd.service)
            if wrapped:
                argv = ["timeout", "-s", "KILL", str(max(1, int(timeout_s + 0.999))), *argv]
            res = await self._exec_service(record, cmd.service, argv, timeout_s=timeout_s + 15, workdir=workdir)
            timed_out = res.timed_out or (
                wrapped and res.returncode in (124, 137) and res.duration_ms >= timeout_s * 1000 * 0.95
            )
            if res.timed_out and not wrapped:
                infra.errors.append(f"command_may_still_run:{action.command}")
            stdout_text = res.stdout.decode("utf-8", errors="replace")
            json_body: Any = None
            if cmd.expects_json and not timed_out and not res.stdout_truncated:
                try:
                    json_body = json.loads(stdout_text)
                except ValueError:
                    json_body = None
            out_excerpt, _ = excerpt(self._redact(record, stdout_text), 4096)
            err_excerpt, _ = excerpt(self._redact(record, res.stderr.decode("utf-8", errors="replace")), 4096)
            observations.append(
                CommandObservation(
                    phase=item.phase,
                    command=action.command,
                    exit_code=None if timed_out else res.returncode,
                    stdout_excerpt=out_excerpt,
                    stderr_excerpt=err_excerpt,
                    json_body=json_body,
                    timed_out=timed_out,
                )
            )
            reached += 1
        return ExecutionReceipt(
            receipt_id=new_id(),
            run_id=run_id,
            runtime_id=record.runtime_id,
            candidate_hash=candidate_hash,
            started_at=started,
            finished_at=utcnow(),
            infra=infra,
            commands=observations,
            reached_actions=reached,
            total_actions=len(segment.items),
        )

    @staticmethod
    def ui_unavailable(
        record: SandboxRecord,
        segment: Segment,
        error: str,
        *,
        run_id: str,
        candidate_hash: str | None,
        started: Any,
        timed_out: bool = False,
    ) -> ExecutionReceipt:
        """Honest receipt for UI items that could not run (browser image or backend unavailable)."""
        obs = []
        for item in segment.items:
            assert isinstance(item.action, UiAction)
            obs.append(
                UiObservation(
                    phase=item.phase,
                    action_index=item.index,
                    step_index=0,
                    action=item.action.steps[0].action,
                    ok=False,
                    error=error,
                    browser=item.action.browser,
                )
            )
        return ExecutionReceipt(
            receipt_id=new_id(),
            run_id=run_id,
            runtime_id=record.runtime_id,
            candidate_hash=candidate_hash,
            started_at=started,
            finished_at=utcnow(),
            infra=InfraStatus(runner_ok=False, browser_available=False, errors=[error], timed_out=timed_out),
            ui=obs,
            reached_actions=0,
            total_actions=len(segment.items),
        )

    # ------------------------------------------------------------------ leases
    async def renew_lease(self, runtime_id: str, lease: LeaseToken) -> RuntimeRef:
        """Renew the holder's lease (same lease id) and extend the sandbox expiry with it.

        The new expiry is ``lease.expires_at`` capped at ``now + runtime.ttl_seconds`` and at
        ``created_at + MAX_SANDBOX_LIFETIME_SECONDS``; it never moves backwards. The backend first
        re-labels the sandbox with the new expiry (Docker: a labelled lease marker volume, because
        container labels are immutable; Kubernetes: the namespace label and annotation), then the state
        record is updated, so the reaper and the record never disagree in the reaper's favour."""
        record = self._record(runtime_id)
        if record.lease is not None and record.lease.lease_id != lease.lease_id:
            raise ConflictError("sandbox is leased by another holder", details={"runtime_id": runtime_id})
        if record.status in (SandboxState.CLEANING, SandboxState.CLEANED, SandboxState.CLEANUP_FAILED):
            raise ConflictError("sandbox is being or has been cleaned up", details={"status": record.status.value})
        now = utcnow()
        if record.expires_at <= now:
            raise ConflictError("sandbox lease has expired", details={"runtime_id": runtime_id})
        target = renewed_expiry(record, lease.expires_at, now=now)
        if target > record.expires_at:
            await self._extend_expiry(record, target)
            record.expires_at = target
        record.lease = lease
        write_record(self.home, record)
        return self.runtime_ref(runtime_id)

    @abstractmethod
    async def _extend_expiry(self, record: SandboxRecord, expires_at: datetime) -> None:
        """Make the backend's ownership labels carry ``expires_at`` (raise when that fails)."""

    def runtime_ref(self, runtime_id: str) -> RuntimeRef:
        record = self._record(runtime_id)
        return RuntimeRef(
            runtime_id=record.runtime_id,
            run_id=record.run_id,
            status=record.status,
            network_name=record.network_name,
            endpoints=record.endpoints,
            expires_at=record.expires_at,
            resource_usage={"health": record.health},
            executor_id=self.executor_id,
        )


def renewed_expiry(record: SandboxRecord, requested: datetime, *, now: datetime) -> datetime:
    """Expiry after a renewal: the requested time, bounded by one TTL from now and by the maximum
    sandbox lifetime, never earlier than the current expiry."""
    ttl_cap = now + timedelta(seconds=record.manifest.runtime.ttl_seconds)
    lifetime_cap = record.created_at + timedelta(seconds=MAX_SANDBOX_LIFETIME_SECONDS)
    return max(record.expires_at, min(requested, ttl_cap, lifetime_cap))
