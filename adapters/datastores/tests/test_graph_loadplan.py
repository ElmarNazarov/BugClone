# SPDX-License-Identifier: Apache-2.0
from __future__ import annotations

import pytest
from ds_testkit import col, fk, schema, table
from hypothesis import given, settings
from hypothesis import strategies as st

from bugclone_datastores.errors import FixtureValueError, UnsupportedConstraintError
from bugclone_datastores.graph import dependency_groups, is_cyclic_group, strongly_connected_components
from bugclone_datastores.loadplan import (
    LoadPlan,
    PlannerCapabilities,
    effective_groups,
    plan_load,
    validate_fixture_shape,
)
from bugclone_domain.enums import ErrorCode
from bugclone_domain.models.dataset import ColumnKind, DatasetSchema, Fixture

PG_CAPS = PlannerCapabilities(deferral="per_constraint", self_row_reference_ok=True, fk_checks_toggle=False)
MYSQL_CAPS = PlannerCapabilities(deferral="none", self_row_reference_ok=True, fk_checks_toggle=True)
SQLITE_CAPS = PlannerCapabilities(deferral="all", self_row_reference_ok=True, fk_checks_toggle=False)


def shop() -> DatasetSchema:
    return schema(
        "postgresql",
        table("public.customers", [col("id", nullable=False), col("referrer", nullable=True)],
              fks=[fk("customers_referrer_fk", ["referrer"], "public.customers")]),
        table("public.orders", [col("id", nullable=False), col("customer_id", nullable=False)],
              fks=[fk("orders_customer_fk", ["customer_id"], "public.customers")]),
        table("public.items", [col("order_id", nullable=False), col("line", nullable=False),
                               col("total", ColumnKind.NUMERIC, generated=True)],
              pk=["order_id", "line"], fks=[fk("items_order_fk", ["order_id"], "public.orders")]),
        table("public.dept", [col("id", nullable=False), col("head", nullable=True)],
              fks=[fk("dept_head_fk", ["head"], "public.team")]),
        table("public.team", [col("id", nullable=False), col("dept", nullable=False)],
              fks=[fk("team_dept_fk", ["dept"], "public.dept")]),
    )  # fmt: skip


@pytest.mark.req("FR-28")
def test_strongly_connected_components() -> None:
    edges = {"a": {"b"}, "b": {"c"}, "c": {"a"}, "d": {"a"}, "e": set()}
    comps = sorted(sorted(c) for c in strongly_connected_components(edges))
    assert comps == [["a", "b", "c"], ["d"], ["e"]]


@pytest.mark.req("FR-28", "T-09")
def test_dependency_groups_put_parents_first_and_group_cycles() -> None:
    groups = dependency_groups(shop())
    flat = [t for g in groups for t in g]
    assert flat.index("public.customers") < flat.index("public.orders") < flat.index("public.items")
    assert sorted(next(g for g in groups if "public.dept" in g)) == ["public.dept", "public.team"]
    assert is_cyclic_group(shop(), ["public.dept", "public.team"])
    assert is_cyclic_group(shop(), ["public.customers"])  # self-reference
    assert not is_cyclic_group(shop(), ["public.orders"])
    assert groups == dependency_groups(shop())  # deterministic


@pytest.mark.req("T-07")
def test_fixture_shape_errors_name_positions_only() -> None:
    with pytest.raises(FixtureValueError) as err:
        validate_fixture_shape(shop(), Fixture(tables={"public.nope": [{"id": 1}]}))
    assert err.value.details["kind"] == "unknown_table"
    with pytest.raises(FixtureValueError) as err:
        validate_fixture_shape(shop(), Fixture(tables={"public.orders": [{"id": 1, "secret": "s3cr3t-value"}]}))
    assert err.value.details == {"table": "public.orders", "kind": "unknown_column", "column": "secret", "row": 0}
    assert "s3cr3t-value" not in str(err.value)


@pytest.mark.req("T-07")
def test_load_order_validation_and_backward_merge() -> None:
    fixture = Fixture(tables={"public.customers": [{"id": 1}], "public.orders": [{"id": 1, "customer_id": 1}]})
    with pytest.raises(FixtureValueError) as err:
        effective_groups(shop(), fixture, [["public.customers"], ["public.customers"]])
    assert err.value.details["kind"] == "invalid_load_order"
    with pytest.raises(FixtureValueError) as err:
        effective_groups(shop(), fixture, [["public.customers"]])
    assert err.value.details["kind"] == "invalid_load_order"
    merged = effective_groups(shop(), fixture, [["public.orders"], ["public.customers"]])
    assert merged == [["public.orders", "public.customers"]]


@pytest.mark.req("FR-28")
def test_self_reference_rows_are_ordered_parent_first() -> None:
    fixture = Fixture(tables={"public.customers": [{"id": 2, "referrer": 1}, {"id": 1, "referrer": None}]})
    plan = plan_load(shop(), fixture, [], MYSQL_CAPS)
    assert [r.values["id"] for r in plan.groups[0].rows] == [1, 2]
    assert plan.groups[0].updates == []


@pytest.mark.req("FR-28")
def test_nullable_cycle_breaks_with_update() -> None:
    fixture = Fixture(tables={"public.dept": [{"id": 1, "head": 7}], "public.team": [{"id": 7, "dept": 1}]})
    plan = plan_load(shop(), fixture, [], PG_CAPS)
    group = plan.groups[0]
    assert [(r.table, r.values) for r in group.rows] == [
        ("public.dept", {"id": 1, "head": None}),
        ("public.team", {"id": 7, "dept": 1}),
    ]
    assert [(u.table, u.key, u.values) for u in group.updates] == [("public.dept", {"id": 1}, {"head": 7})]


@pytest.mark.req("FR-28")
def test_deferrable_cycle_relies_on_deferral() -> None:
    deferrable = shop().model_copy(deep=True)
    for t in deferrable.tables:
        if t.name in ("public.dept", "public.team"):
            t.foreign_keys = [
                f.model_copy(update={"deferrable": True, "initially_deferred": True}) for f in t.foreign_keys
            ]
    fixture = Fixture(tables={"public.dept": [{"id": 1, "head": 7}], "public.team": [{"id": 7, "dept": 1}]})
    plan = plan_load(deferrable, fixture, [], PG_CAPS)
    assert plan.needs_deferral
    assert plan.groups[0].updates == []


@pytest.mark.req("FR-28", "FP-01")
def test_hard_cycle_is_a_typed_unsupported_constraint() -> None:
    hard = schema(
        "postgresql",
        table(
            "public.a", [col("id", nullable=False), col("b_id", nullable=False)], fks=[fk("a_b", ["b_id"], "public.b")]
        ),
        table(
            "public.b", [col("id", nullable=False), col("a_id", nullable=False)], fks=[fk("b_a", ["a_id"], "public.a")]
        ),
    )
    fixture = Fixture(tables={"public.a": [{"id": 1, "b_id": 1}], "public.b": [{"id": 1, "a_id": 1}]})
    with pytest.raises(UnsupportedConstraintError) as err:
        plan_load(hard, fixture, [], PG_CAPS)
    assert err.value.code == ErrorCode.UNSUPPORTED_CONSTRAINT
    assert sorted(err.value.details["constraints"]) == ["a_b", "b_a"]
    plan = plan_load(hard, fixture, [], MYSQL_CAPS)
    assert plan.groups[0].fk_checks_off
    assert sorted(f.name for _, f in plan.groups[0].verify_fks) == ["a_b", "b_a"]
    plan = plan_load(hard, fixture, [], SQLITE_CAPS)
    assert plan.needs_deferral


@pytest.mark.req("FR-28")
def test_generated_columns_are_skipped() -> None:
    fixture = Fixture(
        tables={
            "public.customers": [{"id": 1}],
            "public.orders": [{"id": 1, "customer_id": 1}],
            "public.items": [{"order_id": 1, "line": 1, "total": "3.00"}],
        }
    )
    plan = plan_load(shop(), fixture, [], PG_CAPS)
    assert plan.skipped_generated == ["public.items.total"]
    assert all("total" not in r.values for g in plan.groups for r in g.rows)


# ---------------------------------------------------------------------------- property: replay is FK-safe
def replay(schema_: DatasetSchema, plan: LoadPlan, fixture: Fixture, caps: PlannerCapabilities) -> None:
    """Simulate the script: every non-deferred FK must point at an inserted row when written."""
    tables = {t.name: t for t in schema_.tables}
    stored: dict[str, list[dict[str, object]]] = {name: [] for name in tables}

    def exists(table_name: str, columns: list[str], values: list[object]) -> bool:
        return any(all(r.get(c) == v for c, v in zip(columns, values, strict=True)) for r in stored[table_name])

    def check(table_name: str, row: dict[str, object], group_deferred: bool) -> None:
        for f in tables[table_name].foreign_keys:
            values = [row.get(c) for c in f.columns]
            if any(v is None for v in values):
                continue
            if group_deferred and (caps.deferral == "all" or (caps.deferral == "per_constraint" and f.deferrable)):
                continue
            assert exists(f.ref_table, f.ref_columns, values), f"{f.name} violated on write"

    for group in plan.groups:
        deferred = group.relies_on_deferral or group.fk_checks_off
        for row in group.rows:
            stored[row.table].append(dict(row.values))
            check(row.table, row.values, deferred)
        for upd in group.updates:
            target = next(r for r in stored[upd.table] if all(r.get(k) == v for k, v in upd.key.items()))
            target.update(upd.values)
            check(upd.table, target, deferred)
    for table_name, rows in fixture.tables.items():
        assert sorted(map(repr, stored[table_name])) == sorted(map(repr, rows))


@pytest.mark.req("FR-28", "FR-31")
@settings(max_examples=120, deadline=None)
@given(parents=st.lists(st.one_of(st.none(), st.integers(min_value=0, max_value=11)), min_size=1, max_size=12))
def test_nullable_self_cycles_always_replay_safely(parents: list[int | None]) -> None:
    rows = [{"id": i, "referrer": (p if p is not None and p < len(parents) else None)} for i, p in enumerate(parents)]
    fixture = Fixture(tables={"public.customers": rows})
    s = schema("mysql", *[t for t in shop().tables if t.name == "public.customers"])
    for caps in (MYSQL_CAPS, PG_CAPS, SQLITE_CAPS):
        plan = plan_load(s, fixture, [], caps)
        replay(s, plan, fixture, caps)
