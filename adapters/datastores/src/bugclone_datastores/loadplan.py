# SPDX-License-Identifier: Apache-2.0
"""Dialect-independent fixture load planning.

Given a schema, a fixture and the engine's SCC ``load_order`` this decides, row by row, an insert
order that keeps every constraint enforced:

* groups are loaded parents-first (a group placed after one of its children is merged with it);
* inside a cyclic group rows are topologically sorted on their foreign-key edges;
* an edge that cannot be satisfied by order is resolved, in this preference, by
  1. a *deferrable* constraint (PostgreSQL ``DEFERRABLE``; every SQLite FK with ``defer_foreign_keys``),
  2. a *nullable break*: insert the foreign-key columns as NULL and ``UPDATE`` them once the group
     is loaded (needs a non-null primary/unique key on the child row),
  3. MySQL only: the group is loaded with ``foreign_key_checks = 0`` followed by explicit orphan
     verification inside the same transaction,
  otherwise :class:`~bugclone_datastores.errors.UnsupportedConstraintError` (FR-28).

Constraints are never disabled globally and never left unverified.
"""

from __future__ import annotations

import heapq
from collections.abc import Sequence
from dataclasses import dataclass, field
from typing import Literal

from bugclone_datastores.errors import FixtureValueError, UnsupportedConstraintError
from bugclone_datastores.graph import dependency_groups
from bugclone_domain.models.dataset import DatasetSchema, Fixture, FixtureValue, ForeignKey, Table

DeferralMode = Literal["per_constraint", "all", "none"]


@dataclass(frozen=True)
class PlannerCapabilities:
    deferral: DeferralMode
    self_row_reference_ok: bool
    fk_checks_toggle: bool


@dataclass
class PlannedRow:
    table: str
    index: int
    values: dict[str, FixtureValue]


@dataclass
class DeferredUpdate:
    table: str
    row: int
    key: dict[str, FixtureValue]
    values: dict[str, FixtureValue]
    constraints: list[str]


@dataclass
class GroupPlan:
    tables: list[str]
    rows: list[PlannedRow]
    updates: list[DeferredUpdate] = field(default_factory=list)
    relies_on_deferral: bool = False
    fk_checks_off: bool = False
    verify_fks: list[tuple[str, ForeignKey]] = field(default_factory=list)


@dataclass
class LoadPlan:
    groups: list[GroupPlan]
    skipped_generated: list[str]
    row_count: int

    @property
    def needs_deferral(self) -> bool:
        return any(g.relies_on_deferral for g in self.groups)

    @property
    def tables(self) -> list[str]:
        return [t for g in self.groups for t in g.tables]


def _norm(value: FixtureValue) -> tuple[str, str] | None:
    if value is None:
        return None
    if isinstance(value, bool):
        return ("b", "1" if value else "0")
    return ("v", str(value))


def _row_key_columns(table: Table, row: dict[str, FixtureValue], exclude: set[str]) -> list[str] | None:
    candidates: list[list[str]] = []
    if table.primary_key:
        candidates.append(list(table.primary_key))
    candidates.extend(list(u.columns) for u in table.uniques)
    for cols in candidates:
        if any(c in exclude for c in cols):
            continue
        if all(row.get(c) is not None for c in cols):
            return cols
    return None


def validate_fixture_shape(schema: DatasetSchema, fixture: Fixture) -> None:
    known = {t.name: {c.name for c in t.columns} for t in schema.tables}
    for table_name, rows in fixture.tables.items():
        columns = known.get(table_name)
        if columns is None:
            raise FixtureValueError(
                "fixture references a table that is not in the schema", table=table_name, kind="unknown_table"
            )
        for idx, row in enumerate(rows):
            for col in row:
                if col not in columns:
                    raise FixtureValueError(
                        "fixture references an unknown column",
                        table=table_name,
                        column=col,
                        row=idx,
                        kind="unknown_column",
                    )


def effective_groups(schema: DatasetSchema, fixture: Fixture, load_order: Sequence[Sequence[str]]) -> list[list[str]]:
    """Restrict ``load_order`` to fixture tables and merge groups so no FK points to a later group."""
    present = set(fixture.tables)
    if load_order:
        seen: set[str] = set()
        groups: list[list[str]] = []
        for group in load_order:
            kept = []
            for name in group:
                if name in seen:
                    raise FixtureValueError("load_order lists a table twice", table=name, kind="invalid_load_order")
                seen.add(name)
                if name in present:
                    kept.append(name)
            if kept:
                groups.append(kept)
        missing = sorted(present - seen)
        if missing:
            raise FixtureValueError(
                "load_order does not cover every fixture table",
                table=missing[0],
                kind="invalid_load_order",
                extra={"missing": missing},
            )
    else:
        groups = dependency_groups(schema, present)
    changed = True
    while changed:
        changed = False
        index = {name: gi for gi, group in enumerate(groups) for name in group}
        for table_name in index:
            for fk in schema.table(table_name).foreign_keys:
                if fk.ref_table not in index:
                    continue
                child_gi, parent_gi = index[table_name], index[fk.ref_table]
                if parent_gi > child_gi:
                    merged = [name for g in groups[child_gi : parent_gi + 1] for name in g]
                    groups = [*groups[:child_gi], merged, *groups[parent_gi + 1 :]]
                    changed = True
                    break
            if changed:
                break
    return groups


@dataclass
class _Edge:
    child: int
    parent: int
    fk: ForeignKey
    kind: Literal["deferrable", "breakable", "hard"]


def plan_load(
    schema: DatasetSchema,
    fixture: Fixture,
    load_order: Sequence[Sequence[str]],
    caps: PlannerCapabilities,
) -> LoadPlan:
    validate_fixture_shape(schema, fixture)
    skipped: list[str] = []
    generated = {t.name: {c.name for c in t.columns if c.generated} for t in schema.tables}
    for table_name, rows in fixture.tables.items():
        gen = generated.get(table_name, set())
        hits = sorted({c for row in rows for c in row if c in gen})
        skipped.extend(f"{table_name}.{c}" for c in hits)
    groups = [
        _plan_group(schema, fixture, group, caps, generated) for group in effective_groups(schema, fixture, load_order)
    ]
    return LoadPlan(groups=groups, skipped_generated=skipped, row_count=fixture.row_count())


def _plan_group(
    schema: DatasetSchema,
    fixture: Fixture,
    group: list[str],
    caps: PlannerCapabilities,
    generated: dict[str, set[str]],
) -> GroupPlan:
    def values_of(table_name: str, row: dict[str, FixtureValue]) -> dict[str, FixtureValue]:
        gen = generated.get(table_name, set())
        return {k: v for k, v in row.items() if k not in gen}

    nodes: list[PlannedRow] = []
    for table_name in group:
        for idx, row in enumerate(fixture.tables.get(table_name, [])):
            nodes.append(PlannedRow(table=table_name, index=idx, values=values_of(table_name, row)))
    group_set = set(group)
    internal_fks = [
        (table_name, fk)
        for table_name in group
        for fk in schema.table(table_name).foreign_keys
        if fk.ref_table in group_set
    ]
    if not internal_fks:
        return GroupPlan(tables=list(group), rows=nodes)

    tables = {name: schema.table(name) for name in group}
    nullable = {name: {c.name for c in tables[name].columns if c.nullable} for name in group}
    key_index: dict[tuple[str, tuple[str, ...]], dict[tuple[object, ...], int]] = {}

    def lookup(table_name: str, columns: tuple[str, ...], key: tuple[object, ...]) -> int | None:
        idx_key = (table_name, columns)
        index = key_index.get(idx_key)
        if index is None:
            index = {}
            for node_id, node in enumerate(nodes):
                if node.table != table_name:
                    continue
                normalized = tuple(_norm(node.values.get(c)) for c in columns)
                if any(v is None for v in normalized):
                    continue
                index.setdefault(normalized, node_id)
            key_index[idx_key] = index
        return index.get(key)

    edges: list[_Edge] = []
    for node_id, node in enumerate(nodes):
        table = tables[node.table]
        for fk in table.foreign_keys:
            if fk.ref_table not in group_set:
                continue
            normalized = tuple(_norm(node.values.get(c)) for c in fk.columns)
            if any(v is None for v in normalized):
                continue
            parent = lookup(fk.ref_table, tuple(fk.ref_columns), normalized)
            if parent is None:
                continue
            if parent == node_id and caps.self_row_reference_ok:
                continue
            deferrable = caps.deferral == "all" or (caps.deferral == "per_constraint" and fk.deferrable)
            if deferrable:
                kind: Literal["deferrable", "breakable", "hard"] = "deferrable"
            elif all(c in nullable[node.table] for c in fk.columns) and _row_key_columns(
                table, node.values, set(fk.columns)
            ):
                kind = "breakable"
            else:
                kind = "hard"
            edges.append(_Edge(child=node_id, parent=parent, fk=fk, kind=kind))

    count = len(nodes)
    indeg = [0] * count
    hard_indeg = [0] * count
    outgoing: list[list[_Edge]] = [[] for _ in range(count)]
    incoming: list[list[_Edge]] = [[] for _ in range(count)]
    for edge in edges:
        indeg[edge.child] += 1
        if edge.kind == "hard":
            hard_indeg[edge.child] += 1
        outgoing[edge.parent].append(edge)
        incoming[edge.child].append(edge)
    ready = [i for i in range(count) if indeg[i] == 0]
    soft_ready = [i for i in range(count) if hard_indeg[i] == 0]
    heapq.heapify(ready)
    heapq.heapify(soft_ready)
    placed = [False] * count
    order: list[int] = []
    violated: list[_Edge] = []
    while len(order) < count:
        node_id: int | None = None
        while ready:
            cand = heapq.heappop(ready)
            if not placed[cand]:
                node_id = cand
                break
        if node_id is None:
            while soft_ready:
                cand = heapq.heappop(soft_ready)
                if not placed[cand]:
                    node_id = cand
                    break
        if node_id is None:
            return _hard_cycle(schema, group, nodes, order, placed, edges, caps)
        placed[node_id] = True
        order.append(node_id)
        violated.extend(e for e in incoming[node_id] if not placed[e.parent] or e.parent == node_id)
        for edge in outgoing[node_id]:
            child = edge.child
            if placed[child]:
                continue
            indeg[child] -= 1
            if edge.kind == "hard":
                hard_indeg[child] -= 1
                if hard_indeg[child] == 0:
                    heapq.heappush(soft_ready, child)
            if indeg[child] == 0:
                heapq.heappush(ready, child)

    plan = GroupPlan(tables=list(group), rows=[])
    updates: dict[int, DeferredUpdate] = {}
    for edge in violated:
        if edge.kind == "deferrable":
            plan.relies_on_deferral = True
            continue
        if edge.kind == "hard":  # pragma: no cover - hard edges are never violated by construction
            raise UnsupportedConstraintError("internal planner error: hard edge violated")
        node = nodes[edge.child]
        table = tables[node.table]
        upd = updates.get(edge.child)
        nulled = set(edge.fk.columns) | (set(upd.values) if upd else set())
        key_cols = _row_key_columns(table, node.values, nulled)
        if key_cols is None:
            raise UnsupportedConstraintError(
                "cycle cannot be broken: no stable row key outside the deferred foreign-key columns",
                details={"tables": list(group), "constraint": edge.fk.name},
            )
        if upd is None:
            upd = DeferredUpdate(table=node.table, row=node.index, key={}, values={}, constraints=[])
            updates[edge.child] = upd
        upd.key = {c: node.values[c] for c in key_cols}
        for col in edge.fk.columns:
            upd.values[col] = node.values.get(col)
        upd.constraints.append(edge.fk.name)
    for node_id in order:
        node = nodes[node_id]
        upd = updates.get(node_id)
        if upd is None:
            plan.rows.append(node)
        else:
            values = dict(node.values)
            for col in upd.values:
                values[col] = None
            plan.rows.append(PlannedRow(table=node.table, index=node.index, values=values))
    plan.updates = [updates[i] for i in order if i in updates]
    return plan


def _hard_cycle(
    schema: DatasetSchema,
    group: list[str],
    nodes: list[PlannedRow],
    order: list[int],
    placed: list[bool],
    edges: list[_Edge],
    caps: PlannerCapabilities,
) -> GroupPlan:
    stuck = {i for i, done in enumerate(placed) if not done}
    involved = sorted({e.fk.name for e in edges if e.kind == "hard" and e.child in stuck and e.parent in stuck})
    if not caps.fk_checks_toggle:
        raise UnsupportedConstraintError(
            "non-deferrable foreign-key cycle cannot be loaded in any allowed order",
            details={"tables": list(group), "constraints": involved},
        )
    full_order = order + sorted(stuck)
    verify = [(name, fk) for name in group for fk in schema.table(name).foreign_keys]
    return GroupPlan(
        tables=list(group),
        rows=[nodes[i] for i in full_order],
        fk_checks_off=True,
        verify_fks=verify,
    )
