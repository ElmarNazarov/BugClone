# SPDX-License-Identifier: Apache-2.0
"""In-process sandbox for tests, previews and the offline benchmark harness.

``InProcessSandbox`` executes the same ``ExecutablePlan`` objects the Docker runner executes, against
an application object living in this process, and returns a real ``ExecutionReceipt``; the oracle
evaluator and the engine cannot tell the difference. ``SqliteStore`` gives such applications a
synthetic relational store with schema-qualified tables (``public.orders``), so compiled read-only
store probes run unchanged. Nothing here talks to the network or to a production system.
"""

from __future__ import annotations

import inspect
import re
import sqlite3
from collections.abc import Awaitable, Callable, Iterable, Mapping
from dataclasses import dataclass, field
from datetime import UTC, datetime
from typing import Any, Protocol

from bugclone_domain.compile import ExecutablePlan
from bugclone_domain.errors import BackendUnavailableError, PolicyDeniedError, ValidationFailedError
from bugclone_domain.models.dataset import DatasetSchema, Fixture
from bugclone_domain.models.oracle import (
    CommandAction,
    CommandObservation,
    EventAction,
    ExecutionReceipt,
    HttpAction,
    HttpObservation,
    HttpRequestSpec,
    InfraStatus,
    SqlObservationResult,
    SqlObserveAction,
    UiAction,
    UiObservation,
    WaitAction,
)
from bugclone_oracle import validate_select

_PLACEHOLDER = re.compile(r"\{([A-Za-z_][A-Za-z0-9_]*)\}")
_INTEGER_KINDS = {"integer", "smallint", "bigint", "serial", "bigserial"}


class ApiError(Exception):
    """Raised by in-process handlers to answer with a typed error response."""

    def __init__(self, status: int, code: str, message: str) -> None:
        super().__init__(message)
        self.status = status
        self.code = code
        self.message = message

    def body(self) -> dict[str, Any]:
        return {"error": {"code": self.code, "message": self.message}}


def _split(name: str) -> tuple[str, str]:
    schema, _, table = name.rpartition(".")
    return schema or "main", table


def _q(name: str) -> str:
    return '"' + name.replace('"', '""') + '"'


class SqliteStore:
    """A synthetic store built from a ``DatasetSchema`` and loaded with a ``Fixture`` on every reset."""

    def __init__(self, schema: DatasetSchema, fixture: Fixture | None = None) -> None:
        self.schema = schema
        self.fixture = fixture
        self.conn: sqlite3.Connection | None = None
        self.reset()

    def reset(self) -> None:
        if self.conn is not None:
            self.conn.close()
        conn = sqlite3.connect(":memory:", isolation_level=None, check_same_thread=False)
        conn.row_factory = sqlite3.Row
        schemas = sorted({_split(t.name)[0] for t in self.schema.tables} - {"main"})
        for name in schemas:
            conn.execute(f"ATTACH DATABASE ':memory:' AS {_q(name)}")
        for table in self.schema.tables:
            schema_name, table_name = _split(table.name)
            cols = []
            single_int_pk = (
                len(table.primary_key) == 1
                and next(c for c in table.columns if c.name == table.primary_key[0]).type.kind in _INTEGER_KINDS
            )
            for column in table.columns:
                kind = column.type.kind
                affinity = (
                    "INTEGER"
                    if kind in _INTEGER_KINDS or kind == "boolean"
                    else "NUMERIC"
                    if kind
                    in (
                        "numeric",
                        "real",
                        "double",
                    )
                    else "TEXT"
                )
                definition = f"{_q(column.name)} {affinity}"
                if single_int_pk and column.name == table.primary_key[0]:
                    definition += " PRIMARY KEY"
                elif not column.nullable:
                    definition += " NOT NULL"
                if column.default == "literal" and column.default_literal is not None:
                    literal = column.default_literal
                    if kind == "boolean":
                        literal = 1 if str(literal).lower() in ("true", "1", "t") else 0
                    definition += " DEFAULT " + (
                        str(int(literal)) if affinity == "INTEGER" else "'" + str(literal).replace("'", "''") + "'"
                    )
                cols.append(definition)
            if table.primary_key and not single_int_pk:
                cols.append("PRIMARY KEY (" + ", ".join(_q(c) for c in table.primary_key) + ")")
            conn.execute(f"CREATE TABLE {_q(schema_name)}.{_q(table_name)} ({', '.join(cols)})")
        for table_name, rows in (self.fixture.tables if self.fixture else {}).items():
            schema_name, short = _split(table_name)
            for row in rows:
                names = list(row)
                values = [(1 if v else 0) if isinstance(v, bool) else v for v in row.values()]
                conn.execute(
                    f"INSERT INTO {_q(schema_name)}.{_q(short)} ({', '.join(_q(n) for n in names)}) "  # noqa: S608
                    f"VALUES ({', '.join('?' for _ in names)})",
                    values,
                )
        self.conn = conn

    def _connection(self) -> sqlite3.Connection:
        if self.conn is None:
            raise BackendUnavailableError("the in-process store is closed")
        return self.conn

    def execute(self, sql: str, params: Iterable[Any] = ()) -> sqlite3.Cursor:
        """Application write/read path (parameterized)."""
        return self._connection().execute(sql, tuple(params))

    def one(self, sql: str, params: Iterable[Any] = ()) -> dict[str, Any] | None:
        row = self.execute(sql, params).fetchone()
        return dict(row) if row is not None else None

    def all(self, sql: str, params: Iterable[Any] = ()) -> list[dict[str, Any]]:
        return [dict(r) for r in self.execute(sql, params).fetchall()]

    def observe(self, sql: str, *, max_rows: int = 200) -> tuple[list[dict[str, Any]], bool]:
        """Read-only observation path: the same SELECT-only gate as the sandbox runner."""
        checked = validate_select(sql)
        conn = self._connection()
        conn.execute("PRAGMA query_only = ON")
        try:
            cursor = conn.execute(checked)
            rows = cursor.fetchmany(max_rows + 1)
        finally:
            conn.execute("PRAGMA query_only = OFF")
        return [dict(r) for r in rows[:max_rows]], len(rows) > max_rows

    def close(self) -> None:
        if self.conn is not None:
            self.conn.close()
            self.conn = None


class InProcessApp(Protocol):
    """An application under test living in this process (fake apps in tests)."""

    store: SqliteStore

    def reset(self) -> None: ...

    def handle(self, request: HttpRequestSpec) -> tuple[int, Any]: ...


@dataclass
class InProcessSandbox:
    """Executes executable plans against an ``InProcessApp``. ``fail_runs`` simulates infra failures."""

    app: InProcessApp
    runtime_id: str | None = None
    fail_runs: set[int] = field(default_factory=set)
    plans: list[ExecutablePlan] = field(default_factory=list)
    labels: list[str] = field(default_factory=list)
    resets: int = 0
    closed_reason: str | None = None
    on_run: Callable[[ExecutablePlan], Awaitable[None] | None] | None = None

    async def start(self) -> None:
        self.runtime_id = "inproc-runtime"

    async def reset(self) -> None:
        self.resets += 1
        self.app.reset()

    async def close(self, reason: str) -> None:
        self.closed_reason = reason

    async def run(self, plan: ExecutablePlan, *, label: str) -> ExecutionReceipt:
        if self.runtime_id is None:
            raise BackendUnavailableError("the in-process sandbox was not started")
        index = len(self.plans)
        self.plans.append(plan)
        self.labels.append(label)
        if self.on_run is not None:
            hook = self.on_run(plan)
            if inspect.isawaitable(hook):
                await hook
        started = datetime.now(UTC)
        if index in self.fail_runs:
            return ExecutionReceipt(
                receipt_id=f"inproc-{index}",
                run_id=label,
                runtime_id=self.runtime_id,
                started_at=started,
                finished_at=datetime.now(UTC),
                infra=InfraStatus(target_healthy=False, errors=["target_unhealthy"]),
            )
        http: list[HttpObservation] = []
        sql: list[SqlObservationResult] = []
        commands: list[CommandObservation] = []
        ui: list[UiObservation] = []
        variables: dict[str, Any] = dict(plan.variables)
        reached = 0
        total = sum(len(actions) for _, actions in plan.phases())
        for phase, actions in plan.phases():
            for position, action in enumerate(actions):
                reached += 1
                if isinstance(action, HttpAction):
                    spec = plan.requests[action.request]
                    obs = self._http(phase, action.request, spec, variables)
                    http.append(obs)
                    if action.save_as is not None and obs.json_body is not None:
                        variables[action.save_as] = obs.json_body
                elif isinstance(action, SqlObserveAction):
                    observation = plan.sql_observations[action.observation]
                    try:
                        rows, truncated = self.app.store.observe(observation.sql, max_rows=observation.max_rows)
                        sql.append(
                            SqlObservationResult(phase=phase, name=action.observation, rows=rows, truncated=truncated)
                        )
                    except (PolicyDeniedError, ValidationFailedError, sqlite3.Error) as exc:
                        sql.append(
                            SqlObservationResult(
                                phase=phase, name=action.observation, error=type(exc).__name__ + ": rejected or failed"
                            )
                        )
                elif isinstance(action, CommandAction):
                    commands.append(
                        CommandObservation(
                            phase=phase, command=action.command, exit_code=None, stderr_excerpt="unsupported in-process"
                        )
                    )
                elif isinstance(action, UiAction):
                    ui.append(
                        UiObservation(
                            phase=phase,
                            action_index=position,
                            step_index=0,
                            action="ui",
                            ok=False,
                            error="browser_unavailable",
                            browser=None,
                        )
                    )
                elif isinstance(action, WaitAction | EventAction):
                    continue
        return ExecutionReceipt(
            receipt_id=f"inproc-{index}",
            run_id=label,
            runtime_id=self.runtime_id,
            started_at=started,
            finished_at=datetime.now(UTC),
            infra=InfraStatus(browser_available=False if ui else None),
            http=http,
            sql=sql,
            commands=commands,
            ui=ui,
            variables={k: v for k, v in variables.items() if k not in plan.variables},
            reached_actions=reached,
            total_actions=total,
        )

    def _http(self, phase: Any, name: str, spec: HttpRequestSpec, variables: Mapping[str, Any]) -> HttpObservation:
        def substitute(match: re.Match[str]) -> str:
            value = variables.get(match.group(1))
            return str(value) if value is not None else match.group(0)

        request = spec.model_copy(update={"path": _PLACEHOLDER.sub(substitute, spec.path)})
        try:
            status, body = self.app.handle(request)
        except ApiError as exc:
            status, body = exc.status, exc.body()
        except Exception:  # an unhandled application error is a 500, exactly like a real server
            status, body = 500, {"error": {"code": "INTERNAL", "message": "internal server error"}}
        return HttpObservation(
            phase=phase,
            request=name,
            method=request.method,
            path=request.path,
            operation_id=request.operation_id,
            status=status,
            json_body=body,
        )
