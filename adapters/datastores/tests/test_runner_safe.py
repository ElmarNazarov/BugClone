# SPDX-License-Identifier: Apache-2.0
"""Runner-safe fixture rendering (``render_fixture_statements``): data statements without transaction
control or session settings, loaded the way the BugClone runner loads plain fixture SQL."""

from __future__ import annotations

import re

import pytest
from ds_testkit import Container, load_json, pg_valid_fixture, read_data, unique_name

from bugclone_datastores.errors import UnsupportedConstraintError
from bugclone_datastores.graph import dependency_groups
from bugclone_datastores.mysql import MySQLAdapter
from bugclone_datastores.postgres import PostgresAdapter
from bugclone_datastores.sqlite import SQLiteAdapter
from bugclone_domain.errors import UnsupportedError
from bugclone_domain.models.dataset import DatasetSchema, Fixture

# Statements the runner refuses in plain fixture text, or that would change the executor's session.
_TX_OR_SESSION = re.compile(
    r"^\s*(BEGIN|START\s+TRANSACTION|COMMIT|ROLLBACK|END|ABORT|SET|RESET|PRAGMA)\b", re.IGNORECASE
)
PSQL = ("psql", "-U", "postgres", "-X", "-q", "-v", "ON_ERROR_STOP=1")


@pytest.fixture(scope="module")
def pg_schema() -> DatasetSchema:
    return PostgresAdapter().schema_from_introspection([{"bugclone_introspection": load_json("pg_introspection.json")}])


def _code_lines(script: str) -> list[str]:
    return [line for line in script.splitlines() if line.strip() and not line.lstrip().startswith("--")]


@pytest.mark.req("FR-28", "FR-32", "NFR-16")
def test_postgres_statements_have_no_transaction_control_or_session_settings(pg_schema: DatasetSchema) -> None:
    adapter = PostgresAdapter()
    order = dependency_groups(pg_schema)
    statements = adapter.render_fixture_statements(pg_schema, pg_valid_fixture(), order)
    full = adapter.render_fixture(pg_schema, pg_valid_fixture(), order)
    assert statements.startswith("-- BugClone fixture statements (engine: postgresql; runner-safe")
    assert not [line for line in _code_lines(statements) if _TX_OR_SESSION.match(line)]
    # Exactly the data and sequence statements of the self-contained script, in the same order.
    assert _code_lines(statements) == [line for line in _code_lines(full) if not _TX_OR_SESSION.match(line)]
    assert 'UPDATE "public"."departments" SET "head_team_id" = 5 WHERE "id" = 1;' in statements
    assert "OVERRIDING SYSTEM VALUE" in statements and "pg_catalog.setval" in statements
    assert statements == adapter.render_fixture_statements(pg_schema, pg_valid_fixture(), order)


@pytest.mark.req("FR-28", "T-07")
def test_postgres_statements_keep_the_load_plan_checks(pg_schema: DatasetSchema) -> None:
    fixture = Fixture(tables={"public.ping": [{"id": 1, "pong_id": 1}], "public.pong": [{"id": 1, "ping_id": 1}]})
    with pytest.raises(UnsupportedConstraintError):
        PostgresAdapter().render_fixture_statements(pg_schema, fixture, [])


@pytest.mark.req("FR-28", "NFR-16")
@pytest.mark.parametrize("adapter", [MySQLAdapter(database="app"), SQLiteAdapter()], ids=["mysql", "sqlite"])
def test_engines_that_need_session_settings_refuse_runner_safe_rendering(
    adapter: MySQLAdapter | SQLiteAdapter, pg_schema: DatasetSchema
) -> None:
    schema = pg_schema.model_copy(update={"engine": adapter.engine})
    with pytest.raises(UnsupportedError) as err:
        adapter.render_fixture_statements(schema, Fixture(), [])
    assert err.value.details["engine"] == adapter.engine
    assert "render_fixture()" in err.value.details["remediation"]


def _psql(container: Container, database: str, *args: str, stdin: str | None = None) -> str:
    return container.exec(*PSQL, "-d", database, *args, stdin=stdin)


@pytest.mark.docker
@pytest.mark.req("FR-28", "FR-31", "FR-32", "NFR-16")
def test_statements_load_atomically_in_one_runner_transaction(
    pg_container: Container, pg_schema: DatasetSchema
) -> None:
    """psql ``--single-transaction`` + ``SET CONSTRAINTS ALL DEFERRED`` (the runner's plain-load mode)."""
    name = unique_name()
    _psql(pg_container, "postgres", "-c", f'CREATE DATABASE "{name}"')
    try:
        _psql(pg_container, name, stdin=read_data("pg_schema.sql"))
        adapter = PostgresAdapter()
        fixture = pg_valid_fixture()
        script = adapter.render_fixture_statements(pg_schema, fixture, dependency_groups(pg_schema))
        _psql(pg_container, name, "--single-transaction", stdin="SET CONSTRAINTS ALL DEFERRED;\n" + script)
        for table_name, rows in fixture.tables.items():
            count = _psql(pg_container, name, "-tAc", f"SELECT count(*) FROM {adapter.table_ref(table_name)}")
            assert int(count.strip()) == len(rows), table_name
        new_id = _psql(
            pg_container, name, "-tAc", "INSERT INTO customers (email, name) VALUES ('n@x.test', 'N') RETURNING id"
        )
        assert new_id.strip().splitlines()[0] == "3"  # the identity continues after the fixture keys

        _psql(pg_container, "postgres", "-c", f'DROP DATABASE "{name}" WITH (FORCE)')
        _psql(pg_container, "postgres", "-c", f'CREATE DATABASE "{name}"')
        _psql(pg_container, name, stdin=read_data("pg_schema.sql"))
        broken = Fixture(
            tables={
                "public.customers": [{"id": 1, "email": "a@x.test", "name": "A", "region": "EU"}],
                "public.orders": [{"id": 1, "customer_id": 99, "ordered": 1}],
            }
        )
        bad = adapter.render_fixture_statements(pg_schema, broken, dependency_groups(pg_schema))
        code, _ = pg_container.exec_result(
            *PSQL, "-d", name, "--single-transaction", stdin="SET CONSTRAINTS ALL DEFERRED;\n" + bad
        )
        assert code != 0
        assert _psql(pg_container, name, "-tAc", "SELECT count(*) FROM customers").strip() == "0"
    finally:
        pg_container.exec_result(*PSQL, "-d", "postgres", "-c", f'DROP DATABASE IF EXISTS "{name}" WITH (FORCE)')
