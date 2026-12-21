// SPDX-License-Identifier: Apache-2.0
//! Property tests: SCC correctness against brute-force reachability, load-order validity and
//! closure soundness/minimality against a naive fixed point.

use std::collections::{BTreeSet, HashSet};

use constraints::closure::closure;
use constraints::data::{load, RowGraph};
use constraints::testkit::{random_fixture, random_schema, SchemaSpec, SplitMix};
use constraints::{tarjan_scc, validate_fixture, SccAnalysis, SchemaIndex};
use proptest::prelude::*;
use protocol::{Deadline, GraphClosureInput, RowRef, ViolationKind};

fn reach(n: usize, adj: &[Vec<usize>]) -> Vec<Vec<bool>> {
    let mut r = vec![vec![false; n]; n];
    for (i, row) in r.iter_mut().enumerate() {
        row[i] = true;
        let mut stack = vec![i];
        while let Some(v) = stack.pop() {
            for &w in &adj[v] {
                if !row[w] {
                    row[w] = true;
                    stack.push(w);
                }
            }
        }
    }
    r
}

proptest! {
    #![proptest_config(ProptestConfig::with_cases(256))]

    // req: FR-28, T-07
    #[test]
    fn tarjan_equals_mutual_reachability(n in 1usize..14, seed in any::<u64>()) {
        let mut g = SplitMix(seed);
        let adj: Vec<Vec<usize>> = (0..n).map(|_| (0..n).filter(|_| g.chance(180)).collect()).collect();
        let comps = tarjan_scc(n, &adj);
        let mut comp_of = vec![usize::MAX; n];
        for (ci, c) in comps.iter().enumerate() {
            for &v in c {
                prop_assert_eq!(comp_of[v], usize::MAX, "node in two components");
                comp_of[v] = ci;
            }
        }
        let r = reach(n, &adj);
        for a in 0..n {
            for b in 0..n {
                prop_assert_eq!(comp_of[a] == comp_of[b], r[a][b] && r[b][a]);
            }
        }
    }

    // req: FR-28, T-07
    #[test]
    fn scc_load_order_respects_foreign_keys(seed in any::<u64>(), tables in 1usize..9) {
        let spec = SchemaSpec { tables, ..SchemaSpec::default() };
        let schema = random_schema(seed, spec);
        let idx = SchemaIndex::new(&schema).unwrap();
        let a = SccAnalysis::new(&idx);
        let pos: Vec<usize> = {
            let mut p = vec![0; a.comps.len()];
            for (i, &c) in a.order.iter().enumerate() { p[c] = i; }
            p
        };
        prop_assert_eq!(a.order.iter().copied().collect::<BTreeSet<_>>().len(), a.comps.len());
        for fk in &idx.fks {
            let (c, p) = (a.comp_of[fk.table], a.comp_of[fk.ref_table]);
            if c != p {
                prop_assert!(pos[p] < pos[c], "parent component must load first");
            } else if fk.table != fk.ref_table && !fk.deferrable && !fk.nullable {
                prop_assert!(a.pos_in_comp[fk.ref_table] < a.pos_in_comp[fk.table]);
            }
        }
        // every generated schema is loadable (all references are nullable or deferrable)
        prop_assert!(a.loadable.iter().all(|&l| l));
        // deterministic and independent of table declaration order
        let mut shuffled = schema.clone();
        shuffled.tables.reverse();
        let idx2 = SchemaIndex::new(&shuffled).unwrap();
        prop_assert_eq!(SccAnalysis::new(&idx2).to_result(&idx2), a.to_result(&idx));
    }

    // req: FR-28
    #[test]
    fn closure_is_sound_and_minimal(seed in any::<u64>(), tables in 1usize..6, max_rows in 0usize..12, nroots in 0usize..4, via_mask in any::<u32>()) {
        let schema = random_schema(seed, SchemaSpec { tables, ..SchemaSpec::default() });
        let fixture = random_fixture(&schema, seed.rotate_left(17), max_rows, None, 0);
        let idx = SchemaIndex::new(&schema).unwrap();
        let d = Deadline::unlimited();
        let loaded = load(&idx, &fixture, &d).unwrap();
        let graph = RowGraph::build(&idx, &loaded.data, &d).unwrap();
        prop_assume!(graph.total > 0);
        let mut g = SplitMix(seed ^ 77);
        let mut roots = Vec::new();
        let mut root_gids = Vec::new();
        for _ in 0..nroots {
            let gid = g.below(graph.total as u64) as usize;
            let (t, r) = graph.locate(gid);
            roots.push(RowRef { table: idx.tables[t].name.clone(), key: constraints::data::row_key(&idx, &loaded.data, t, r) });
            root_gids.push(gid);
        }
        let via: Vec<String> = idx.fks.iter().enumerate().filter(|(i, _)| via_mask & (1 << (i % 32)) != 0).map(|(_, f)| f.name.clone()).collect();
        let via_ids: HashSet<usize> = idx.fks.iter().filter(|f| via.contains(&f.name)).map(|f| f.id).collect();
        let inp = GraphClosureInput { schema: schema.clone(), fixture: fixture.clone(), roots, include_children_via: via };
        let res = closure(&inp, &d).unwrap();

        // naive fixed point over (table, row)
        let mut inc: BTreeSet<usize> = root_gids.iter().copied().collect();
        loop {
            let before = inc.len();
            for f in &idx.fks {
                for r in 0..loaded.data.rows(f.table) {
                    let child = graph.gid(f.table, r);
                    let key = constraints::data::key_of(&idx, &loaded.data, f.table, r, &f.cols, f.ref_table, &f.ref_cols);
                    let Some(key) = key else { continue };
                    for p in 0..loaded.data.rows(f.ref_table) {
                        let pk = constraints::data::key_of(&idx, &loaded.data, f.ref_table, p, &f.ref_cols, f.ref_table, &f.ref_cols);
                        if pk.as_ref() == Some(&key) {
                            let parent = graph.gid(f.ref_table, p);
                            if inc.contains(&child) { inc.insert(parent); }
                            if via_ids.contains(&f.id) && inc.contains(&parent) { inc.insert(child); }
                        }
                    }
                }
            }
            if inc.len() == before { break; }
        }
        prop_assert_eq!(res.row_count as usize, inc.len());
        prop_assert_eq!(res.fixture.row_count(), inc.len());
        // closed under parents: no orphan in the closure
        let v = validate_fixture(&idx, &res.fixture, &d).unwrap();
        prop_assert!(v.violations.iter().all(|x| x.kind != ViolationKind::FkOrphan), "{:?}", v.violations);
    }
}
