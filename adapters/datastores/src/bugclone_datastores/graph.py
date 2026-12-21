# SPDX-License-Identifier: Apache-2.0
"""Foreign-key dependency groups (SCC condensation) for load ordering.

The Rust engine owns the authoritative constraint graph (``graph.validate`` returns ``load_order``);
this module is the adapter-side fallback used when a caller renders a fixture without an engine
load order (SQLite replay, tests, capsule tooling). It is deterministic: equal schemas give equal
groups, tables inside a group are sorted by name, and groups are ordered parents-first with ties
broken by the smallest table name.
"""

from __future__ import annotations

import heapq
from collections.abc import Iterable

from bugclone_domain.models.dataset import DatasetSchema


def fk_edges(schema: DatasetSchema, tables: Iterable[str] | None = None) -> dict[str, set[str]]:
    """child table -> set of parent tables (restricted to ``tables`` when given)."""
    allowed = set(tables) if tables is not None else {t.name for t in schema.tables}
    edges: dict[str, set[str]] = {name: set() for name in sorted(allowed)}
    for table in schema.tables:
        if table.name not in allowed:
            continue
        for fk in table.foreign_keys:
            if fk.ref_table in allowed:
                edges[table.name].add(fk.ref_table)
    return edges


def strongly_connected_components(edges: dict[str, set[str]]) -> list[list[str]]:
    """Iterative Tarjan SCC; each component sorted, components in discovery order."""
    index_of: dict[str, int] = {}
    low: dict[str, int] = {}
    on_stack: set[str] = set()
    stack: list[str] = []
    components: list[list[str]] = []
    counter = 0
    for root in sorted(edges):
        if root in index_of:
            continue
        work: list[tuple[str, list[str]]] = [(root, sorted(edges[root]))]
        index_of[root] = low[root] = counter
        counter += 1
        stack.append(root)
        on_stack.add(root)
        while work:
            node, pending = work[-1]
            if pending:
                nxt = pending.pop(0)
                if nxt not in index_of:
                    index_of[nxt] = low[nxt] = counter
                    counter += 1
                    stack.append(nxt)
                    on_stack.add(nxt)
                    work.append((nxt, sorted(edges.get(nxt, ()))))
                elif nxt in on_stack:
                    low[node] = min(low[node], index_of[nxt])
                continue
            work.pop()
            if work:
                parent = work[-1][0]
                low[parent] = min(low[parent], low[node])
            if low[node] == index_of[node]:
                comp: list[str] = []
                while True:
                    member = stack.pop()
                    on_stack.discard(member)
                    comp.append(member)
                    if member == node:
                        break
                components.append(sorted(comp))
    return components


def dependency_groups(schema: DatasetSchema, tables: Iterable[str] | None = None) -> list[list[str]]:
    """SCC groups ordered so that every referenced (parent) group precedes its children."""
    edges = fk_edges(schema, tables)
    components = strongly_connected_components(edges)
    comp_of: dict[str, int] = {}
    for idx, comp in enumerate(components):
        for name in comp:
            comp_of[name] = idx
    # condensation: parent component must come before child component
    children: dict[int, set[int]] = {i: set() for i in range(len(components))}
    indegree = [0] * len(components)
    for child, parents in edges.items():
        for parent in parents:
            a, b = comp_of[parent], comp_of[child]
            if a != b and b not in children[a]:
                children[a].add(b)
                indegree[b] += 1
    ready = [(components[i][0], i) for i in range(len(components)) if indegree[i] == 0]
    heapq.heapify(ready)
    order: list[list[str]] = []
    while ready:
        _, idx = heapq.heappop(ready)
        order.append(components[idx])
        for child in sorted(children[idx]):
            indegree[child] -= 1
            if indegree[child] == 0:
                heapq.heappush(ready, (components[child][0], child))
    return order


def is_cyclic_group(schema: DatasetSchema, group: list[str]) -> bool:
    """True when the group is a multi-table SCC or a single self-referencing table."""
    if len(group) > 1:
        return True
    table = schema.table(group[0])
    return any(fk.ref_table == table.name for fk in table.foreign_keys)
