# SPDX-License-Identifier: Apache-2.0
"""Common fixture-script renderer for the relational adapters (PostgreSQL, MySQL, SQLite).

The rendered script is self-contained: it opens and commits its own transaction, so runners must
execute it as-is (``psql -v ON_ERROR_STOP=1 -f -``, ``mysql``, ``sqlite3``) and must NOT wrap it in
another transaction (for example ``psql --single-transaction``). Every value goes through a
type-aware literal renderer; nothing is concatenated unescaped.

:meth:`SqlDatastoreAdapter.render_fixture_statements` is the runner-safe alternative for executors
that own the transaction and refuse transaction control or session settings in fixture text (the
BugClone runner): data statements only, no ``BEGIN``/``COMMIT``, no ``SET``/``PRAGMA``.
"""

from __future__ import annotations

from abc import ABC, abstractmethod
from collections.abc import Sequence
from typing import Any, ClassVar

from bugclone_datastores.errors import UnsupportedConstraintError
from bugclone_datastores.literals import ValueContext
from bugclone_datastores.loadplan import (
    DeferredUpdate,
    GroupPlan,
    LoadPlan,
    PlannedRow,
    PlannerCapabilities,
    plan_load,
)
from bugclone_datastores.naming import quote_ident
from bugclone_datastores.sqlexpr import Dialect
from bugclone_domain.errors import UnsupportedError, ValidationFailedError
from bugclone_domain.models.dataset import Column, DatasetSchema, Fixture, FixtureValue, Table
from bugclone_domain.models.platform import AdapterManifest

DEFAULT_BATCH_SIZE = 500


class SqlDatastoreAdapter(ABC):
    """Shared pipeline: plan rows -> batches -> dialect literals -> one transactional script."""

    engine: ClassVar[str]
    dialect: ClassVar[Dialect]
    capabilities: ClassVar[PlannerCapabilities]
    supports_default_keyword: ClassVar[bool] = True
    # Whether data statements alone load correctly inside an executor-owned transaction with
    # deferred constraints and the engine's default session settings (see render_fixture_statements).
    runner_safe: ClassVar[bool] = False
    manifest: AdapterManifest

    def __init__(self, *, batch_size: int = DEFAULT_BATCH_SIZE, detect_sensitive: bool = True) -> None:
        if batch_size < 1:
            raise ValueError("batch_size must be >= 1")
        self.batch_size = batch_size
        self.detect_sensitive = detect_sensitive

    # ------------------------------------------------------------------ protocol surface
    @abstractmethod
    def introspection_query(self) -> str: ...

    @abstractmethod
    def schema_from_introspection(self, rows: list[dict[str, Any]]) -> DatasetSchema: ...

    @abstractmethod
    def reset_sql(self, schema_sql: str) -> str: ...

    def plan_load(self, schema: DatasetSchema, fixture: Fixture, load_order: Sequence[Sequence[str]]) -> LoadPlan:
        self._check_engine(schema)
        return plan_load(schema, fixture, load_order, self.capabilities)

    def render_fixture(self, schema: DatasetSchema, fixture: Fixture, load_order: list[list[str]]) -> str:
        """Render the fixture as one transactional SQL script (INSERTs in load order)."""
        plan = self.plan_load(schema, fixture, load_order)
        tables = {t.name: t for t in schema.tables}
        lines: list[str] = [
            f"-- BugClone fixture load script (engine: {self.engine})",
            f"-- schema_hash: {schema.schema_hash()}",
            f"-- rows: {plan.row_count}; tables: {len(plan.tables)}",
        ]
        if plan.skipped_generated:
            lines.append("-- generated columns are computed by the database: " + ", ".join(plan.skipped_generated))
        lines.extend(self._preamble(schema, plan))
        lines.append(self._begin_sql())
        lines.extend(self._after_begin(schema, plan))
        for group in plan.groups:
            lines.extend(self._group_sql(tables, group))
        lines.extend(self._before_commit(schema, fixture, plan))
        lines.append("COMMIT;")
        lines.extend(self._after_commit(schema, fixture, plan))
        return "\n".join(lines) + "\n"

    def render_fixture_statements(self, schema: DatasetSchema, fixture: Fixture, load_order: list[list[str]]) -> str:
        """Runner-safe rendering: the fixture's data statements without transaction control.

        For executors that own the transaction and reject ``BEGIN``/``COMMIT``/``SET`` in fixture
        text (the BugClone runner runs a plain script with ``psql --single-transaction`` after
        ``SET CONSTRAINTS ALL DEFERRED``). The executor must (1) run the whole script in ONE
        transaction, (2) defer deferrable constraints - the script relies on it when the load plan
        breaks a deferrable cycle - and (3) keep the engine's default string semantics (PostgreSQL:
        ``standard_conforming_strings = on``, UTF-8 or SQL_ASCII client encoding).

        The INSERT/UPDATE statements and the post-load statements that are valid inside a
        transaction (PostgreSQL ``setval``) are byte-identical to :meth:`render_fixture`. Engines whose
        loads depend on session settings (MySQL time zone, SQL mode and foreign-key toggles; SQLite
        deferred foreign keys) raise :class:`UnsupportedError`; use :meth:`render_fixture` there.
        """
        if not self.runner_safe:
            raise UnsupportedError(
                f"runner-safe fixture rendering is not available for {self.engine}",
                details={
                    "engine": self.engine,
                    "remediation": "run render_fixture() as-is with the engine's own client (it manages "
                    "its transaction and session settings)",
                },
            )
        plan = self.plan_load(schema, fixture, load_order)
        toggled = [", ".join(g.tables) for g in plan.groups if g.fk_checks_off]
        if toggled:
            raise UnsupportedConstraintError(
                "the load needs foreign-key checks switched off, which a runner-safe script cannot do",
                details={"groups": toggled},
            )
        tables = {t.name: t for t in schema.tables}
        lines: list[str] = [
            f"-- BugClone fixture statements (engine: {self.engine}; runner-safe: no transaction control)",
            f"-- schema_hash: {schema.schema_hash()}",
            f"-- rows: {plan.row_count}; tables: {len(plan.tables)}",
            "-- run in ONE transaction with deferred constraints (the executor owns BEGIN/COMMIT)",
        ]
        if plan.skipped_generated:
            lines.append("-- generated columns are computed by the database: " + ", ".join(plan.skipped_generated))
        for group in plan.groups:
            lines.extend(self._group_sql(tables, group))
        lines.extend(self._before_commit(schema, fixture, plan))
        return "\n".join(lines) + "\n"

    # ------------------------------------------------------------------ dialect hooks
    @abstractmethod
    def literal(self, value: FixtureValue, ctx: ValueContext) -> str: ...

    @abstractmethod
    def table_ref(self, table_name: str) -> str: ...

    def _preamble(self, schema: DatasetSchema, plan: LoadPlan) -> list[str]:
        return []

    def _begin_sql(self) -> str:
        return "BEGIN;"

    def _after_begin(self, schema: DatasetSchema, plan: LoadPlan) -> list[str]:
        return []

    def _before_commit(self, schema: DatasetSchema, fixture: Fixture, plan: LoadPlan) -> list[str]:
        return []

    def _after_commit(self, schema: DatasetSchema, fixture: Fixture, plan: LoadPlan) -> list[str]:
        return []

    def _insert_modifier(self, table: Table, columns: list[str]) -> str:
        return ""

    def _fk_checks_sql(self, enabled: bool) -> list[str]:
        raise ValidationFailedError("this dialect cannot toggle foreign-key checks")

    def _verify_fks_sql(self, group: GroupPlan) -> list[str]:
        raise ValidationFailedError("this dialect cannot verify foreign keys after a toggle")

    def _default_values_sql(self, table: Table) -> str:
        return f"INSERT INTO {self.table_ref(table.name)} DEFAULT VALUES;"

    # ------------------------------------------------------------------ helpers
    def ident(self, name: str) -> str:
        return quote_ident(name, self.dialect)

    def _check_engine(self, schema: DatasetSchema) -> None:
        if schema.engine != self.engine:
            raise ValidationFailedError(
                "schema engine does not match the adapter",
                details={"kind": "schema_mismatch", "schema_engine": schema.engine, "adapter": self.engine},
            )

    def _group_sql(self, tables: dict[str, Table], group: GroupPlan) -> list[str]:
        out: list[str] = []
        if group.fk_checks_off:
            out.append("-- cyclic group without deferrable or nullable break: " + ", ".join(group.tables))
            out.extend(self._fk_checks_sql(False))
        for table, columns, rows in self._batches(tables, group.rows):
            out.append(self._insert_sql(table, columns, rows))
        if group.fk_checks_off:
            out.extend(self._fk_checks_sql(True))
            out.extend(self._verify_fks_sql(group))
        for upd in group.updates:
            out.append(self._update_sql(tables[upd.table], upd))
        return out

    def _batches(
        self, tables: dict[str, Table], rows: list[PlannedRow]
    ) -> list[tuple[Table, list[str], list[PlannedRow]]]:
        batches: list[tuple[Table, list[str], list[PlannedRow]]] = []
        current: list[PlannedRow] = []

        def flush() -> None:
            if not current:
                return
            table = tables[current[0].table]
            present = {k for r in current for k in r.values}
            columns = [c.name for c in table.columns if c.name in present]
            batches.append((table, columns, list(current)))
            current.clear()

        for row in rows:
            if current:
                same_table = current[0].table == row.table
                same_shape = self.supports_default_keyword or set(current[0].values) == set(row.values)
                if not (same_table and same_shape) or len(current) >= self.batch_size:
                    flush()
            current.append(row)
        flush()
        return batches

    def _insert_sql(self, table: Table, columns: list[str], rows: list[PlannedRow]) -> str:
        if not columns:
            return "\n".join(self._default_values_sql(table) for _ in rows)
        by_name = {c.name: c for c in table.columns}
        col_sql = ", ".join(self.ident(c) for c in columns)
        tuples: list[str] = []
        for row in rows:
            parts = []
            for col in columns:
                if col in row.values:
                    ctx = ValueContext(table=table.name, column=by_name[col], row=row.index)
                    parts.append(self.literal(row.values[col], ctx))
                else:
                    parts.append("DEFAULT")
            tuples.append("  (" + ", ".join(parts) + ")")
        modifier = self._insert_modifier(table, columns)
        head = f"INSERT INTO {self.table_ref(table.name)} ({col_sql}){modifier} VALUES\n"
        return head + ",\n".join(tuples) + ";"

    def _update_sql(self, table: Table, upd: DeferredUpdate) -> str:
        by_name = {c.name: c for c in table.columns}

        def lit(col: str, value: FixtureValue) -> str:
            return self.literal(value, ValueContext(table=table.name, column=by_name[col], row=upd.row))

        sets = ", ".join(f"{self.ident(c)} = {lit(c, v)}" for c, v in upd.values.items())
        where = " AND ".join(f"{self.ident(c)} = {lit(c, v)}" for c, v in upd.key.items())
        # identifiers are quoted and every value goes through the type-aware literal() renderer
        return f"UPDATE {self.table_ref(table.name)} SET {sets} WHERE {where};"  # noqa: S608

    @staticmethod
    def columns_of(table: Table) -> dict[str, Column]:
        return {c.name: c for c in table.columns}
