# SPDX-License-Identifier: Apache-2.0
"""Pure-Python reference implementation of the engine's graph operations.

Used only as the NFR-11 performance baseline and as an independent oracle in property tests
that cross-check the Rust engine. It mirrors the engine's semantics for:

* ``scc``: Tarjan SCC over child -> parent table edges, canonical component order (sorted by the
  smallest table name, tables inside a component in internal load order), Kahn load order of the
  condensation (ties by smallest table name) and cycle classification (deferrable / loadable).
* ``validate``: unknown tables/columns, primary-key NULL/duplicates, NOT NULL (absent cells count
  only without a default), column types for the canonical JSON encodings, unique constraints,
  foreign-key orphans and cycle loadability. CHECK predicates are **not** evaluated here (they are
  listed in ``unsupported``); the cross-check compares structural violations only.
* ``closure``: parents always, children only through ``include_children_via``.
* ``reduce_first_candidate`` / ``reduce_first_step_dict``: the first ``reduce.next_candidate``
  answer (the upward closure of the roots as candidate, every row as best).
* ``fixture_hash``: canonical JSON content hash, identical to ``bugclone_domain.canonical``.

Functions take the JSON form (plain ``dict``) of the domain models so that the baseline measures
graph work rather than model construction; typed wrappers accept the Pydantic models.
"""

from __future__ import annotations

import datetime as dt
import json
import re
import uuid
from collections.abc import Callable, Hashable, Iterable, Sequence
from decimal import Decimal, InvalidOperation
from typing import Any

from bugclone_domain.canonical import canonical_json, content_hash
from bugclone_domain.models.dataset import DatasetSchema, Fixture, RowRef
from bugclone_domain.models.engine import GraphClosureResult, GraphSccResult, GraphValidateResult

__all__ = [
    "ReferenceSchemaError",
    "closure",
    "closure_dict",
    "fixture_hash",
    "reduce_first_candidate",
    "reduce_first_candidate_dict",
    "reduce_first_step_dict",
    "scc",
    "scc_dict",
    "validate",
    "validate_dict",
]

FIXTURE_SCHEMA = "bugclone.fixture.v1"
_INTEGER = {"smallint", "integer", "bigint"}
_DECIMAL = {"numeric", "real", "double"}
_TEXT = {"text", "varchar", "char"}
_INT_RANGES = {"smallint": (-(2**15), 2**15 - 1), "integer": (-(2**31), 2**31 - 1), "bigint": (-(2**63), 2**63 - 1)}
_SPECIAL_FLOATS = {"nan", "infinity", "+infinity", "-infinity", "inf", "+inf", "-inf"}
_PLAIN_INT = re.compile(r"[+-]?[0-9]+")
_HEX24 = re.compile(r"[0-9a-fA-F]{24}")


class ReferenceSchemaError(ValueError):
    """Structurally inconsistent schema or request (the engine answers ``SCHEMA_MISMATCH``)."""


# ---------------------------------------------------------------------------------- hashing


def fixture_hash(fixture: Fixture | dict[str, Any]) -> tuple[str, int]:
    """``(sha256:<hex>, canonical byte length)`` of a fixture."""
    if isinstance(fixture, Fixture):
        text = canonical_json(fixture)
        return content_hash(fixture), len(text.encode("utf-8"))
    body = {"schema_version": fixture.get("schema_version", FIXTURE_SCHEMA), "tables": fixture.get("tables", {})}
    text = canonical_json(body)
    return content_hash(body), len(text.encode("utf-8"))


# ---------------------------------------------------------------------------------- schema index


class _Fk:
    __slots__ = ("cols", "deferrable", "id", "name", "nullable", "ref_cols", "ref_table", "table")

    def __init__(
        self,
        fid: int,
        name: str,
        table: int,
        cols: list[int],
        ref_table: int,
        ref_cols: list[int],
        deferrable: bool,
        nullable: bool,
    ) -> None:
        self.id = fid
        self.name = name
        self.table = table
        self.cols = cols
        self.ref_table = ref_table
        self.ref_cols = ref_cols
        self.deferrable = deferrable
        self.nullable = nullable

    @property
    def is_self(self) -> bool:
        return self.table == self.ref_table


class _Index:
    def __init__(self, schema: dict[str, Any]) -> None:
        self.schema = schema
        self.tables: list[dict[str, Any]] = list(schema.get("tables", []))
        self.names: list[str] = [t["name"] for t in self.tables]
        self.by_name: dict[str, int] = {}
        self.col_index: list[dict[str, int]] = []
        self.kinds: list[list[str]] = []
        self.pk: list[list[int]] = []
        self.uniques: list[list[tuple[str, list[int]]]] = []
        self.not_null: list[list[bool]] = []
        for ti, t in enumerate(self.tables):
            if t["name"] in self.by_name:
                raise ReferenceSchemaError(f"duplicate table {t['name']}")
            self.by_name[t["name"]] = ti
            ci: dict[str, int] = {}
            for i, c in enumerate(t.get("columns", [])):
                if c["name"] in ci:
                    raise ReferenceSchemaError(f"duplicate column {t['name']}.{c['name']}")
                ci[c["name"]] = i
            self.col_index.append(ci)
            self.kinds.append([c["type"]["kind"] for c in t.get("columns", [])])
            pk = self._resolve(ti, t.get("primary_key", []), "primary key")
            self.pk.append(pk)
            self.uniques.append([(u["name"], self._resolve(ti, u["columns"], "unique")) for u in t.get("uniques", [])])
            nn = [not c.get("nullable", True) for c in t.get("columns", [])]
            for c in pk:
                nn[c] = True
            self.not_null.append(nn)
        self.fks: list[_Fk] = []
        self.out_fks: list[list[int]] = [[] for _ in self.tables]
        for ti, t in enumerate(self.tables):
            seen: set[str] = set()
            for fk in t.get("foreign_keys", []):
                if fk["name"] in seen:
                    raise ReferenceSchemaError(f"duplicate foreign key {fk['name']}")
                seen.add(fk["name"])
                rt = self.by_name.get(fk["ref_table"])
                if rt is None:
                    raise ReferenceSchemaError(f"foreign key {fk['name']} references an unknown table")
                if len(fk["columns"]) != len(fk["ref_columns"]):
                    raise ReferenceSchemaError(f"foreign key {fk['name']} has mismatched column counts")
                cols = [self._col(ti, c) for c in fk["columns"]]
                ref_cols = [self._col(rt, c) for c in fk["ref_columns"]]
                nullable = any(not self.not_null[ti][c] for c in cols)
                f = _Fk(len(self.fks), fk["name"], ti, cols, rt, ref_cols, bool(fk.get("deferrable", False)), nullable)
                self.fks.append(f)
                self.out_fks[ti].append(f.id)

    def _col(self, t: int, name: str) -> int:
        try:
            return self.col_index[t][name]
        except KeyError:
            raise ReferenceSchemaError(f"unknown column {self.names[t]}.{name}") from None

    def _resolve(self, t: int, cols: Sequence[str], what: str) -> list[int]:
        out = [self._col(t, c) for c in cols]
        if len(set(out)) != len(out):
            raise ReferenceSchemaError(f"{what} of {self.names[t]} repeats a column")
        return out


# ---------------------------------------------------------------------------------- scc


def _tarjan(n: int, adj: list[list[int]]) -> list[list[int]]:
    index = [-1] * n
    low = [0] * n
    on_stack = [False] * n
    stack: list[int] = []
    comps: list[list[int]] = []
    counter = 0
    for root in range(n):
        if index[root] != -1:
            continue
        frames: list[list[int]] = [[root, 0]]
        index[root] = low[root] = counter
        counter += 1
        stack.append(root)
        on_stack[root] = True
        while frames:
            frame = frames[-1]
            v, pos = frame
            if pos < len(adj[v]):
                frame[1] += 1
                w = adj[v][pos]
                if index[w] == -1:
                    index[w] = low[w] = counter
                    counter += 1
                    stack.append(w)
                    on_stack[w] = True
                    frames.append([w, 0])
                elif on_stack[w]:
                    low[v] = min(low[v], index[w])
            else:
                frames.pop()
                if frames:
                    parent = frames[-1][0]
                    low[parent] = min(low[parent], low[v])
                if low[v] == index[v]:
                    comp = []
                    while True:
                        w = stack.pop()
                        on_stack[w] = False
                        comp.append(w)
                        if w == v:
                            break
                    comps.append(comp)
    return comps


def _kahn(nodes: list[int], edges: Iterable[tuple[int, int]], key: Any) -> tuple[list[int], bool]:
    import heapq

    pos = {n: i for i, n in enumerate(nodes)}
    indeg = [0] * len(nodes)
    out: list[list[int]] = [[] for _ in nodes]
    for a, b in edges:
        pa, pb = pos.get(a), pos.get(b)
        if pa is not None and pb is not None and pa != pb:
            out[pa].append(pb)
            indeg[pb] += 1
    ready = [(key(nodes[i]), i) for i, d in enumerate(indeg) if d == 0]
    heapq.heapify(ready)
    order: list[int] = []
    done = [False] * len(nodes)
    while ready:
        _, i = heapq.heappop(ready)
        done[i] = True
        order.append(nodes[i])
        for j in out[i]:
            indeg[j] -= 1
            if indeg[j] == 0:
                heapq.heappush(ready, (key(nodes[j]), j))
    acyclic = len(order) == len(nodes)
    if not acyclic:
        order.extend(sorted((nodes[i] for i in range(len(nodes)) if not done[i]), key=key))
    return order, acyclic


class _Scc:
    def __init__(self, ix: _Index) -> None:
        n = len(ix.tables)
        adj: list[list[int]] = [[] for _ in range(n)]
        for f in ix.fks:
            adj[f.table].append(f.ref_table)
        name = ix.names.__getitem__
        comps = [sorted(c, key=name) for c in _tarjan(n, adj)]
        comps.sort(key=lambda c: name(c[0]))
        comp_of = [0] * n
        for ci, c in enumerate(comps):
            for t in c:
                comp_of[t] = ci
        nc = len(comps)
        cyclic = [len(c) > 1 for c in comps]
        deferrable = [True] * nc
        any_deferrable = [False] * nc
        hard: list[list[tuple[int, int]]] = [[] for _ in range(nc)]
        for f in ix.fks:
            a, b = comp_of[f.table], comp_of[f.ref_table]
            if a != b:
                continue
            if f.is_self:
                cyclic[a] = True
            if f.deferrable:
                any_deferrable[a] = True
            else:
                deferrable[a] = False
                if not f.nullable and not f.is_self:
                    hard[a].append((f.ref_table, f.table))
        loadable = [True] * nc
        pos_in_comp = [0] * n
        for ci in range(nc):
            order, acyclic = _kahn(comps[ci], hard[ci], name)
            comps[ci] = order
            for p, t in enumerate(order):
                pos_in_comp[t] = p
            if not acyclic:
                loadable[ci] = False
            if not cyclic[ci]:
                deferrable[ci] = False
        cedges = sorted(
            {(comp_of[f.ref_table], comp_of[f.table]) for f in ix.fks if comp_of[f.table] != comp_of[f.ref_table]}
        )
        order, _ = _kahn(list(range(nc)), cedges, lambda c: min(name(t) for t in comps[c]))
        self.ix = ix
        self.comps = comps
        self.comp_of = comp_of
        self.order = order
        self.cyclic = cyclic
        self.deferrable = deferrable
        self.loadable = loadable
        self.deferred = [cyclic[c] and loadable[c] and any_deferrable[c] for c in range(nc)]
        self.pos_in_comp = pos_in_comp

    def names(self, c: int) -> list[str]:
        return [self.ix.names[t] for t in self.comps[c]]

    def is_back_edge(self, f: _Fk) -> bool:
        return (
            not f.deferrable
            and not f.is_self
            and self.comp_of[f.table] == self.comp_of[f.ref_table]
            and self.pos_in_comp[f.ref_table] > self.pos_in_comp[f.table]
        )

    def result(self) -> dict[str, Any]:
        return {
            "components": [self.names(c) for c in range(len(self.comps))],
            "order": list(self.order),
            "cycles": [
                {"tables": self.names(c), "deferrable": self.deferrable[c], "loadable": self.loadable[c]}
                for c in range(len(self.comps))
                if self.cyclic[c]
            ],
        }


def scc_dict(schema: dict[str, Any]) -> dict[str, Any]:
    """``graph.scc`` on the JSON form of a schema."""
    return _Scc(_Index(schema)).result()


def scc(schema: DatasetSchema) -> GraphSccResult:
    return GraphSccResult.model_validate(scc_dict(_schema_json(schema)))


# ---------------------------------------------------------------------------------- data


def _atom(kind: str, v: Any) -> Hashable | None:
    if v is None:
        return None
    if isinstance(v, bool):
        return ("b", v)
    if isinstance(v, int):
        return ("n", v)
    if isinstance(v, str):
        if kind in _INTEGER:
            if _PLAIN_INT.fullmatch(v):
                return ("n", int(v))
            return ("s", v)
        if kind in _DECIMAL:
            try:
                d = Decimal(v.strip())
            except InvalidOperation:
                return ("s", v)
            if d.is_finite():
                return ("n", d)
            return ("s", v)
        if kind == "uuid":
            try:
                return ("s", str(uuid.UUID(v.strip())))
            except ValueError:
                return ("s", v)
        return ("s", v)
    return ("s", json.dumps(v, sort_keys=True))


class _Data:
    """Fixture resolved against the schema: rows as lists of cells in column order."""

    MISSING: Any = object()

    def __init__(self, ix: _Index, fixture: dict[str, Any]) -> None:
        self.ix = ix
        self.unknown_tables: list[str] = []
        self.unknown_columns: list[tuple[int, int, str]] = []
        self.rows: list[list[list[Any]]] = [[] for _ in ix.tables]
        self.source: list[list[dict[str, Any]]] = [[] for _ in ix.tables]
        tables = fixture.get("tables", {})
        for name in sorted(tables):
            t = ix.by_name.get(name)
            if t is None:
                self.unknown_tables.append(name)
                continue
            ci = ix.col_index[t]
            ncols = len(ci)
            out = []
            for r, row in enumerate(tables[name]):
                cells = [self.MISSING] * ncols
                for col, v in row.items():
                    i = ci.get(col)
                    if i is None:
                        self.unknown_columns.append((t, r, col))
                    else:
                        cells[i] = v
                out.append(cells)
            self.rows[t] = out
            self.source[t] = tables[name]

    def value(self, t: int, r: int, c: int) -> Any:
        v = self.rows[t][r][c]
        return None if v is self.MISSING else v

    def key(self, t: int, r: int, cols: list[int], kind_t: int, kind_cols: list[int]) -> tuple[Hashable, ...] | None:
        row = self.rows[t][r]
        kinds = self.ix.kinds[kind_t]
        out = []
        for c, kc in zip(cols, kind_cols, strict=True):
            v = row[c]
            if v is None or v is self.MISSING:
                return None
            out.append(_atom(kinds[kc], v))
        return tuple(out)

    def row_key(self, t: int, r: int) -> list[Any]:
        cols = self.ix.pk[t] or list(range(len(self.ix.col_index[t])))
        return [self.value(t, r, c) for c in cols]

    def index(self, t: int, cols: list[int]) -> dict[tuple[Hashable, ...], list[int]]:
        out: dict[tuple[Hashable, ...], list[int]] = {}
        for r in range(len(self.rows[t])):
            k = self.key(t, r, cols, t, cols)
            if k is not None:
                out.setdefault(k, []).append(r)
        return out


# ---------------------------------------------------------------------------------- types


def _decimal(text: str) -> Decimal | None:
    try:
        d = Decimal(text.strip())
    except InvalidOperation:
        return None
    return d if d.is_finite() else None


def _int_digits(d: Decimal) -> int:
    i = abs(int(d))
    return 0 if i == 0 else len(str(i))


def _date_ok(s: str) -> bool:
    if s.strip().lower() in {"infinity", "-infinity", "+infinity"}:
        return True
    try:
        dt.date.fromisoformat(s.strip())
    except ValueError:
        return False
    return True


def _timestamp_ok(s: str) -> bool:
    text = s.strip()
    if text.lower() in {"infinity", "-infinity", "+infinity"}:
        return True
    try:
        dt.datetime.fromisoformat(text.replace(" ", "T", 1))
    except ValueError:
        return False
    return True


def _time_ok(s: str) -> bool:
    try:
        dt.time.fromisoformat(s.strip())
    except ValueError:
        return False
    return True


def _interval_ok(s: str) -> bool:
    return bool(s.strip())


def _type_error(col_type: dict[str, Any], v: Any) -> str | None:
    """Message when a non-null value does not fit the column type (never echoes the value)."""
    kind = col_type["kind"]
    if kind == "other":
        return None
    if kind in _INTEGER:
        if isinstance(v, int) and not isinstance(v, bool):
            lo, hi = _INT_RANGES[kind]
            return None if lo <= v <= hi else f"integer out of range for {kind}"
        return f"expected a JSON integer for {kind} column"
    if kind in _DECIMAL:
        if isinstance(v, int) and not isinstance(v, bool):
            d: Decimal | None = Decimal(v)
        elif isinstance(v, str):
            d = _decimal(v)
            if d is None:
                return None if v.strip().lower() in _SPECIAL_FLOATS else "string is not a decimal number"
        else:
            return f"expected an integer or a decimal string for {kind} column"
        if kind == "numeric" and col_type.get("precision") is not None and d is not None:
            scale = col_type.get("scale") or 0
            if _int_digits(d) > col_type["precision"] - scale:
                return "numeric value exceeds precision"
        return None
    if kind in _TEXT:
        if not isinstance(v, str):
            return f"expected a string for {kind} column"
        length = col_type.get("length")
        if kind != "text" and length is not None and len(v) > length:
            return f"string longer than {length} characters"
        return None
    if kind == "boolean":
        return None if isinstance(v, bool) else "expected a boolean"
    if kind in {"date", "time", "timestamp", "timestamptz", "interval"}:
        if not isinstance(v, str):
            return "expected an ISO-8601 string"
        parsers: dict[str, Callable[[str], bool]] = {
            "date": _date_ok,
            "time": _time_ok,
            "timestamp": _timestamp_ok,
            "timestamptz": _timestamp_ok,
            "interval": _interval_ok,
        }
        ok = parsers[kind](v)
        return None if ok else f"string is not a valid {kind}"
    if kind == "uuid":
        if not isinstance(v, str):
            return "expected a UUID string"
        try:
            uuid.UUID(v.strip())
        except ValueError:
            return "string is not a UUID"
        return None
    if kind in {"json", "jsonb"}:
        if isinstance(v, str):
            try:
                json.loads(v)
            except ValueError:
                return "string is not valid JSON text"
        return None
    if kind == "bytea":
        return None if isinstance(v, str) else "expected a string"
    if kind == "enum":
        if not isinstance(v, str):
            return "expected an enum label string"
        labels = col_type.get("enum_values")
        return "value is not a declared enum label" if labels and v not in labels else None
    if kind == "object_id":
        return None if isinstance(v, str) and _HEX24.fullmatch(v) else "string is not a 24-digit hex ObjectId"
    return None


# ---------------------------------------------------------------------------------- validate


def _violation(kind: str, table: str, row_key: list[Any] | None, constraint: str | None, detail: str) -> dict[str, Any]:
    return {"kind": kind, "table": table, "row_key": row_key, "constraint": constraint, "detail": detail}


def validate_dict(schema: dict[str, Any], fixture: dict[str, Any]) -> dict[str, Any]:
    """``graph.validate`` on JSON forms (CHECK predicates are not evaluated)."""
    ix = _Index(schema)
    analysis = _Scc(ix)
    data = _Data(ix, fixture)
    out: list[dict[str, Any]] = [
        _violation("unknown_table", t, None, None, "table is not part of the schema") for t in data.unknown_tables
    ]
    unknown_cols: dict[int, list[tuple[int, str]]] = {}
    for t, r, cname in data.unknown_columns:
        unknown_cols.setdefault(t, []).append((r, cname))
    for t, table in enumerate(ix.tables):
        name = table["name"]
        columns = table.get("columns", [])
        rows = data.rows[t]
        for r, cname in unknown_cols.get(t, []):
            out.append(
                _violation("unknown_column", name, data.row_key(t, r), None, f"column {cname} is not part of the table")
            )
        pk = set(ix.pk[t])
        not_null = ix.not_null[t]
        for r, cells in enumerate(rows):
            rk: list[Any] | None = None
            for c, col in enumerate(columns):
                raw = cells[c]
                present = raw is not _Data.MISSING
                v = raw if present else None
                if c in pk:
                    if v is None:
                        rk = rk if rk is not None else data.row_key(t, r)
                        out.append(_violation("pk_null", name, rk, None, f"primary key column {col['name']} is null"))
                elif v is None and not_null[c]:
                    generated = col.get("generated", False) or col.get("default", "none") == "generated"
                    if present or (col.get("default", "none") == "none" and not generated):
                        rk = rk if rk is not None else data.row_key(t, r)
                        out.append(_violation("not_null", name, rk, None, f"column {col['name']} is NOT NULL"))
                if v is not None:
                    msg = _type_error(col["type"], v)
                    if msg is not None:
                        rk = rk if rk is not None else data.row_key(t, r)
                        out.append(_violation("type_mismatch", name, rk, None, f"column {col['name']}: {msg}"))
        if ix.pk[t]:
            seen: set[tuple[Hashable, ...]] = set()
            for r in range(len(rows)):
                k = data.key(t, r, ix.pk[t], t, ix.pk[t])
                if k is None:
                    continue
                if k in seen:
                    out.append(_violation("pk_duplicate", name, data.row_key(t, r), None, "duplicate primary key"))
                else:
                    seen.add(k)
        for uname, cols in ix.uniques[t]:
            seen_u: set[tuple[Hashable, ...]] = set()
            for r in range(len(rows)):
                k = data.key(t, r, cols, t, cols)
                if k is None:
                    continue
                if k in seen_u:
                    out.append(_violation("unique_violation", name, data.row_key(t, r), uname, "duplicate value"))
                else:
                    seen_u.add(k)
        for fid in ix.out_fks[t]:
            f = ix.fks[fid]
            parents = data.index(f.ref_table, f.ref_cols)
            for r in range(len(rows)):
                k = data.key(t, r, f.cols, f.ref_table, f.ref_cols)
                if k is not None and k not in parents:
                    out.append(
                        _violation("fk_orphan", name, data.row_key(t, r), f.name, "no row matches the referenced key")
                    )
    out.extend(_cycle_violations(ix, analysis, data))
    unsupported = [f"{u['object']}: {u['reason']}" for u in schema.get("unsupported", [])]
    for table in ix.tables:
        unsupported.extend(f"{table['name']}: {u}" for u in table.get("unsupported", []))
        unsupported.extend(
            f"check {table['name']}.{chk['name']}: not evaluated by the Python reference"
            for chk in table.get("checks", [])
        )
    for comp in analysis.order:
        if not analysis.loadable[comp]:
            unsupported.append(f"cycle [{', '.join(analysis.names(comp))}]: no load order exists")
    return {
        "valid": not out,
        "violations": out,
        "load_order": [analysis.names(c) for c in analysis.order],
        "deferred_groups": [analysis.names(c) for c in analysis.order if analysis.deferred[c]],
        "unsupported": unsupported,
    }


def _cycle_violations(ix: _Index, analysis: _Scc, data: _Data) -> list[dict[str, Any]]:
    out: list[dict[str, Any]] = []
    for c in analysis.order:
        if not analysis.cyclic[c]:
            continue
        names = ", ".join(analysis.names(c))
        if not analysis.loadable[c]:
            for t in analysis.comps[c]:
                if data.rows[t]:
                    out.append(
                        _violation(
                            "unsupported_cycle",
                            ix.names[t],
                            None,
                            None,
                            f"table belongs to the unloadable cycle [{names}]",
                        )
                    )
            continue
        for t in analysis.comps[c]:
            for fid in ix.out_fks[t]:
                f = ix.fks[fid]
                if not analysis.is_back_edge(f):
                    continue
                for r in range(len(data.rows[t])):
                    if all(data.value(t, r, col) is not None for col in f.cols):
                        out.append(
                            _violation(
                                "unsupported_cycle",
                                ix.names[t],
                                data.row_key(t, r),
                                f.name,
                                "reference needs a two-phase load",
                            )
                        )
            self_fks = [ix.fks[fid] for fid in ix.out_fks[t] if ix.fks[fid].is_self and not ix.fks[fid].deferrable]
            if not self_fks:
                continue
            n = len(data.rows[t])
            adj: list[list[int]] = [[] for _ in range(n)]
            for f in self_fks:
                parents = data.index(t, f.ref_cols)
                for r in range(n):
                    k = data.key(t, r, f.cols, t, f.ref_cols)
                    if k is not None:
                        adj[r].extend(p for p in parents.get(k, ()) if p != r)
            fk_names = ",".join(f.name for f in self_fks)
            on_cycle = sorted(r for comp in _tarjan(n, adj) if len(comp) > 1 for r in comp)
            for r in on_cycle:
                out.append(
                    _violation(
                        "unsupported_cycle", ix.names[t], data.row_key(t, r), fk_names, "rows reference each other"
                    )
                )
    return out


def validate(schema: DatasetSchema, fixture: Fixture) -> GraphValidateResult:
    return GraphValidateResult.model_validate(validate_dict(_schema_json(schema), _fixture_json(fixture)))


# ---------------------------------------------------------------------------------- closure


class _RowGraph:
    def __init__(self, ix: _Index, data: _Data) -> None:
        self.offsets: list[int] = []
        total = 0
        for t in range(len(ix.tables)):
            self.offsets.append(total)
            total += len(data.rows[t])
        self.total = total
        self.parents: list[list[int]] = [[] for _ in range(total)]
        self.children: list[list[tuple[int, int]]] = [[] for _ in range(total)]
        for f in ix.fks:
            index = data.index(f.ref_table, f.ref_cols)
            base_c, base_p = self.offsets[f.table], self.offsets[f.ref_table]
            for r in range(len(data.rows[f.table])):
                k = data.key(f.table, r, f.cols, f.ref_table, f.ref_cols)
                if k is None:
                    continue
                for p in index.get(k, ()):
                    g, pg = base_c + r, base_p + p
                    self.parents[g].append(pg)
                    self.children[pg].append((g, f.id))

    def gid(self, t: int, r: int) -> int:
        return self.offsets[t] + r


def _resolve_roots(ix: _Index, data: _Data, graph: _RowGraph, roots: list[dict[str, Any]]) -> list[int]:
    out: list[int] = []
    indexes: dict[int, dict[tuple[Hashable, ...], list[int]]] = {}
    for i, root in enumerate(roots):
        t = ix.by_name.get(root["table"])
        if t is None:
            raise ReferenceSchemaError(f"root {i} references an unknown table")
        cols = ix.pk[t] or list(range(len(ix.col_index[t])))
        if len(root["key"]) != len(cols):
            raise ValueError(f"root {i} has the wrong number of key values")
        key = tuple(_atom(ix.kinds[t][c], v) for c, v in zip(cols, root["key"], strict=True))
        if t not in indexes:
            if ix.pk[t]:
                indexes[t] = data.index(t, cols)
            else:
                full: dict[tuple[Hashable, ...], list[int]] = {}
                for r in range(len(data.rows[t])):
                    k = tuple(_atom(ix.kinds[t][c], data.value(t, r, c)) for c in cols)
                    full.setdefault(k, []).append(r)
                indexes[t] = full
        rows = indexes[t].get(key)
        if not rows:
            raise ValueError(f"root {i} matches no fixture row")
        out.extend(graph.gid(t, r) for r in rows)
    return out


def _marks(graph: _RowGraph, seeds: list[int], via: set[int], *, parents_only: bool = False) -> list[bool]:
    mark = [False] * graph.total
    stack: list[int] = []
    for s in seeds:
        if not mark[s]:
            mark[s] = True
            stack.append(s)
    while stack:
        g = stack.pop()
        for p in graph.parents[g]:
            if not mark[p]:
                mark[p] = True
                stack.append(p)
        if via and not parents_only:
            for c, f in graph.children[g]:
                if f in via and not mark[c]:
                    mark[c] = True
                    stack.append(c)
    return mark


def _subset(ix: _Index, data: _Data, graph: _RowGraph, mark: list[bool]) -> tuple[dict[str, Any], list[dict[str, Any]]]:
    tables: dict[str, list[dict[str, Any]]] = {}
    refs: list[dict[str, Any]] = []
    for t in sorted(range(len(ix.tables)), key=ix.names.__getitem__):
        rows = [data.source[t][r] for r in range(len(data.rows[t])) if mark[graph.gid(t, r)]]
        if rows:
            tables[ix.names[t]] = rows
        refs.extend(
            {"table": ix.names[t], "key": data.row_key(t, r)} for r in range(len(data.rows[t])) if mark[graph.gid(t, r)]
        )
    return {"schema_version": FIXTURE_SCHEMA, "tables": tables}, refs


def closure_dict(
    schema: dict[str, Any],
    fixture: dict[str, Any],
    roots: list[dict[str, Any]],
    include_children_via: Sequence[str] = (),
) -> dict[str, Any]:
    """``graph.closure`` on JSON forms."""
    ix = _Index(schema)
    data = _Data(ix, fixture)
    if data.unknown_tables:
        raise ReferenceSchemaError("fixture contains a table that is not part of the schema")
    graph = _RowGraph(ix, data)
    seeds = _resolve_roots(ix, data, graph, roots)
    via: set[int] = set()
    for name in include_children_via:
        ids = [f.id for f in ix.fks if f.name == name or f"{ix.names[f.table]}.{f.name}" == name]
        if not ids:
            raise ReferenceSchemaError("unknown foreign key in include_children_via")
        via.update(ids)
    mark = _marks(graph, seeds, via)
    sub, refs = _subset(ix, data, graph, mark)
    return {"rows": refs, "fixture": sub, "row_count": len(refs)}


def closure(
    schema: DatasetSchema, fixture: Fixture, roots: Sequence[RowRef], include_children_via: Sequence[str] = ()
) -> GraphClosureResult:
    res = closure_dict(
        _schema_json(schema), _fixture_json(fixture), [r.model_dump(mode="json") for r in roots], include_children_via
    )
    return GraphClosureResult.model_validate(res)


# ---------------------------------------------------------------------------------- reduce


def reduce_first_candidate_dict(
    schema: dict[str, Any], fixture: dict[str, Any], roots: list[dict[str, Any]]
) -> dict[str, Any] | None:
    """First ``reduce.next_candidate`` proposal: only the roots and their ancestors. ``None`` when
    that keeps every row (nothing to remove)."""
    ix = _Index(schema)
    data = _Data(ix, fixture)
    if data.unknown_tables:
        raise ReferenceSchemaError("fixture contains a table that is not part of the schema")
    graph = _RowGraph(ix, data)
    seeds = _resolve_roots(ix, data, graph, roots)
    mark = _marks(graph, seeds, set(), parents_only=True)
    if all(mark):
        return None
    sub, _ = _subset(ix, data, graph, mark)
    return sub


def reduce_first_step_dict(
    schema: dict[str, Any], fixture: dict[str, Any], roots: list[dict[str, Any]]
) -> dict[str, Any]:
    """Everything the first ``reduce.next_candidate`` answer reports except the opaque state:
    ``best`` (every row) and ``candidate`` (roots plus ancestors, with the removed rows ordered by
    table name and row position), ``candidate`` being ``None`` when nothing can be removed."""
    ix = _Index(schema)
    data = _Data(ix, fixture)
    if data.unknown_tables:
        raise ReferenceSchemaError("fixture contains a table that is not part of the schema")
    graph = _RowGraph(ix, data)
    seeds = _resolve_roots(ix, data, graph, roots)
    mark = _marks(graph, seeds, set(), parents_only=True)
    best_fixture, _ = _subset(ix, data, graph, [True] * graph.total)
    best_hash, best_bytes = fixture_hash(best_fixture)
    best = {"candidate_hash": best_hash, "fixture": best_fixture, "row_count": graph.total, "bytes": best_bytes}
    if all(mark):
        return {"best": best, "candidate": None}
    candidate_fixture, kept = _subset(ix, data, graph, mark)
    removed_refs = [
        {"table": name, "key": key}
        for t in sorted(range(len(ix.tables)), key=ix.names.__getitem__)
        for name, key in (
            (ix.names[t], data.row_key(t, r)) for r in range(len(data.rows[t])) if not mark[graph.gid(t, r)]
        )
    ]
    cand_hash, cand_bytes = fixture_hash(candidate_fixture)
    candidate = {
        "candidate_hash": cand_hash,
        "fixture": candidate_fixture,
        "row_count": len(kept),
        "bytes": cand_bytes,
        "removed": removed_refs,
    }
    return {"best": best, "candidate": candidate}


def reduce_first_candidate(schema: DatasetSchema, fixture: Fixture, roots: Sequence[RowRef]) -> Fixture | None:
    res = reduce_first_candidate_dict(
        _schema_json(schema), _fixture_json(fixture), [r.model_dump(mode="json") for r in roots]
    )
    return None if res is None else Fixture.model_validate(res)


# ---------------------------------------------------------------------------------- helpers


def _schema_json(schema: DatasetSchema) -> dict[str, Any]:
    out: dict[str, Any] = schema.model_dump(mode="json", by_alias=True)
    return out


def _fixture_json(fixture: Fixture) -> dict[str, Any]:
    out: dict[str, Any] = fixture.model_dump(mode="json", by_alias=True)
    return out
