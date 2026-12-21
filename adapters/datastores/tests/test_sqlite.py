# SPDX-License-Identifier: Apache-2.0
"""SQLite adapter against real in-process databases (stdlib sqlite3)."""

from __future__ import annotations

import hashlib
import sqlite3
from pathlib import Path

import pytest
from ds_testkit import read_data
from hypothesis import HealthCheck, given, settings
from hypothesis import strategies as st

from bugclone_datastores.checks import predicate_to_sql
from bugclone_datastores.errors import FixtureValueError
from bugclone_datastores.graph import dependency_groups
from bugclone_datastores.sqlexpr import Dialect
from bugclone_datastores.sqlite import (
    SQLiteAdapter,
    apply_script,
    checkpoint,
    clone_database,
    column_type_for,
    create_database,
    introspect_file,
    parse_create_table,
)
from bugclone_domain.errors import ValidationFailedError
from bugclone_domain.models.dataset import (
    BoolPred,
    CmpPred,
    ColExpr,
    ColumnKind,
    DatasetSchema,
    Fixture,
    InPred,
    LitExpr,
    Predicate,
)
from bugclone_domain.protocols import DatastoreAdapter


def sha256_file(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


@pytest.fixture
def source_db(tmp_path: Path) -> Path:
    return create_database(tmp_path / "source.db", read_data("sqlite_schema.sql"))


@pytest.fixture
def lite_schema(source_db: Path) -> DatasetSchema:
    return SQLiteAdapter().schema_from_introspection(introspect_file(source_db))


def valid_fixture() -> Fixture:
    return Fixture(
        tables={
            "main.customers": [
                {"id": 2, "email": "b@x", "name": "B'o\x00b", "referred_by": 1, "vip": True},
                {"id": 1, "email": "a@x", "name": "Ünï 🚀", "credit": "1.25"},
            ],
            "main.warehouses": [{"region": "EU", "code": "W1", "name": "Main", "manager_id": 10}],
            "main.employees": [
                {"id": 10, "warehouse_region": "EU", "warehouse_code": "W1", "manager_id": 11},
                {"id": 11, "warehouse_region": "EU", "warehouse_code": "W1", "manager_id": 10},
            ],
            "main.orders": [{"id": 5, "customer_id": 1, "ordered": 3, "shipped": 1, "meta": "{}"}],
            "main.order_items": [{"order_id": 5, "line_no": 1, "sku": "ABC-1", "quantity": 2, "unit_price": "2.5"}],
            "main.shipments": [{"id": 1, "order_id": 5, "line_no": 1, "qty": 1, "payload": "\\x00ff10"}],
            "main.ping": [{"id": 1, "pong_id": 1}],
            "main.pong": [{"id": 1, "ping_id": 1}],
        }
    )


@pytest.mark.req("FP-04")
def test_introspection_facts(lite_schema: DatasetSchema) -> None:
    assert isinstance(SQLiteAdapter(), DatastoreAdapter)
    customers = lite_schema.table("main.customers")
    cols = {c.name: c for c in customers.columns}
    assert cols["id"].default == "identity"
    assert cols["id"].default_literal == {"rowid_alias": True, "autoincrement": True}
    assert (cols["vip"].type.kind, cols["vip"].default_literal) == (ColumnKind.BOOLEAN, False)
    assert (cols["region"].default, cols["region"].default_literal) == ("literal", "EU")
    assert cols["created_at"].default == "expression"
    assert customers.foreign_keys[0].ref_table == "main.customers"
    checks = {c.name: c for c in customers.checks}
    assert set(checks) == {"customers_credit_check", "customers_name_check", "customers_region_chk"}
    assert all(c.supported for c in checks.values())
    employees = lite_schema.table("main.employees")
    composite = next(f for f in employees.foreign_keys if f.name == "employees_warehouse_fk")
    assert (composite.columns, composite.ref_columns, composite.initially_deferred) == (
        ["warehouse_region", "warehouse_code"],
        ["region", "code"],
        True,
    )
    items = {c.name: c for c in lite_schema.table("main.order_items").columns}
    assert items["total"].generated and items["total"].default_literal == {"expression": "quantity * unit_price"}
    assert lite_schema.table("main.order_items").primary_key == ["order_id", "line_no"]
    orders = lite_schema.table("main.orders")
    assert "partial unique index: orders_external_ref_uq" in orders.unsupported
    assert "trigger: orders_touch" in orders.unsupported
    warehouses = {c.name: c for c in lite_schema.table("main.warehouses").checks}
    assert warehouses["warehouses_code_upper"].supported is False


@pytest.mark.req("FP-04", "FT-02", "FR-28", "FR-32")
def test_clone_load_and_fk_enforcement(tmp_path: Path, source_db: Path, lite_schema: DatasetSchema) -> None:
    before = sha256_file(source_db)
    clone = clone_database(source_db, tmp_path / "clone.db")
    script = SQLiteAdapter().render_fixture(lite_schema, valid_fixture(), dependency_groups(lite_schema))
    assert "PRAGMA foreign_keys = ON;" in script and "PRAGMA defer_foreign_keys = ON;" in script
    apply_script(clone, script)
    conn = sqlite3.connect(clone)
    try:
        counts = {
            t: conn.execute(f'SELECT count(*) FROM "{t.split(".")[1]}"').fetchone()[0] for t in valid_fixture().tables
        }
        assert counts == {t: len(rows) for t, rows in valid_fixture().tables.items()}
        assert conn.execute("SELECT name FROM customers WHERE id = 2").fetchone()[0] == "B'o\x00b"
        assert conn.execute("SELECT name FROM customers WHERE id = 1").fetchone()[0] == "Ünï 🚀"
        assert conn.execute("SELECT payload FROM shipments").fetchone()[0] == b"\x00\xff\x10"
        assert conn.execute("SELECT total FROM order_items").fetchone()[0] == 5.0
        conn.execute("INSERT INTO customers (email, name) VALUES ('c@x', 'C')")
        assert conn.execute("SELECT max(id) FROM customers").fetchone()[0] == 3
        conn.commit()
    finally:
        conn.close()
    assert sha256_file(source_db) == before  # FP-04: the source stays untouched
    orphan = Fixture(tables={"main.orders": [{"id": 9, "customer_id": 999, "ordered": 1}]})
    with pytest.raises(sqlite3.IntegrityError):
        apply_script(clone, SQLiteAdapter().render_fixture(lite_schema, orphan, [["main.orders"]]))
    conn = sqlite3.connect(clone)
    try:
        assert conn.execute("SELECT count(*) FROM orders").fetchone()[0] == 1  # rolled back atomically
    finally:
        conn.close()


@pytest.mark.req("FR-31", "FT-02")
def test_check_violation_is_rejected(tmp_path: Path, source_db: Path, lite_schema: DatasetSchema) -> None:
    clone = clone_database(source_db, tmp_path / "clone.db")
    bad = Fixture(tables={"main.customers": [{"id": 1, "email": "a", "name": "n", "region": "XX"}]})
    with pytest.raises(sqlite3.IntegrityError):
        apply_script(clone, SQLiteAdapter().render_fixture(lite_schema, bad, []))


@pytest.mark.req("FP-04")
def test_wal_source_is_cloned_consistently_and_left_alone(tmp_path: Path) -> None:
    source = tmp_path / "wal.db"
    writer = sqlite3.connect(source, isolation_level=None)
    try:
        writer.execute("PRAGMA journal_mode = WAL")
        writer.execute("PRAGMA wal_autocheckpoint = 0")
        writer.execute("CREATE TABLE t (id INTEGER PRIMARY KEY, v TEXT)")
        writer.executemany("INSERT INTO t (v) VALUES (?)", [(str(i),) for i in range(50)])
        wal = source.with_name("wal.db-wal")
        assert wal.exists() and wal.stat().st_size > 0
        main_before, wal_before = sha256_file(source), sha256_file(wal)
        clone = clone_database(source, tmp_path / "clone.db")
        assert sha256_file(source) == main_before
        assert sha256_file(wal) == wal_before
    finally:
        writer.close()
    conn = sqlite3.connect(clone)
    try:
        assert conn.execute("SELECT count(*) FROM t").fetchone()[0] == 50
        assert conn.execute("PRAGMA journal_mode").fetchone()[0] == "delete"
    finally:
        conn.close()
    checkpoint(clone)  # harmless on a non-WAL clone


@pytest.mark.req("FP-04", "NFR-16")
def test_file_helpers_refuse_to_overwrite(tmp_path: Path, source_db: Path) -> None:
    with pytest.raises(ValidationFailedError):
        create_database(source_db, "CREATE TABLE x (id INTEGER);")
    with pytest.raises(ValidationFailedError):
        clone_database(source_db, source_db)


@pytest.mark.req("NFR-16")
def test_reset_sql_recreates_tables(tmp_path: Path, source_db: Path, lite_schema: DatasetSchema) -> None:
    clone = clone_database(source_db, tmp_path / "clone.db")
    apply_script(clone, SQLiteAdapter().render_fixture(lite_schema, valid_fixture(), []))
    reset = SQLiteAdapter().reset_sql(read_data("sqlite_schema.sql"), drop_tables=[t.name for t in lite_schema.tables])
    apply_script(clone, reset)
    after = SQLiteAdapter().schema_from_introspection(introspect_file(clone))
    assert after.schema_hash() == lite_schema.schema_hash()
    conn = sqlite3.connect(clone)
    try:
        assert conn.execute("SELECT count(*) FROM customers").fetchone()[0] == 0
    finally:
        conn.close()


@pytest.mark.req("FR-32")
def test_sqlite_type_affinity_mapping() -> None:
    assert column_type_for("VARCHAR(20)").length == 20
    assert column_type_for("BIGINT").kind is ColumnKind.BIGINT
    assert column_type_for("DOUBLE PRECISION").kind is ColumnKind.DOUBLE
    assert column_type_for("NUMERIC(10, 2)").scale == 2
    assert column_type_for("").kind is ColumnKind.OTHER
    parsed = parse_create_table('CREATE TABLE "x" (a INT CONSTRAINT pos CHECK (a > 0), b AS (a + 1) VIRTUAL) STRICT')
    assert parsed.checks == [("pos", "a > 0", "a")]
    assert parsed.generated == {"b": "a + 1"}
    assert parsed.strict


@pytest.mark.req("FR-32", "T-07")
def test_ill_typed_values_are_rejected(lite_schema: DatasetSchema) -> None:
    bad = Fixture(tables={"main.shipments": [{"id": 1, "order_id": 1, "line_no": 1, "qty": 1, "payload": "\\xZZ"}]})
    with pytest.raises(FixtureValueError):
        SQLiteAdapter().render_fixture(lite_schema, bad, [])


# ---------------------------------------------------------------------------- properties
_TEXT = st.text(alphabet=st.characters(blacklist_categories=("Cs",)), max_size=40)


@pytest.mark.req("FR-32", "T-09")
@settings(max_examples=60, deadline=None, suppress_health_check=[HealthCheck.function_scoped_fixture])
@given(
    rows=st.lists(
        st.fixed_dictionaries(
            {
                "t": _TEXT,
                "n": st.integers(min_value=-(2**63), max_value=2**63 - 1),
                "b": st.booleans(),
                "raw": st.binary(max_size=32),
            }
        ),
        min_size=1,
        max_size=8,
    )
)
def test_literal_round_trip_through_sqlite(
    tmp_path_factory: pytest.TempPathFactory, rows: list[dict[str, object]]
) -> None:
    path = tmp_path_factory.mktemp("rt") / "rt.db"
    create_database(path, "CREATE TABLE v (id INTEGER PRIMARY KEY, t TEXT, n BIGINT, b BOOLEAN, raw BLOB);")
    adapter = SQLiteAdapter()
    schema_ = adapter.schema_from_introspection(introspect_file(path))
    fixture_rows = [
        {"id": i + 1, "t": r["t"], "n": r["n"], "b": r["b"], "raw": "\\x" + r["raw"].hex()}  # type: ignore[union-attr]
        for i, r in enumerate(rows)
    ]
    apply_script(path, adapter.render_fixture(schema_, Fixture(tables={"main.v": fixture_rows}), []))
    conn = sqlite3.connect(path)
    try:
        stored = conn.execute("SELECT t, n, b, raw FROM v ORDER BY id").fetchall()
    finally:
        conn.close()
    assert stored == [(r["t"], r["n"], int(bool(r["b"])), r["raw"]) for r in rows]


_CHECK_COLS = ["a", "b"]


def _check_predicate(table_name: str) -> st.SearchStrategy[Predicate]:
    leaf = st.one_of(
        st.builds(
            lambda c, op, v: CmpPred(left=ColExpr(table=table_name, column=c), op=op, right=LitExpr(value=v)),
            st.sampled_from(_CHECK_COLS),
            st.sampled_from(["eq", "ne", "lt", "le", "gt", "ge"]),
            st.integers(min_value=-1000, max_value=1000),
        ),
        st.builds(
            lambda c, vs: InPred(expr=ColExpr(table=table_name, column=c), values=vs),
            st.sampled_from(_CHECK_COLS),
            st.lists(st.integers(min_value=0, max_value=9), min_size=1, max_size=4),
        ),
    )
    return st.one_of(leaf, st.builds(lambda xs: BoolPred(kind="or", args=xs), st.lists(leaf, min_size=2, max_size=3)))


@st.composite
def _ddl_schemas(draw: st.DrawFn) -> tuple[str, list[tuple[str, list[str], Predicate | None]]]:
    count = draw(st.integers(min_value=1, max_value=5))
    statements = []
    expected = []
    for i in range(count):
        name = f"t{i}"
        parents = draw(st.lists(st.integers(min_value=0, max_value=i), unique=True, max_size=2)) if i else []
        pred = draw(st.one_of(st.none(), _check_predicate(f"main.{name}")))
        cols = ["id INTEGER PRIMARY KEY", "a INTEGER NOT NULL", "b INTEGER"]
        cols += [f"p{p} INTEGER REFERENCES t{p} (id)" for p in parents]
        if pred is not None:
            cols.append(f"CONSTRAINT {name}_chk CHECK {predicate_to_sql(pred, Dialect.SQLITE)}")
        statements.append(f"CREATE TABLE {name} ({', '.join(cols)});")
        expected.append((name, [f"main.t{p}" for p in parents], pred))
    return "\n".join(statements), expected


@pytest.mark.req("FP-04", "T-09")
@settings(max_examples=40, deadline=None, suppress_health_check=[HealthCheck.function_scoped_fixture])
@given(case=_ddl_schemas())
def test_ddl_introspection_round_trip(
    tmp_path_factory: pytest.TempPathFactory, case: tuple[str, list[tuple[str, list[str], Predicate | None]]]
) -> None:
    ddl, expected = case
    path = create_database(tmp_path_factory.mktemp("ddl") / "s.db", ddl)
    result = SQLiteAdapter().schema_from_introspection(introspect_file(path))
    assert [t.name for t in result.tables] == sorted(f"main.{name}" for name, _, _ in expected)
    for name, parents, pred in expected:
        t = result.table(f"main.{name}")
        assert t.primary_key == ["id"]
        assert sorted(f.ref_table for f in t.foreign_keys) == sorted(parents)
        assert [c.name for c in t.columns if not c.nullable] == ["id", "a"]
        if pred is None:
            assert t.checks == []
        else:
            assert [c.predicate for c in t.checks] == [pred]
    again = SQLiteAdapter().schema_from_introspection(introspect_file(path))
    assert again.schema_hash() == result.schema_hash()
