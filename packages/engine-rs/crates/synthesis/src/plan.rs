//! Row planning and bulk generation of a fresh synthetic dataset (strategy `targeted` without a
//! base fixture).
//!
//! Row counts start from `targets` and the tables the predicates read, then grow until every
//! NOT NULL foreign key has a parent row, one-to-one references have enough distinct parents and
//! keys made only of references have enough parent combinations. Values are generated per column
//! type from the seed; keys are sequential; references follow a fixed scheme (row `r` points at
//! parent `r mod parents`, self references point at the previous row, nullable back edges of
//! cycles stay NULL) so the output is closed under foreign keys and loadable.

use std::collections::{HashMap, HashSet};

use protocol::{Deadline, EngineFailure, EngineResult, Expr, FixtureValue, Predicate};

use constraints::data::{key_of, Dataset};
use constraints::eval::fk_path;
use constraints::schema::SchemaIndex;
use constraints::values::KeyAtom;
use constraints::SccAnalysis;

use crate::gen::Gen;
use crate::work::TableFacts;

/// Tables and foreign keys a predicate needs populated/linked when evaluated from `scope`.
pub fn predicate_needs(idx: &SchemaIndex, scope: Option<usize>, p: &Predicate, tables: &mut HashSet<usize>, fks: &mut HashSet<usize>) {
    fn path(idx: &SchemaIndex, scope: Option<usize>, to: usize, tables: &mut HashSet<usize>, fks: &mut HashSet<usize>) {
        if let Some(s) = scope {
            if let Some(path) = fk_path(idx, s, to) {
                for f in path {
                    fks.insert(f);
                    tables.insert(idx.fks[f].ref_table);
                }
            }
        }
        tables.insert(to);
    }
    fn expr(idx: &SchemaIndex, scope: Option<usize>, e: &Expr, tables: &mut HashSet<usize>, fks: &mut HashSet<usize>) {
        match e {
            Expr::Col(c) => {
                if let Some(t) = idx.table(&c.table) {
                    path(idx, scope, t, tables, fks);
                }
            }
            Expr::Agg(a) => {
                if let Some(t) = idx.table(&a.table) {
                    if let Some(f) = idx.fk_on(t, &a.via_fk) {
                        fks.insert(f);
                        tables.insert(t);
                        path(idx, scope, idx.fks[f].ref_table, tables, fks);
                    }
                }
            }
            Expr::Arith(a) => {
                expr(idx, scope, &a.left, tables, fks);
                expr(idx, scope, &a.right, tables, fks);
            }
            Expr::Len(l) => expr(idx, scope, &l.arg, tables, fks),
            Expr::Lit(_) => {}
        }
    }
    if let Some(s) = scope {
        tables.insert(s);
    }
    match p {
        Predicate::Cmp(c) => {
            expr(idx, scope, &c.left, tables, fks);
            expr(idx, scope, &c.right, tables, fks);
        }
        Predicate::In(i) => expr(idx, scope, &i.expr, tables, fks),
        Predicate::Regex(r) => expr(idx, scope, &r.expr, tables, fks),
        Predicate::IsNull(n) | Predicate::NotNull(n) => expr(idx, scope, &n.expr, tables, fks),
        Predicate::DateRange(d) => expr(idx, scope, &d.expr, tables, fks),
        Predicate::Unique(u) => {
            if let Some(t) = idx.table(&u.table) {
                tables.insert(t);
            }
        }
        Predicate::Transition(tp) => {
            if let Some(t) = idx.table(&tp.table) {
                tables.insert(t);
            }
        }
        Predicate::And(b) | Predicate::Or(b) | Predicate::Not(b) => {
            for a in &b.args {
                predicate_needs(idx, scope, a, tables, fks);
            }
        }
    }
}

/// Foreign keys of `t` that together form a key set made only of reference columns; rows then
/// need distinct parent combinations.
fn key_fks(idx: &SchemaIndex, facts: &[TableFacts], t: usize) -> Vec<usize> {
    let fk_cols: HashSet<usize> = idx.tables[t].fks.iter().flat_map(|&f| idx.fks[f].cols.iter().copied()).collect();
    for set in &facts[t].key_sets {
        if !set.is_empty() && set.iter().all(|c| fk_cols.contains(c)) {
            let fks: Vec<usize> = idx.tables[t]
                .fks
                .iter()
                .copied()
                .filter(|&f| {
                    let fk = &idx.fks[f];
                    !fk.is_self() && !facts[t].one_to_one.contains(&f) && fk.cols.iter().all(|c| set.contains(c))
                })
                .collect();
            if fks.len() > 1 {
                return fks;
            }
        }
    }
    Vec::new()
}

pub fn plan_counts(
    idx: &SchemaIndex,
    facts: &[TableFacts],
    min_rows: &[usize],
    needed_tables: &HashSet<usize>,
    needed_fks: &HashSet<usize>,
    max_rows: usize,
) -> EngineResult<Vec<usize>> {
    let n = idx.tables.len();
    let mut counts: Vec<usize> = min_rows.to_vec();
    for &t in needed_tables {
        counts[t] = counts[t].max(1);
    }
    if counts.iter().all(|&c| c == 0) {
        counts = vec![1; n];
    }
    let limit = max_rows.max(1);
    for _ in 0..(4 * n + 8) {
        let mut changed = false;
        for t in 0..n {
            if counts[t] == 0 {
                continue;
            }
            for &f in &idx.tables[t].fks {
                let fk = &idx.fks[f];
                if fk.is_self() {
                    continue;
                }
                let p = fk.ref_table;
                let required = !fk.nullable || needed_fks.contains(&f);
                if required && counts[p] == 0 {
                    counts[p] = 1;
                    changed = true;
                }
                if required && facts[t].one_to_one.contains(&f) && counts[p] < counts[t] {
                    counts[p] = counts[t];
                    changed = true;
                }
            }
            let kf = key_fks(idx, facts, t);
            if let Some((&last, rest)) = kf.split_last() {
                let others: usize = rest.iter().map(|&f| counts[idx.fks[f].ref_table].max(1)).fold(1usize, |a, b| a.saturating_mul(b));
                let p = idx.fks[last].ref_table;
                let needed = counts[t].div_ceil(others.max(1));
                if counts[p] < needed {
                    counts[p] = needed;
                    changed = true;
                }
            }
            if counts.iter().sum::<usize>() > limit {
                break;
            }
        }
        if !changed {
            break;
        }
    }
    let total: usize = counts.iter().sum();
    if total > limit {
        return Err(EngineFailure::budget(format!(
            "the planned fixture needs {total} rows (targets, predicates and foreign-key closure) but max_rows is {limit}"
        ))
        .detail("planned_rows", total as u64)
        .detail("max_rows", limit as u64));
    }
    Ok(counts)
}

fn fresh(idx: &SchemaIndex, gen: &Gen, t: usize, c: usize, r: usize, attempt: u32, ordinal: &mut u64) -> Option<FixtureValue> {
    if !idx.tables[t].pk.contains(&c) && attempt < 8 {
        if let Some(v) = gen.value(idx, t, c, r, attempt) {
            return Some(v);
        }
    }
    *ordinal += 1;
    gen.key_value(idx, t, c, *ordinal)
}

/// Hash-based uniqueness repair of key sets; only non-reference columns change.
fn repair_unique(
    idx: &SchemaIndex,
    facts: &[TableFacts],
    gen: &Gen,
    data: &mut Dataset<FixtureValue>,
    t: usize,
    ordinal: &mut u64,
    deadline: &Deadline,
) -> EngineResult<()> {
    for set in &facts[t].key_sets {
        let free: Vec<usize> = set.iter().copied().filter(|&c| !facts[t].fk_child[c]).collect();
        let mut seen: HashMap<Vec<KeyAtom>, usize> = HashMap::new();
        for r in 0..data.rows(t) {
            deadline.tick()?;
            let mut attempt = 0u32;
            loop {
                let Some(k) = key_of(idx, data, t, r, set, t, set) else { break };
                if let std::collections::hash_map::Entry::Vacant(e) = seen.entry(k) {
                    e.insert(r);
                    break;
                }
                let Some(&c) = free.first() else { break };
                attempt += 1;
                if attempt > 10_000 {
                    break;
                }
                match fresh(idx, gen, t, c, r, attempt, ordinal) {
                    Some(v) => data.set(t, r, c, v),
                    None => break,
                }
            }
        }
    }
    Ok(())
}

/// Generate the initial dataset for `counts`.
pub fn build(
    idx: &SchemaIndex,
    analysis: &SccAnalysis,
    facts: &[TableFacts],
    gen: &Gen,
    counts: &[usize],
    deadline: &Deadline,
) -> EngineResult<Dataset<FixtureValue>> {
    let n = idx.tables.len();
    let mut data = Dataset::empty(idx);
    let mut ordinals: Vec<u64> = counts.iter().map(|&c| c as u64).collect();
    for t in 0..n {
        let ncols = idx.ncols(t);
        let mut rows = Vec::with_capacity(counts[t]);
        for r in 0..counts[t] {
            deadline.tick()?;
            let mut row: Vec<Option<FixtureValue>> = vec![None; ncols];
            for (c, cell) in row.iter_mut().enumerate() {
                let col = idx.column(t, c);
                if facts[t].fk_child[c] || col.is_generated() {
                    continue;
                }
                *cell = if idx.tables[t].pk.contains(&c) {
                    gen.key_value(idx, t, c, r as u64 + 1)
                } else {
                    match gen.value(idx, t, c, r, 0) {
                        Some(v) => Some(v),
                        None if !idx.tables[t].not_null[c] => Some(FixtureValue::Null),
                        None => None,
                    }
                };
            }
            rows.push(row);
        }
        data.tables[t] = rows;
        repair_unique(idx, facts, gen, &mut data, t, &mut ordinals[t], deadline)?;
    }
    for t in analysis.table_load_order() {
        let kf = key_fks(idx, facts, t);
        for &f in &idx.tables[t].fks {
            let fk = idx.fks[f].clone();
            let pc = counts[fk.ref_table];
            let back = fk.nullable && analysis.is_back_edge(idx, f);
            let radix_pos = kf.iter().position(|&x| x == f);
            let divisor: usize = match radix_pos {
                Some(pos) => kf[..pos].iter().map(|&x| counts[idx.fks[x].ref_table].max(1)).fold(1usize, |a, b| a.saturating_mul(b)),
                None => 1,
            };
            for r in 0..counts[t] {
                deadline.tick()?;
                let parent: Option<usize> = if fk.is_self() {
                    if r > 0 {
                        Some(r - 1)
                    } else if fk.nullable {
                        None
                    } else {
                        Some(0)
                    }
                } else if back || pc == 0 {
                    None
                } else if facts[t].one_to_one.contains(&f) {
                    if r < pc {
                        Some(r)
                    } else if fk.nullable {
                        None
                    } else {
                        Some(r % pc)
                    }
                } else {
                    Some((r / divisor) % pc)
                };
                for (i, &c) in fk.cols.iter().enumerate() {
                    let v = match parent {
                        Some(p) => data.value(fk.ref_table, p, fk.ref_cols[i]).clone(),
                        None => FixtureValue::Null,
                    };
                    data.set(t, r, c, v);
                }
            }
        }
        repair_unique(idx, facts, gen, &mut data, t, &mut ordinals[t], deadline)?;
    }
    Ok(data)
}
