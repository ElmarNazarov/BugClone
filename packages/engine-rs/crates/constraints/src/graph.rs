// SPDX-License-Identifier: Apache-2.0
//! Table-level constraint graph: iterative Tarjan SCC, canonical component order, topological
//! load order of the condensation and cycle classification (§7.3, FR-28).
//!
//! Edges point from a child table to the parent it references. Within a strongly connected
//! component the *hard* edges are foreign keys that are neither deferrable nor nullable; such a
//! component is loadable iff its hard edges between distinct tables are acyclic. A cyclic,
//! loadable component with at least one deferrable internal edge is a *deferred group*: it must be
//! loaded inside one transaction with `SET CONSTRAINTS ALL DEFERRED`.

use std::collections::BTreeSet;

use protocol::{CycleInfo, GraphSccResult};

use crate::schema::SchemaIndex;

/// Iterative Tarjan over `n` nodes with adjacency lists. Returns components in the order Tarjan
/// completes them (reverse topological order of the edge direction).
pub fn tarjan_scc(n: usize, adj: &[Vec<usize>]) -> Vec<Vec<usize>> {
    const UNVISITED: usize = usize::MAX;
    let mut index = vec![UNVISITED; n];
    let mut low = vec![0usize; n];
    let mut on_stack = vec![false; n];
    let mut stack: Vec<usize> = Vec::new();
    let mut comps: Vec<Vec<usize>> = Vec::new();
    let mut counter = 0usize;
    // call stack frames: (node, next edge position)
    let mut frames: Vec<(usize, usize)> = Vec::new();
    for root in 0..n {
        if index[root] != UNVISITED {
            continue;
        }
        frames.push((root, 0));
        index[root] = counter;
        low[root] = counter;
        counter += 1;
        stack.push(root);
        on_stack[root] = true;
        while let Some(&mut (v, ref mut pos)) = frames.last_mut() {
            if *pos < adj[v].len() {
                let w = adj[v][*pos];
                *pos += 1;
                if index[w] == UNVISITED {
                    index[w] = counter;
                    low[w] = counter;
                    counter += 1;
                    stack.push(w);
                    on_stack[w] = true;
                    frames.push((w, 0));
                } else if on_stack[w] {
                    low[v] = low[v].min(index[w]);
                }
            } else {
                frames.pop();
                if let Some(&(parent, _)) = frames.last() {
                    low[parent] = low[parent].min(low[v]);
                }
                if low[v] == index[v] {
                    let mut comp = Vec::new();
                    loop {
                        let w = stack.pop().expect("tarjan stack underflow");
                        on_stack[w] = false;
                        comp.push(w);
                        if w == v {
                            break;
                        }
                    }
                    comps.push(comp);
                }
            }
        }
    }
    comps
}

/// Kahn topological sort over `nodes` (subset ids) with edges `(from -> to)` meaning `from` must
/// come first; ties broken by `key`. Returns `(order, acyclic)`; leftover nodes of a cycle are
/// appended in key order.
fn kahn_by_key(nodes: &[usize], edges: &[(usize, usize)], key: impl Fn(usize) -> String) -> (Vec<usize>, bool) {
    let pos = |x: usize| nodes.iter().position(|&n| n == x);
    let mut indeg = vec![0usize; nodes.len()];
    let mut out: Vec<Vec<usize>> = vec![Vec::new(); nodes.len()];
    for &(a, b) in edges {
        if let (Some(pa), Some(pb)) = (pos(a), pos(b)) {
            if pa != pb {
                out[pa].push(pb);
                indeg[pb] += 1;
            }
        }
    }
    let mut ready: BTreeSet<(String, usize)> = BTreeSet::new();
    for (i, &d) in indeg.iter().enumerate() {
        if d == 0 {
            ready.insert((key(nodes[i]), i));
        }
    }
    let mut order = Vec::with_capacity(nodes.len());
    let mut done = vec![false; nodes.len()];
    while let Some(first) = ready.iter().next().cloned() {
        ready.remove(&first);
        let i = first.1;
        done[i] = true;
        order.push(nodes[i]);
        for &j in &out[i] {
            indeg[j] -= 1;
            if indeg[j] == 0 {
                ready.insert((key(nodes[j]), j));
            }
        }
    }
    let acyclic = order.len() == nodes.len();
    if !acyclic {
        let mut rest: Vec<usize> = (0..nodes.len()).filter(|&i| !done[i]).map(|i| nodes[i]).collect();
        rest.sort_by_key(|&n| key(n));
        order.extend(rest);
    }
    (order, acyclic)
}

#[derive(Debug, Clone)]
pub struct SccAnalysis {
    /// Components in canonical order (sorted by their smallest table name); each lists its tables
    /// in internal load order.
    pub comps: Vec<Vec<usize>>,
    pub comp_of: Vec<usize>,
    /// Component indices in load order (parents before children).
    pub order: Vec<usize>,
    pub cyclic: Vec<bool>,
    /// All internal edges are deferrable.
    pub deferrable: Vec<bool>,
    pub loadable: Vec<bool>,
    pub deferred: Vec<bool>,
    /// Position of each table inside its component's internal order.
    pub pos_in_comp: Vec<usize>,
    /// Foreign keys forming the unloadable hard cycle, per component (empty when loadable).
    pub hard_fks: Vec<Vec<usize>>,
}

impl SccAnalysis {
    pub fn new(idx: &SchemaIndex) -> Self {
        let n = idx.tables.len();
        let mut adj = vec![Vec::new(); n];
        for fk in &idx.fks {
            adj[fk.table].push(fk.ref_table);
        }
        let raw = tarjan_scc(n, &adj);
        let name = |t: usize| idx.tables[t].name.clone();
        let mut comps: Vec<Vec<usize>> = raw
            .into_iter()
            .map(|mut c| {
                c.sort_by_key(|&t| name(t));
                c
            })
            .collect();
        comps.sort_by_key(|c| name(c[0]));
        let mut comp_of = vec![0usize; n];
        for (ci, c) in comps.iter().enumerate() {
            for &t in c {
                comp_of[t] = ci;
            }
        }
        let nc = comps.len();
        let mut cyclic = vec![false; nc];
        let mut deferrable = vec![true; nc];
        let mut any_deferrable = vec![false; nc];
        let mut hard_edges: Vec<Vec<(usize, usize)>> = vec![Vec::new(); nc];
        let mut hard_fk_ids: Vec<Vec<usize>> = vec![Vec::new(); nc];
        for (ci, c) in comps.iter().enumerate() {
            if c.len() > 1 {
                cyclic[ci] = true;
            }
        }
        for fk in &idx.fks {
            let (a, b) = (comp_of[fk.table], comp_of[fk.ref_table]);
            if a != b {
                continue;
            }
            if fk.is_self() {
                cyclic[a] = true;
            }
            if fk.deferrable {
                any_deferrable[a] = true;
            } else {
                deferrable[a] = false;
                if !fk.nullable && !fk.is_self() {
                    // parent must be loaded before child
                    hard_edges[a].push((fk.ref_table, fk.table));
                    hard_fk_ids[a].push(fk.id);
                }
            }
        }
        let mut loadable = vec![true; nc];
        let mut pos_in_comp = vec![0usize; n];
        let mut hard_fks = vec![Vec::new(); nc];
        for ci in 0..nc {
            let (order, acyclic) = kahn_by_key(&comps[ci], &hard_edges[ci], name);
            comps[ci] = order;
            for (p, &t) in comps[ci].iter().enumerate() {
                pos_in_comp[t] = p;
            }
            if !acyclic {
                loadable[ci] = false;
                let mut ids = hard_fk_ids[ci].clone();
                ids.sort_by(|a, b| {
                    (&idx.tables[idx.fks[*a].table].name, &idx.fks[*a].name).cmp(&(&idx.tables[idx.fks[*b].table].name, &idx.fks[*b].name))
                });
                hard_fks[ci] = ids;
            }
            if !cyclic[ci] {
                deferrable[ci] = false;
            }
        }
        let deferred: Vec<bool> = (0..nc).map(|c| cyclic[c] && loadable[c] && any_deferrable[c]).collect();
        // condensation load order
        let mut cedges = Vec::new();
        for fk in &idx.fks {
            let (child, parent) = (comp_of[fk.table], comp_of[fk.ref_table]);
            if child != parent {
                cedges.push((parent, child));
            }
        }
        cedges.sort_unstable();
        cedges.dedup();
        let nodes: Vec<usize> = (0..nc).collect();
        let comp_key = |c: usize| name(comps[c].iter().copied().min_by_key(|&t| name(t)).unwrap_or(0));
        let (order, _) = kahn_by_key(&nodes, &cedges, comp_key);
        SccAnalysis { comps, comp_of, order, cyclic, deferrable, loadable, deferred, pos_in_comp, hard_fks }
    }

    pub fn names(&self, idx: &SchemaIndex, c: usize) -> Vec<String> {
        self.comps[c].iter().map(|&t| idx.tables[t].name.clone()).collect()
    }

    /// Table groups in load order.
    pub fn load_order(&self, idx: &SchemaIndex) -> Vec<Vec<String>> {
        self.order.iter().map(|&c| self.names(idx, c)).collect()
    }

    pub fn deferred_groups(&self, idx: &SchemaIndex) -> Vec<Vec<String>> {
        self.order.iter().filter(|&&c| self.deferred[c]).map(|&c| self.names(idx, c)).collect()
    }

    /// Tables in global load order (component order, then internal order).
    pub fn table_load_order(&self) -> Vec<usize> {
        self.order.iter().flat_map(|&c| self.comps[c].iter().copied()).collect()
    }

    pub fn to_result(&self, idx: &SchemaIndex) -> GraphSccResult {
        let components = (0..self.comps.len()).map(|c| self.names(idx, c)).collect();
        let cycles = (0..self.comps.len())
            .filter(|&c| self.cyclic[c])
            .map(|c| CycleInfo { tables: self.names(idx, c), deferrable: self.deferrable[c], loadable: self.loadable[c] })
            .collect();
        GraphSccResult { components, order: self.order.clone(), cycles }
    }

    /// Human-readable unsupported entries for unloadable components.
    pub fn unsupported(&self, idx: &SchemaIndex) -> Vec<String> {
        let mut out = Vec::new();
        for &c in &self.order {
            if !self.loadable[c] {
                let fks: Vec<String> =
                    self.hard_fks[c].iter().map(|&f| format!("{}.{}", idx.tables[idx.fks[f].table].name, idx.fks[f].name)).collect();
                out.push(format!(
                    "cycle [{}]: non-deferrable NOT NULL foreign keys form a cycle ({}); no load order exists",
                    self.names(idx, c).join(", "),
                    fks.join(", ")
                ));
            }
        }
        out
    }

    /// True when a non-deferrable foreign key between distinct tables of one component points from
    /// an earlier-loaded child to a later-loaded parent (rows using it need a two-phase load).
    pub fn is_back_edge(&self, idx: &SchemaIndex, fk: usize) -> bool {
        let f = &idx.fks[fk];
        !f.deferrable
            && !f.is_self()
            && self.comp_of[f.table] == self.comp_of[f.ref_table]
            && self.pos_in_comp[f.ref_table] > self.pos_in_comp[f.table]
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use protocol::DatasetSchema;

    fn analysis(json: &str) -> (DatasetSchema, Vec<Vec<String>>, GraphSccResult) {
        let s: DatasetSchema = serde_json::from_str(json).unwrap();
        let idx = SchemaIndex::new(&s).unwrap();
        let a = SccAnalysis::new(&idx);
        let lo = a.load_order(&idx);
        let r = a.to_result(&idx);
        (s, lo, r)
    }

    // req: FR-28, T-07
    #[test]
    fn tarjan_finds_cycles() {
        let adj = vec![vec![1], vec![2], vec![0], vec![3], vec![]];
        let mut comps = tarjan_scc(5, &adj);
        for c in &mut comps {
            c.sort();
        }
        comps.sort();
        assert_eq!(comps, vec![vec![0, 1, 2], vec![3], vec![4]]);
    }

    #[test]
    fn deep_chain_does_not_overflow() {
        let n = 200_000;
        let adj: Vec<Vec<usize>> = (0..n).map(|i| if i + 1 < n { vec![i + 1] } else { vec![0] }).collect();
        let comps = tarjan_scc(n, &adj);
        assert_eq!(comps.len(), 1);
        assert_eq!(comps[0].len(), n);
    }

    const COL: &str = r#"{"name":"id","type":{"kind":"integer"},"nullable":false}"#;

    // req: FR-28, T-07
    #[test]
    fn load_order_parents_first_and_cycles_classified() {
        let json = format!(
            r#"{{"tables":[
              {{"name":"public.items","columns":[{COL},{{"name":"order_id","type":{{"kind":"integer"}},"nullable":false}}],"primary_key":["id"],
                "foreign_keys":[{{"name":"items_order","columns":["order_id"],"ref_table":"public.orders","ref_columns":["id"]}}]}},
              {{"name":"public.orders","columns":[{COL},{{"name":"cust","type":{{"kind":"integer"}},"nullable":false}}],"primary_key":["id"],
                "foreign_keys":[{{"name":"orders_cust","columns":["cust"],"ref_table":"public.customers","ref_columns":["id"]}}]}},
              {{"name":"public.customers","columns":[{COL},{{"name":"fav","type":{{"kind":"integer"}}}}],"primary_key":["id"],
                "foreign_keys":[{{"name":"cust_fav","columns":["fav"],"ref_table":"public.orders","ref_columns":["id"],"deferrable":true}}]}},
              {{"name":"public.emp","columns":[{COL},{{"name":"boss","type":{{"kind":"integer"}}}}],"primary_key":["id"],
                "foreign_keys":[{{"name":"emp_boss","columns":["boss"],"ref_table":"public.emp","ref_columns":["id"]}}]}}
            ]}}"#
        );
        let (_s, lo, r) = analysis(&json);
        assert_eq!(
            lo,
            vec![
                vec!["public.customers".to_string(), "public.orders".to_string()],
                vec!["public.emp".to_string()],
                vec!["public.items".to_string()]
            ]
        );
        assert_eq!(r.cycles.len(), 2);
        let cust = r.cycles.iter().find(|c| c.tables.len() == 2).unwrap();
        assert!(!cust.deferrable && cust.loadable);
        let emp = r.cycles.iter().find(|c| c.tables == vec!["public.emp".to_string()]).unwrap();
        assert!(!emp.deferrable && emp.loadable);
    }

    // req: FR-28, T-07
    #[test]
    fn hard_cycle_is_unloadable() {
        let json = format!(
            r#"{{"tables":[
              {{"name":"a","columns":[{COL},{{"name":"b_id","type":{{"kind":"integer"}},"nullable":false}}],"primary_key":["id"],
                "foreign_keys":[{{"name":"a_b","columns":["b_id"],"ref_table":"b","ref_columns":["id"]}}]}},
              {{"name":"b","columns":[{COL},{{"name":"a_id","type":{{"kind":"integer"}},"nullable":false}}],"primary_key":["id"],
                "foreign_keys":[{{"name":"b_a","columns":["a_id"],"ref_table":"a","ref_columns":["id"]}}]}}
            ]}}"#
        );
        let (s, _lo, r) = analysis(&json);
        assert_eq!(r.cycles, vec![CycleInfo { tables: vec!["a".into(), "b".into()], deferrable: false, loadable: false }]);
        let idx = SchemaIndex::new(&s).unwrap();
        let a = SccAnalysis::new(&idx);
        assert_eq!(a.unsupported(&idx).len(), 1);
    }
}
