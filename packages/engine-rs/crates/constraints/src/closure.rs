// SPDX-License-Identifier: Apache-2.0
//! `graph.closure`: transitive foreign-key closure of root rows (FR-28, T-08). Parents are always
//! included; children are followed only through the foreign keys named in
//! `include_children_via` ("exactly the needed child semantics, not all children", §7.3).

use std::collections::{BTreeMap, HashSet};

use protocol::{Deadline, EngineFailure, EngineResult, Fixture, GraphClosureInput, GraphClosureResult, Row, RowRef};

use crate::data::{load, resolve_roots, row_key, Loaded, RowGraph};
use crate::schema::SchemaIndex;

/// Resolve `include_children_via` names to foreign-key ids.
pub fn resolve_fk_names(idx: &SchemaIndex, names: &[String]) -> EngineResult<HashSet<u32>> {
    let mut out = HashSet::new();
    for n in names {
        let ids = idx.fks_named(n);
        if ids.is_empty() {
            return Err(EngineFailure::schema(format!("unknown foreign key {n} in include_children_via")).detail("constraint", n.clone()));
        }
        out.extend(ids.into_iter().map(|i| i as u32));
    }
    Ok(out)
}

/// Mark rows reachable from `seeds` through parents (always) and through children along `via`.
pub fn closure_marks(graph: &RowGraph, seeds: &[usize], via: &HashSet<u32>) -> Vec<bool> {
    let mut mark = vec![false; graph.total];
    let mut stack = Vec::new();
    for &s in seeds {
        if !mark[s] {
            mark[s] = true;
            stack.push(s);
        }
    }
    while let Some(g) = stack.pop() {
        for &p in graph.parents.of(g) {
            let p = p as usize;
            if !mark[p] {
                mark[p] = true;
                stack.push(p);
            }
        }
        if !via.is_empty() {
            for &(c, f) in graph.child_edges(g) {
                let c = c as usize;
                if via.contains(&f) && !mark[c] {
                    mark[c] = true;
                    stack.push(c);
                }
            }
        }
    }
    mark
}

/// Fixture containing the marked rows (original row maps, original order), non-empty tables only.
pub fn subset_fixture(idx: &SchemaIndex, loaded: &Loaded, graph: &RowGraph, mark: &[bool]) -> Fixture {
    let mut tables = BTreeMap::new();
    for t in idx.tables_by_name() {
        let src = loaded.source[t];
        let rows: Vec<Row> = (0..src.len()).filter(|&r| mark[graph.gid(t, r)]).map(|r| src[r].clone()).collect();
        if !rows.is_empty() {
            tables.insert(idx.tables[t].name.clone(), rows);
        }
    }
    Fixture { tables, ..Default::default() }
}

/// Row references of the marked rows in canonical order (table name, row order).
pub fn marked_refs(idx: &SchemaIndex, loaded: &Loaded, graph: &RowGraph, mark: &[bool]) -> Vec<RowRef> {
    let mut out = Vec::new();
    for t in idx.tables_by_name() {
        for r in 0..loaded.data.rows(t) {
            if mark[graph.gid(t, r)] {
                out.push(RowRef { table: idx.tables[t].name.clone(), key: row_key(idx, &loaded.data, t, r) });
            }
        }
    }
    out
}

pub fn closure(inp: &GraphClosureInput, deadline: &Deadline) -> EngineResult<GraphClosureResult> {
    protocol::checks::check_schema(&inp.schema)?;
    let idx = SchemaIndex::new(&inp.schema)?;
    let loaded = load(&idx, &inp.fixture, deadline)?;
    loaded.require_known()?;
    let graph = RowGraph::build(&idx, &loaded.data, deadline)?;
    let seeds = resolve_roots(&idx, &loaded.data, &graph, &inp.roots, deadline)?;
    let via = resolve_fk_names(&idx, &inp.include_children_via)?;
    let mark = closure_marks(&graph, &seeds, &via);
    let fixture = subset_fixture(&idx, &loaded, &graph, &mark);
    let rows = marked_refs(&idx, &loaded, &graph, &mark);
    Ok(GraphClosureResult { row_count: rows.len() as u64, rows, fixture })
}

#[cfg(test)]
mod tests {
    use super::*;

    // req: FR-28
    #[test]
    fn parents_always_children_only_via() {
        let inp: GraphClosureInput = serde_json::from_str(
            r#"{"schema":{"tables":[
              {"name":"c","primary_key":["id"],"columns":[{"name":"id","type":{"kind":"integer"}}]},
              {"name":"o","primary_key":["id"],"columns":[{"name":"id","type":{"kind":"integer"}},{"name":"cid","type":{"kind":"integer"}}],
               "foreign_keys":[{"name":"o_c","columns":["cid"],"ref_table":"c","ref_columns":["id"]}]},
              {"name":"i","primary_key":["oid","n"],"columns":[{"name":"oid","type":{"kind":"integer"}},{"name":"n","type":{"kind":"integer"}}],
               "foreign_keys":[{"name":"i_o","columns":["oid"],"ref_table":"o","ref_columns":["id"]}]}]},
             "fixture":{"tables":{"c":[{"id":1},{"id":2}],"o":[{"id":10,"cid":1},{"id":11,"cid":2},{"id":12,"cid":1}],
                         "i":[{"oid":10,"n":1},{"oid":10,"n":2},{"oid":11,"n":1}]}},
             "roots":[{"table":"o","key":[10]}]}"#,
        )
        .unwrap();
        let r = closure(&inp, &Deadline::unlimited()).unwrap();
        assert_eq!(r.row_count, 2);
        assert_eq!(r.fixture.tables["c"].len(), 1);
        let mut with_children = inp.clone();
        with_children.include_children_via = vec!["i_o".into()];
        let r = closure(&with_children, &Deadline::unlimited()).unwrap();
        assert_eq!(r.row_count, 4);
        assert_eq!(r.rows[0], RowRef { table: "c".into(), key: vec![protocol::FixtureValue::Int(1)] });
        let mut bad = inp.clone();
        bad.roots[0].key = vec![protocol::FixtureValue::Int(99)];
        assert_eq!(closure(&bad, &Deadline::unlimited()).unwrap_err().code, protocol::EngineErrorCode::InvalidInput);
    }
}
