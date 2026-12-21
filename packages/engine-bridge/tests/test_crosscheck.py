# SPDX-License-Identifier: Apache-2.0
"""Property tests: the Rust engine and the pure-Python reference agree on random schemas/fixtures.

Schemas mix composite keys, self references, back references (cycles, deferrable or not, NULL-able
or not) and uniques; fixtures contain duplicates, NULL keys, orphans, wrong types, missing cells,
unknown columns and unknown tables. Compared: SCC result, structural violations (multiset of
kind/table/row_key/constraint), load order, deferred groups, closure and the first reduction
candidate (including its content hash).
"""

from __future__ import annotations

import json
from collections import Counter
from collections.abc import Callable, Coroutine
from typing import Any

import pytest
from hypothesis import given, settings
from hypothesis import strategies as st

from bugclone_engine import reference
from bugclone_engine.client import EngineCallError, EngineClient

SyncCall = Callable[[Callable[[EngineClient], Coroutine[Any, Any, Any]]], Any]

NAMES = ["a", "b", "c", "Z", "public.t", "s.u", "é"]
VALUE_KINDS = ["integer", "smallint", "bigint", "text", "boolean"]
SETTINGS = settings(max_examples=120, deadline=None, database=None)


def _col(name: str, kind: str, nullable: bool) -> dict[str, Any]:
    return {"name": name, "type": {"kind": kind}, "nullable": nullable}


@st.composite
def schemas(draw: st.DrawFn) -> dict[str, Any]:
    n = draw(st.integers(1, 5))
    names = draw(st.permutations(NAMES))[:n]
    composite = [draw(st.booleans()) for _ in range(n)]
    tables = []
    for i in range(n):
        cols = [_col("id", "integer", False)]
        pk = ["id"]
        if composite[i]:
            cols.append(_col("k", "text", False))
            pk.append("k")
        cols.append(_col("v", draw(st.sampled_from(VALUE_KINDS)), draw(st.booleans())))
        fks = []
        for j in range(n):
            chance = 3 if j == i else (2 if j < i else 5)
            if draw(st.integers(0, chance)) != 0:
                continue
            prefix = "p" if j == i else f"r{j}"
            nullable = draw(st.booleans()) if j != i else True
            fk_cols = [prefix]
            cols.append(_col(prefix, "integer", nullable))
            if composite[j]:
                fk_cols.append(prefix + "k")
                cols.append(_col(prefix + "k", "text", nullable))
            fks.append(
                {
                    "name": f"fk_{i}_{j}",
                    "columns": fk_cols,
                    "ref_table": names[j],
                    "ref_columns": ["id", "k"] if composite[j] else ["id"],
                    "deferrable": draw(st.booleans()),
                }
            )
        uniques = [{"name": f"u_{i}", "columns": ["v"]}] if draw(st.integers(0, 3)) == 0 else []
        tables.append({"name": names[i], "columns": cols, "primary_key": pk, "foreign_keys": fks, "uniques": uniques})
    return {"tables": tables}


def _value(draw: st.DrawFn, kind: str) -> Any:
    if draw(st.integers(0, 9)) == 0:
        return draw(st.sampled_from([None, "oops", 1, True, 2**40, 70_000]))
    if kind in {"integer", "smallint", "bigint"}:
        return draw(st.integers(-3, 3))
    if kind == "text":
        return draw(st.text(alphabet="xyé🚀", max_size=2))
    return draw(st.booleans())


@st.composite
def cases(draw: st.DrawFn) -> tuple[dict[str, Any], dict[str, Any]]:
    schema = draw(schemas())
    tables: dict[str, list[dict[str, Any]]] = {}
    for table in schema["tables"]:
        rows = []
        for _ in range(draw(st.integers(0, 6))):
            row: dict[str, Any] = {}
            for col in table["columns"]:
                if draw(st.integers(0, 14)) == 0:
                    continue  # missing cell
                name, kind = col["name"], col["type"]["kind"]
                if name == "id" or (name.startswith(("r", "p")) and not name.endswith("k")):
                    row[name] = draw(st.sampled_from([None, 0, 1, 2, 3, 4]))
                elif name.endswith("k") or name == "k":
                    row[name] = draw(st.sampled_from(["x", "y", None]))
                else:
                    row[name] = _value(draw, kind)
            if draw(st.integers(0, 19)) == 0:
                row["zz"] = 1
            rows.append(row)
        tables[table["name"]] = rows
    if draw(st.integers(0, 9)) == 0:
        tables["ghost"] = [{"id": 1}]
    return schema, {"tables": tables}


def _structural(violations: list[dict[str, Any]]) -> Counter[str]:
    return Counter(json.dumps([v["kind"], v["table"], v["row_key"], v["constraint"]]) for v in violations)


def _roots(
    draw: Callable[[st.SearchStrategy[Any]], Any], schema: dict[str, Any], fixture: dict[str, Any]
) -> list[dict[str, Any]]:
    """Up to three existing row keys; mostly fully non-NULL so closures get compared, occasionally
    a NULL key so the INVALID_INPUT path is cross-checked too."""
    pool = []
    allow_null = draw(st.integers(0, 9)) == 0
    for table in schema["tables"]:
        for row in fixture["tables"].get(table["name"], []):
            key = [row.get(c) for c in table["primary_key"]]
            if allow_null or None not in key:
                pool.append({"table": table["name"], "key": key})
    if not pool:
        return []
    roots: list[dict[str, Any]] = draw(st.lists(st.sampled_from(pool), min_size=1, max_size=3))
    return roots


@pytest.mark.req("FR-28", "T-07")
@SETTINGS
@given(case=cases())
def test_scc_and_validation_agree(sync_engine: SyncCall, case: tuple[dict[str, Any], dict[str, Any]]) -> None:
    schema, fixture = case
    rust_scc = sync_engine(lambda c: c.call("graph.scc", {"schema": schema}))
    assert rust_scc == reference.scc_dict(schema)
    rust = sync_engine(lambda c: c.call("graph.validate", {"schema": schema, "fixture": fixture}))
    py = reference.validate_dict(schema, fixture)
    assert _structural(rust["violations"]) == _structural(py["violations"])
    assert rust["valid"] == py["valid"]
    assert rust["load_order"] == py["load_order"]
    assert rust["deferred_groups"] == py["deferred_groups"]


@pytest.mark.req("FR-28", "FR-29", "T-08")
@SETTINGS
@given(case=cases(), data=st.data())
def test_closure_and_first_reduction_candidate_agree(
    sync_engine: SyncCall, case: tuple[dict[str, Any], dict[str, Any]], data: st.DataObject
) -> None:
    schema, fixture = case
    roots = _roots(data.draw, schema, fixture)
    fk_names = [fk["name"] for t in schema["tables"] for fk in t["foreign_keys"]]
    via = data.draw(st.lists(st.sampled_from(fk_names), max_size=2, unique=True)) if fk_names else []
    payload = {"schema": schema, "fixture": fixture, "roots": roots, "include_children_via": via}
    try:
        expected: dict[str, Any] | None = reference.closure_dict(schema, fixture, roots, via)
        expected_error = None
    except reference.ReferenceSchemaError:
        expected, expected_error = None, "SCHEMA_MISMATCH"
    except ValueError:
        expected, expected_error = None, "INVALID_INPUT"
    try:
        rust = sync_engine(lambda c: c.call("graph.closure", payload))
    except EngineCallError as exc:
        assert exc.code.value == expected_error, exc.message
        return
    assert expected_error is None
    assert rust == expected
    if not roots:
        return
    expected_step = reference.reduce_first_step_dict(schema, fixture, roots)
    step = sync_engine(
        lambda c: c.call("reduce.next_candidate", {"schema": schema, "reference_fixture": fixture, "roots": roots})
    )
    assert step["best"] == expected_step["best"]
    assert step["done"] is False or expected_step["candidate"] is None
    if expected_step["candidate"] is None:
        return  # the closure already holds every row: the engine moves on to attribute passes
    assert step["candidate"] == expected_step["candidate"]
    assert reference.reduce_first_candidate_dict(schema, fixture, roots) == expected_step["candidate"]["fixture"]
