# SPDX-License-Identifier: Apache-2.0
"""Deterministic synthetic reference datasets for benchmark cases.

Every case dataset starts from the demo's own deterministic generator
(``examples/<app>/reference/generate.py``, fictional data only) and applies the case's declared,
app-agnostic transforms driven by the demo's ``DatasetSchema``:

1. ``seed``   - another generator seed (same planted trigger, different surrounding rows);
2. ``swap``   - exchange two primary-key values and every FK reference (relocates the trigger row);
3. ``set``    - overwrite column values of matching rows;
4. ``drop``   - remove matching rows and, recursively, every row that references them;
5. ``scale``  - clone every row outside the trigger closure ``scale - 1`` times with consistently
               offset integer keys and suffixed text keys (bigger reference, same single trigger).

The result is validated structurally (PK, NOT NULL, types, uniques, FK) with the engine's
pure-Python reference before it is used, so a broken variant fails loudly instead of producing a
misleading benchmark number.
"""

from __future__ import annotations

import copy
import importlib.util
import re
import sys
from dataclasses import dataclass
from functools import cache
from types import ModuleType
from typing import Any

from bugclone_bench.paths import examples_dir
from bugclone_bench.suite import DatasetVariant, RowFilter
from bugclone_domain.canonical import canonical_json, content_hash
from bugclone_domain.version import FIXTURE_SCHEMA

PG_INT_MAX = 2**31 - 1
Rows = list[dict[str, Any]]
Tables = dict[str, Rows]


class DatasetBuildError(ValueError):
    """A declared transform does not apply to the generated data (names tables/columns, never values)."""


@dataclass(frozen=True)
class MaterializedDataset:
    app: str
    seed: int
    generator_version: str
    schema: dict[str, Any]
    tables: Tables
    trigger: list[dict[str, Any]]

    @property
    def rows(self) -> int:
        return sum(len(rows) for rows in self.tables.values())

    def fixture(self) -> dict[str, Any]:
        return {"schema_version": FIXTURE_SCHEMA, "tables": self.tables}

    def fixture_bytes(self) -> bytes:
        return canonical_json(self.fixture()).encode("utf-8")

    @property
    def bytes(self) -> int:
        return len(self.fixture_bytes())

    @property
    def digest(self) -> str:
        return content_hash(self.fixture())


# ------------------------------------------------------------------------------ generator loading
@cache
def load_generator(app: str) -> ModuleType:
    """Import ``examples/<app>/reference/generate.py`` (trusted, standard-library-only repository code)."""
    path = examples_dir() / app / "reference" / "generate.py"
    if not path.is_file():
        raise DatasetBuildError(f"no reference generator for {app}")
    name = "bugclone_bench_demo_" + re.sub(r"[^a-z0-9_]", "_", app)
    spec = importlib.util.spec_from_file_location(name, path)
    if spec is None or spec.loader is None:
        raise DatasetBuildError(f"cannot load the reference generator of {app}")
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    spec.loader.exec_module(module)
    for attr in ("generate", "dataset_schema", "trigger_predicates", "SEED", "GENERATOR_VERSION"):
        if not hasattr(module, attr):
            raise DatasetBuildError(f"reference generator of {app} lacks {attr}")
    return module


# ------------------------------------------------------------------------------ schema helpers
class _Schema:
    def __init__(self, schema: dict[str, Any]) -> None:
        self.tables: dict[str, dict[str, Any]] = {t["name"]: t for t in schema["tables"]}
        self.columns: dict[str, dict[str, dict[str, Any]]] = {
            name: {c["name"]: c for c in t["columns"]} for name, t in self.tables.items()
        }

    def table(self, name: str) -> dict[str, Any]:
        if name not in self.tables:
            raise DatasetBuildError(f"unknown table {name}")
        return self.tables[name]

    def check_columns(self, table: str, columns: list[str]) -> None:
        known = self.columns[self.table(table)["name"]]
        missing = [c for c in columns if c not in known]
        if missing:
            raise DatasetBuildError(f"unknown columns on {table}: {', '.join(missing)}")

    def fks(self) -> list[tuple[str, dict[str, Any]]]:
        return [(name, fk) for name, t in self.tables.items() for fk in t.get("foreign_keys", [])]

    def key_columns(self, table: str) -> set[str]:
        t = self.table(table)
        cols = set(t.get("primary_key", []))
        for unique in t.get("uniques", []):
            cols.update(unique["columns"])
        for fk in t.get("foreign_keys", []):
            cols.update(fk["columns"])
        return cols

    def is_integer(self, table: str, column: str) -> bool:
        kind = self.columns[table][column]["type"]["kind"]
        return kind in {"integer", "bigint", "smallint"}


def _matches(row: dict[str, Any], flt: RowFilter) -> bool:
    return all(row.get(col) == value for col, value in flt.where.items())


def _require_rows(tables: Tables, flt: RowFilter, what: str) -> list[int]:
    rows = tables.get(flt.table, [])
    hits = [i for i, row in enumerate(rows) if _matches(row, flt)]
    if not hits:
        raise DatasetBuildError(f"{what}: no row of {flt.table} matches {sorted(flt.where)}")
    return hits


def _descendants(schema: _Schema, tables: Tables, seeds: dict[str, set[int]]) -> dict[str, set[int]]:
    """Rows that (transitively) reference the seed rows through any foreign key."""
    marked = {t: set(ix) for t, ix in seeds.items()}
    frontier = {t: set(ix) for t, ix in seeds.items()}
    while any(frontier.values()):
        nxt: dict[str, set[int]] = {}
        for child, fk in schema.fks():
            parent = fk["ref_table"]
            if not frontier.get(parent):
                continue
            keys = {
                tuple(tables[parent][i].get(c) for c in fk["ref_columns"]) for i in frontier[parent] if parent in tables
            }
            for j, row in enumerate(tables.get(child, [])):
                if j in marked.get(child, set()):
                    continue
                value = tuple(row.get(c) for c in fk["columns"])
                if None not in value and value in keys:
                    marked.setdefault(child, set()).add(j)
                    nxt.setdefault(child, set()).add(j)
        frontier = nxt
    return marked


# ------------------------------------------------------------------------------ transforms
def apply_swap(schema: _Schema, tables: Tables, table: str, column: str, a: int, b: int) -> None:
    schema.check_columns(table, [column])
    pk = schema.table(table).get("primary_key", [])
    if pk != [column]:
        raise DatasetBuildError(f"swap needs the single-column primary key of {table}")
    rows = tables.get(table, [])
    have = {row.get(column) for row in rows}
    if a not in have or b not in have:
        raise DatasetBuildError(f"swap: both keys must exist in {table}")

    def flip(value: Any) -> Any:
        if value == a:
            return b
        if value == b:
            return a
        return value

    for row in rows:
        row[column] = flip(row[column])
    for child, fk in schema.fks():
        if fk["ref_table"] == table and fk["ref_columns"] == [column]:
            (fk_col,) = fk["columns"]
            for row in tables.get(child, []):
                row[fk_col] = flip(row.get(fk_col))


def apply_set(schema: _Schema, tables: Tables, flt: RowFilter, values: dict[str, Any]) -> None:
    schema.check_columns(flt.table, [*flt.where, *values])
    for i in _require_rows(tables, flt, "set"):
        tables[flt.table][i].update(values)


def apply_drop(schema: _Schema, tables: Tables, filters: list[RowFilter]) -> None:
    seeds: dict[str, set[int]] = {}
    for flt in filters:
        schema.check_columns(flt.table, list(flt.where))
        seeds.setdefault(flt.table, set()).update(_require_rows(tables, flt, "drop"))
    doomed = _descendants(schema, tables, seeds)
    for table, indexes in doomed.items():
        tables[table] = [row for i, row in enumerate(tables[table]) if i not in indexes]


def _suffix_text(value: str, copy_no: int) -> str:
    if "@" in value:
        local, _, domain = value.partition("@")
        return f"{local}+r{copy_no}@{domain}"
    return f"{value}-r{copy_no}"


def apply_scale(
    schema: _Schema,
    tables: Tables,
    factor: int,
    trigger_rows: list[RowFilter],
    extra_text_columns: dict[str, set[str]] | None = None,
) -> None:
    if factor <= 1:
        return
    seeds: dict[str, set[int]] = {}
    for flt in trigger_rows:
        schema.check_columns(flt.table, list(flt.where))
        seeds.setdefault(flt.table, set()).update(_require_rows(tables, flt, "trigger_rows"))
    protected = _descendants(schema, tables, seeds)
    key_cols = {name: schema.key_columns(name) for name in schema.tables}
    for table, cols in (extra_text_columns or {}).items():
        schema.check_columns(table, sorted(cols))
        key_cols.setdefault(table, set()).update(cols)
    max_int = 0
    for name, rows in tables.items():
        for col in key_cols.get(name, set()):
            if not schema.is_integer(name, col):
                continue
            for row in rows:
                value = row.get(col)
                if isinstance(value, int) and not isinstance(value, bool):
                    max_int = max(max_int, abs(value))
    span = 10 ** (len(str(max_int)) + 1)
    if max_int + (factor - 1) * span > PG_INT_MAX:
        raise DatasetBuildError(f"scale {factor} would overflow 32-bit integer keys")
    originals = {name: list(rows) for name, rows in tables.items()}
    for copy_no in range(1, factor):
        for name, rows in originals.items():
            skip = protected.get(name, set())
            clones: Rows = []
            for i, row in enumerate(rows):
                if i in skip:
                    continue
                clone = dict(row)
                for col in key_cols.get(name, set()):
                    value = clone.get(col)
                    if value is None or isinstance(value, bool):
                        continue
                    if isinstance(value, int) and schema.is_integer(name, col):
                        clone[col] = value + copy_no * span
                    elif isinstance(value, str):
                        clone[col] = _suffix_text(value, copy_no)
                clones.append(clone)
            tables[name].extend(clones)


def _extra_text_columns(variant: DatasetVariant) -> dict[str, set[str]]:
    out: dict[str, set[str]] = {}
    for qualified in variant.clone_suffix_columns:
        table, _, column = qualified.rpartition(".")
        out.setdefault(table, set()).add(column)
    return out


def materialize(app: str, variant: DatasetVariant) -> MaterializedDataset:
    """Build the reference dataset of a case. Deterministic: same app + variant -> same digest."""
    generator = load_generator(app)
    seed = int(generator.SEED if variant.seed is None else variant.seed)
    schema_json: dict[str, Any] = generator.dataset_schema()
    tables: Tables = copy.deepcopy(generator.generate(seed))
    schema = _Schema(schema_json)
    for name in tables:
        schema.table(name)
    if variant.swap is not None:
        s = variant.swap
        apply_swap(schema, tables, s.table, s.column, s.a, s.b)
    for op in variant.set:
        apply_set(schema, tables, op, dict(op.values))
    if variant.drop:
        apply_drop(schema, tables, list(variant.drop))
    apply_scale(schema, tables, variant.scale, list(variant.trigger_rows), _extra_text_columns(variant))
    ordered = {t["name"]: tables.get(t["name"], []) for t in schema_json["tables"] if t["name"] in tables}
    dataset = MaterializedDataset(
        app=app,
        seed=seed,
        generator_version=str(generator.GENERATOR_VERSION),
        schema=schema_json,
        tables=ordered,
        trigger=generator.trigger_predicates(),
    )
    _validate(dataset)
    return dataset


def _validate(dataset: MaterializedDataset) -> None:
    from bugclone_engine import reference  # pure-Python structural validation (no engine process)

    result = reference.validate_dict(dataset.schema, dataset.fixture())
    if not result["valid"]:
        kinds = sorted({v["kind"] for v in result["violations"]})
        raise DatasetBuildError(f"{dataset.app}: transformed dataset is structurally invalid ({', '.join(kinds)})")
