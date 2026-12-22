# SPDX-License-Identifier: Apache-2.0
"""Dataset helpers shared by the reproduce, replay and verify-fix workflows (Master §7.3, FR-27..FR-35).

* fixture SQL rendering through ``bugclone_datastores`` (load order from the FK graph);
* root rows of a reduction from the plan's root tables and the oracle variables;
* the reference fixture of the application's manifest (approved fictional data, FR-27) and its
  trigger predicates;
* the canonical hash/size of a fixture (identical to the engine and ``content_hash``).
"""

from __future__ import annotations

import json
import re
from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from bugclone_datastores import get_datastore_adapter
from bugclone_datastores.graph import dependency_groups
from bugclone_domain.errors import BugCloneError, ValidationFailedError
from bugclone_domain.models.dataset import (
    AggExpr,
    BoolPred,
    CmpPred,
    ColumnKind,
    DatasetSchema,
    Fixture,
    LitExpr,
    RowRef,
    ScopedPredicate,
    TableTarget,
)
from bugclone_engine.reference import fixture_hash

_TX_LINE = re.compile(r"^\s*(BEGIN|COMMIT|START\s+TRANSACTION|END)\s*;\s*$", re.IGNORECASE)
EMPTY_FIXTURE = Fixture(tables={})


def fixture_digest(fixture: Fixture) -> tuple[str, int]:
    """``(sha256:<hex>, canonical bytes)`` exactly as the engine computes them."""
    digest, size = fixture_hash(fixture)
    return str(digest), int(size)


def strip_transaction_control(sql: str) -> str:
    """Drop whole-line ``BEGIN;``/``COMMIT;`` of a rendered load script.

    ``bugclone_datastores`` renders self-contained transactional scripts, while the runner wraps
    every load in its own single transaction and refuses transaction control (contract gap,
    requested from both packages). Only complete statement lines are removed.
    """
    return "\n".join(line for line in sql.splitlines() if not _TX_LINE.match(line)) + "\n"


def render_fixture_sql(schema: DatasetSchema, fixture: Fixture) -> str:
    """Plain SQL that loads ``fixture`` (validated by the datastore adapter; values never logged)."""
    adapter = get_datastore_adapter(schema.engine)
    groups = [list(group) for group in dependency_groups(schema)]
    return strip_transaction_control(adapter.render_fixture(schema, fixture, groups))


def restrict_to_schema(fixture: Fixture, schema: DatasetSchema) -> Fixture:
    """Keep the tables the live schema knows (reference data may carry extra tables)."""
    names = {t.name for t in schema.tables}
    return Fixture(tables={name: rows for name, rows in fixture.tables.items() if name in names})


def _singular(word: str) -> str:
    if word.endswith("ies") and len(word) > 3:
        return word[:-3] + "y"
    if word.endswith(("ses", "xes")) and len(word) > 3:
        return word[:-2]
    if word.endswith("s") and not word.endswith("ss") and len(word) > 1:
        return word[:-1]
    return word


def _same_value(a: Any, b: Any) -> bool:
    if isinstance(a, bool) or isinstance(b, bool):
        return a is b
    if isinstance(a, int | str) and isinstance(b, int | str):
        return str(a) == str(b)
    return False


def _key_variable_names(table_name: str) -> set[str]:
    """Oracle variable names that name a row of ``table_name`` by its key: ``id``, ``<table>_id`` or
    ``<singular table>_id``, also for the last word of a snake_case table name."""
    base = table_name.split(".")[-1].lower()
    names = {"id"}
    for word in {base, base.rsplit("_", 1)[-1]}:
        names |= {f"{word}_id", f"{_singular(word)}_id", f"{_singular(word)}id"}
    return names


_INTEGER_KINDS = {ColumnKind.SMALLINT, ColumnKind.INTEGER, ColumnKind.BIGINT}


def named_key_value(schema: DatasetSchema, table_name: str, variables: Mapping[str, Any]) -> Any | None:
    """The single-column key value of ``table_name`` that the oracle variables name (``order_id = 1042``
    -> 1042 for ``public.orders``), converted to an integer for integer keys. ``None`` when the table has
    no single-column key, no variable names it, or the variables name several different rows."""
    try:
        table = schema.table(table_name)
    except KeyError:
        return None
    if len(table.primary_key) != 1:
        return None
    names = _key_variable_names(table_name)
    values = [v for k, v in variables.items() if k.lower() in names]
    if not values or any(isinstance(v, bool) or not isinstance(v, int | str) for v in values):
        return None
    if len({str(v) for v in values}) != 1:
        return None
    value = values[0]
    column = next((c for c in table.columns if c.name == table.primary_key[0]), None)
    if column is not None and column.type.kind in _INTEGER_KINDS and isinstance(value, str):
        text = value.strip()
        if not text.lstrip("-").isdigit():
            return None
        value = int(text)
    return value


def rekey_row(schema: DatasetSchema, fixture: Fixture, table_name: str, old: Any, new: Any) -> Fixture | None:
    """A copy of ``fixture`` where the row of ``table_name`` keyed ``old`` is keyed ``new``, with every
    single-column foreign key value that referenced it updated. Used on *generated* rows only, so that a
    synthesized witness is the row the oracle exercises. ``None`` when the table has no single-column
    key, no row has ``old``, another row already has ``new`` or a composite foreign key references it."""
    try:
        table = schema.table(table_name)
    except KeyError:
        return None
    if len(table.primary_key) != 1:
        return None
    pk = table.primary_key[0]
    rows = fixture.tables.get(table_name, [])
    if not any(_same_value(r.get(pk), old) for r in rows) or any(_same_value(r.get(pk), new) for r in rows):
        return None
    referencing: list[tuple[str, str]] = []
    for other in schema.tables:
        for fk in other.foreign_keys:
            if fk.ref_table != table_name or pk not in fk.ref_columns:
                continue
            if len(fk.columns) != 1 or fk.ref_columns != [pk]:
                return None
            referencing.append((other.name, fk.columns[0]))
    tables = {name: [dict(r) for r in table_rows] for name, table_rows in fixture.tables.items()}
    for row in tables[table_name]:
        if _same_value(row.get(pk), old):
            row[pk] = new
    for name, column in referencing:
        for row in tables.get(name, []):
            if _same_value(row.get(column), old):
                row[column] = new
    return Fixture(tables=tables)


def pin_witness(predicate: ScopedPredicate, key_column: str, value: Any) -> ScopedPredicate:
    """``predicate`` required on the scope row whose key is ``value`` (``id = 1042 AND <trigger>``)."""
    assert predicate.scope_table is not None
    doc = predicate.model_dump(mode="json")
    pin = {
        "kind": "cmp",
        "left": {"kind": "col", "table": predicate.scope_table, "column": key_column},
        "op": "eq",
        "right": {"kind": "lit", "value": value},
    }
    doc["id"] = f"pin-{predicate.id}"[:64]
    doc["predicate"] = {"kind": "and", "args": [pin, doc["predicate"]]}
    return ScopedPredicate.model_validate(doc)


def derive_roots(
    schema: DatasetSchema, fixture: Fixture, root_tables: Iterable[str], variables: Mapping[str, Any]
) -> list[RowRef]:
    """Rows named by the oracle: a root table's single-column key equal to a variable whose name is
    ``id``, ``<table>_id`` or ``<singular table>_id`` (``order_id = 1042`` -> ``public.orders#1042``), also
    for the last word of a snake_case table name (``order_id = 3015`` -> ``public.sales_orders#3015``)."""
    roots: list[RowRef] = []
    for table_name in root_tables:
        try:
            table = schema.table(table_name)
        except KeyError:
            continue
        if len(table.primary_key) != 1:
            continue
        pk = table.primary_key[0]
        names = _key_variable_names(table_name)
        wanted = [v for k, v in variables.items() if k.lower() in names]
        for row in fixture.tables.get(table_name, []):
            if any(_same_value(row.get(pk), value) for value in wanted):
                ref = RowRef(table=table_name, key=[row.get(pk)])
                if ref not in roots:
                    roots.append(ref)
    return roots


def token_accounts(auth: Any) -> list[str]:
    """Accounts the evaluator mints bearer tokens for after every fixture load (a runner
    ``AuthDeclaration``). Empty when it issues no tokens or accepts every valid account."""
    if auth is None or not getattr(auth, "issues_tokens", False):
        return []
    return [str(a) for a in getattr(auth, "accounts", None) or []]


def account_roots(schema: DatasetSchema, fixture: Fixture, account_ids: Iterable[str]) -> list[RowRef]:
    """Rows whose single-column text primary key is one of ``account_ids`` (``public.accounts#operator-01``)."""
    wanted = {str(a) for a in account_ids}
    roots: list[RowRef] = []
    if not wanted:
        return roots
    for table in schema.tables:
        if len(table.primary_key) != 1:
            continue
        pk = table.primary_key[0]
        for row in fixture.tables.get(table.name, []):
            value = row.get(pk)
            if isinstance(value, str) and value in wanted:
                ref = RowRef(table=table.name, key=[value])
                if ref not in roots:
                    roots.append(ref)
    return roots


def reduction_roots(
    schema: DatasetSchema,
    fixture: Fixture,
    root_tables: Iterable[str],
    variables: Mapping[str, Any],
    accounts: Iterable[str] = (),
) -> list[RowRef]:
    """Rows a reduction never removes (FR-29): the rows named by the oracle (:func:`derive_roots`) and,
    when there are any, the rows of the synthetic accounts the evaluator mints tokens for.

    The token-issue command runs after every fixture load and refuses a dataset without those
    accounts (``auth:refused``: the candidate is no loadable test state), so no candidate without them
    can ever reproduce. Leaving them removable made the closure-first candidate invalid and the search
    start from the whole reference (warehouse-crm: 942 rows, candidate budget exhausted at ~200)."""
    roots = derive_roots(schema, fixture, root_tables, variables)
    if not roots:
        return roots
    for ref in account_roots(schema, fixture, accounts):
        if ref not in roots:
            roots.append(ref)
    return roots


def child_foreign_keys(schema: DatasetSchema, tables: Iterable[str]) -> list[str]:
    """FK names whose parent is one of ``tables`` (children kept by the closure-first candidate)."""
    wanted = set(tables)
    names: list[str] = []
    for table in schema.tables:
        for fk in table.foreign_keys:
            if fk.ref_table in wanted and fk.name not in names:
                names.append(fk.name)
    return names


def _value_key(values: Iterable[Any]) -> tuple[str, ...]:
    return tuple("\x00null" if v is None else f"{type(v).__name__ == 'bool'}:{v}" for v in values)


def referenced_rows(schema: DatasetSchema, fixture: Fixture) -> set[tuple[str, int]]:
    """``(table, row index)`` of every row that another row of ``fixture`` references by a FK."""
    targets: dict[tuple[str, tuple[str, ...]], set[tuple[str, ...]]] = {}
    for table in schema.tables:
        for fk in table.foreign_keys:
            keys = targets.setdefault((fk.ref_table, tuple(fk.ref_columns)), set())
            for row in fixture.tables.get(table.name, []):
                values = [row.get(c) for c in fk.columns]
                if all(v is not None for v in values):
                    keys.add(_value_key(values))
    found: set[tuple[str, int]] = set()
    for (ref_table, ref_columns), keys in targets.items():
        for index, row in enumerate(fixture.tables.get(ref_table, [])):
            if _value_key(row.get(c) for c in ref_columns) in keys:
                found.add((ref_table, index))
    return found


def negative_control_bases(schema: DatasetSchema, fixture: Fixture, *, limit: int = 24) -> list[Fixture]:
    """Starting points for a negative-control search, closest to the failing data first.

    The minimal fixture itself, then the fixture without one unreferenced (leaf) row, then without
    all leaf rows of one table. Removing only unreferenced rows keeps every foreign key satisfied.
    Whether a base actually negates the trigger is decided by the engine's predicate evaluator."""
    bases = [fixture]
    referenced = referenced_rows(schema, fixture)
    leaves: dict[str, list[int]] = {}
    for table_name in sorted(fixture.tables):
        rows = fixture.tables[table_name]
        leaves[table_name] = [i for i in range(len(rows)) if (table_name, i) not in referenced]

    def without(drop: dict[str, set[int]]) -> Fixture:
        tables = {
            name: [row for i, row in enumerate(rows) if i not in drop.get(name, set())]
            for name, rows in fixture.tables.items()
        }
        return Fixture(tables={name: rows for name, rows in tables.items() if rows})

    for table_name, indexes in leaves.items():
        for index in indexes:
            if len(bases) >= limit:
                return bases
            bases.append(without({table_name: {index}}))
    for table_name, indexes in leaves.items():
        if len(indexes) > 1 and len(bases) < limit:
            bases.append(without({table_name: set(indexes)}))
    return bases


def witness_ids(predicates: Iterable[ScopedPredicate]) -> tuple[list[str], list[str]]:
    """``(witnesses, rules)``: predicates that need *some* row (``exists``, negated ``forall``) and
    those that must hold for every row. A negative control makes every witness false."""
    witnesses: list[str] = []
    rules: list[str] = []
    for p in predicates:
        needs_some = (p.quantifier == "exists") != p.negate
        (witnesses if needs_some else rules).append(p.id)
    return witnesses, rules


#: Child rows a counted witness may ask for: a planning hint, not a cap on the generated rows.
MAX_COUNT_TARGET = 50


def _counted_rows(cmp: CmpPred) -> tuple[str, int] | None:
    """``(child table, rows)`` that ``count(child) op n`` needs on one scope row, or None."""
    left, right, op = cmp.left, cmp.right, cmp.op
    if isinstance(right, AggExpr) and isinstance(left, LitExpr):
        left, right = right, left
        op = {"lt": "gt", "le": "ge", "gt": "lt", "ge": "le"}.get(op, op)
    if not (isinstance(left, AggExpr) and left.fn == "count" and isinstance(right, LitExpr)):
        return None
    value = right.value
    if isinstance(value, bool) or not isinstance(value, int | str):
        return None
    try:
        n = int(value)
    except ValueError:
        return None
    needed = {"gt": n + 1, "ge": n, "eq": n}.get(op)
    if needed is None or needed < 2:
        return None
    return left.table, min(needed, MAX_COUNT_TARGET)


def count_targets(predicates: Iterable[ScopedPredicate]) -> list[TableTarget]:
    """Row targets for witnesses that count child rows (``count(payments) > 1``).

    The targeted generator plans one child per parent and does not add children for such a
    count on its own; a row target makes the planned children (all on the single scope row of a
    fresh dataset) satisfy it. Only conjunctive positions of witnesses (``exists``, not negated)
    ask for rows: a count under ``or``/``not`` or in a rule needs no particular row count.
    """
    needed: dict[str, int] = {}

    def walk(pred: Any) -> None:
        if isinstance(pred, BoolPred):
            if pred.kind == "and":
                for arg in pred.args:
                    walk(arg)
        elif isinstance(pred, CmpPred):
            counted = _counted_rows(pred)
            if counted is not None:
                table, rows = counted
                needed[table] = max(needed.get(table, 0), rows)

    for p in predicates:
        if p.quantifier == "exists" and not p.negate:
            walk(p.predicate)
    return [TableTarget(table=table, min_rows=rows) for table, rows in sorted(needed.items())]


def sensitive_columns(schema: DatasetSchema, extra: Iterable[str] = ()) -> list[str]:
    cols = [f"{t.name}.{c.name}" for t in schema.tables for c in t.columns if c.sensitive]
    for item in extra:
        if item not in cols:
            cols.append(item)
    return cols


def sensitive_values(schema: DatasetSchema, fixture: Fixture, columns: Iterable[str]) -> list[str]:
    """Distinct string values of sensitive columns (fed to the leak gate, never logged)."""
    wanted: dict[str, set[str]] = {}
    for item in columns:
        table, _, column = item.rpartition(".")
        if table:
            wanted.setdefault(table, set()).add(column)
    values: set[str] = set()
    for table, cols in wanted.items():
        for row in fixture.tables.get(table, []):
            for col in cols:
                value = row.get(col)
                if isinstance(value, str) and len(value) >= 4:
                    values.add(value)
    return sorted(values)


@dataclass(frozen=True)
class ManifestReference:
    """``bugclone.app.yaml`` ``reference`` section: approved fictional data shipped with the source."""

    fixture: Fixture | None
    schema: DatasetSchema | None
    trigger: list[ScopedPredicate]
    seed: int | None
    schema_sql: str | None


def load_manifest_reference(app_dir: Path) -> ManifestReference:
    """Read the app manifest's reference dataset and schema file (paths confined to ``app_dir``)."""
    from bugclone_adapter_sdk.app_manifest import find_app_manifest, load_app_manifest

    try:
        manifest_path = find_app_manifest(app_dir)
    except (OSError, BugCloneError):
        manifest_path = None
    if manifest_path is None:
        return ManifestReference(None, None, [], None, None)
    try:
        manifest = load_app_manifest(manifest_path)
    except Exception as exc:  # AdapterLifecycleError and validation errors are typed by the SDK
        raise ValidationFailedError(
            "bugclone.app.yaml is invalid", details={"error": type(exc).__name__, "message": str(exc)[:300]}
        ) from None
    schema_sql = None
    if manifest.database is not None and manifest.database.schema_sql:
        schema_sql = read_confined_text(app_dir, manifest.database.schema_sql)
    ref = manifest.reference
    if ref is None:
        return ManifestReference(None, None, [], None, schema_sql)
    fixture = Fixture.model_validate_json(read_confined_text(app_dir, ref.fixture))
    schema = DatasetSchema.model_validate_json(read_confined_text(app_dir, ref.dataset_schema))
    trigger: list[ScopedPredicate] = []
    if ref.trigger:
        raw = json.loads(read_confined_text(app_dir, ref.trigger))
        items = raw if isinstance(raw, list) else [raw]
        trigger = [ScopedPredicate.model_validate(item) for item in items]
    return ManifestReference(fixture, schema, trigger, ref.seed, schema_sql)


MAX_TEXT_BYTES = 64 * 1024 * 1024


def read_confined_text(root: Path, relative: str, *, max_bytes: int = MAX_TEXT_BYTES) -> str:
    """Read ``root/relative`` refusing absolute paths, traversal, links and oversized files."""
    if not relative or relative.startswith(("/", "\\")) or "\\" in relative or re.match(r"^[A-Za-z]:", relative):
        raise ValidationFailedError("path must be relative to the application root")
    parts = [p for p in relative.split("/") if p not in ("", ".")]
    if not parts or ".." in parts:
        raise ValidationFailedError("path must stay inside the application root")
    base = root.resolve()
    target = base.joinpath(*parts)
    current = base
    for part in parts:
        current = current / part
        if current.is_symlink():
            raise ValidationFailedError("links are not followed inside the application source")
    resolved = target.resolve()
    if base not in resolved.parents:
        raise ValidationFailedError("path escapes the application root")
    if not resolved.is_file():
        raise ValidationFailedError("referenced file does not exist", details={"path": "/".join(parts)[:200]})
    if resolved.stat().st_size > max_bytes:
        raise ValidationFailedError("referenced file is too large", details={"path": "/".join(parts)[:200]})
    return resolved.read_text(encoding="utf-8")


def read_optional(root: Path, relative: str | None) -> str | None:
    if not relative:
        return None
    try:
        return read_confined_text(root, relative)
    except ValidationFailedError:
        return None


def load_openapi(app_dir: Path, relative: str | None) -> dict[str, Any] | None:
    text = read_optional(app_dir, relative)
    if text is None:
        return None
    try:
        if relative and relative.endswith((".yaml", ".yml")):
            import yaml

            data = yaml.safe_load(text)
        else:
            data = json.loads(text)
    except (ValueError, ImportError):
        return None
    return data if isinstance(data, dict) else None
