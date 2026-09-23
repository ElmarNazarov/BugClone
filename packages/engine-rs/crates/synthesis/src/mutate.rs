//! Mutation strategy: `mutation_index` selects one single-step mutation of the base fixture from
//! a virtual, deterministic mutation space made of four tiers, enumerated in order:
//!
//! 1. predicate-guided values: every cell of a column that a predicate compares with a literal,
//!    set to the literal or one of its neighbours;
//! 2. boundary values: every non-key cell set to each boundary value of its type (NULL for
//!    nullable columns, extremes, unicode, empty strings, leap days, ...);
//! 3. duplicated rows: a copy of a row with fresh keys and the same references;
//! 4. removed rows: a row nothing references is deleted.
//!
//! Within a tier the order is a seeded affine permutation, so different seeds explore different
//! mutations first while each `(seed, index)` pair stays reproducible. Indexes past the end of
//! the space fail with `BUDGET`. Key columns (primary, unique, reference) are never mutated, so
//! mutants stay closed under foreign keys; CHECK and predicate effects are reported by validation.

use protocol::{ColExpr, EngineFailure, EngineResult, Expr, FixtureValue, JsonInt, Predicate};
use rand_chacha::rand_core::RngCore;

use constraints::values::{lit_val, parse_timestamp, Temporal, Val};

use crate::conv::{near, to_cell};
use crate::gen::{boundary_values, rng_for};
use crate::work::Work;

fn gcd(mut a: u64, mut b: u64) -> u64 {
    while b != 0 {
        let t = a % b;
        a = b;
        b = t;
    }
    a
}

/// Seeded bijection on `0..n`.
pub fn permute(i: u64, n: u64, seed: JsonInt, tier: &str) -> u64 {
    if n <= 1 {
        return 0;
    }
    let mut rng = rng_for(seed, &format!("mutation/{tier}"));
    let mut a = 1 + rng.next_u64() % (n - 1);
    while gcd(a, n) != 1 {
        a = a % (n - 1) + 1;
    }
    let b = rng.next_u64() % n;
    ((u128::from(a) * u128::from(i) + u128::from(b)) % u128::from(n)) as u64
}

fn mutable(work: &Work, t: usize, c: usize) -> bool {
    !work.idx.tables[t].key_cols[c] && !work.idx.column(t, c).is_generated()
}

/// `(table, column, value)` triples guided by predicate literals.
fn guided_values(work: &Work, preds: &[&Predicate]) -> Vec<(usize, usize, FixtureValue)> {
    fn col_lit<'e>(a: &'e Expr, b: &'e Expr) -> Option<(&'e ColExpr, Val<'static>)> {
        match (a, b) {
            (Expr::Col(c), Expr::Lit(l)) | (Expr::Lit(l), Expr::Col(c)) => Some((c, lit_val(&l.value))),
            _ => None,
        }
    }
    fn walk<'e>(p: &'e Predicate, out: &mut Vec<(&'e ColExpr, Val<'static>)>) {
        match p {
            Predicate::Cmp(c) => out.extend(col_lit(&c.left, &c.right)),
            Predicate::In(i) => {
                if let Expr::Col(c) = &i.expr {
                    out.extend(i.values.iter().map(|v| (c, lit_val(v))));
                }
            }
            Predicate::DateRange(d) => {
                if let Expr::Col(c) = &d.expr {
                    for b in [&d.min, &d.max].into_iter().flatten() {
                        if let Some(n) = parse_timestamp(b) {
                            out.push((c, Val::Time(Temporal::Ts(n))));
                        }
                    }
                }
            }
            Predicate::And(b) | Predicate::Or(b) | Predicate::Not(b) => {
                for a in &b.args {
                    walk(a, out);
                }
            }
            _ => {}
        }
    }
    let mut pairs = Vec::new();
    for p in preds {
        walk(p, &mut pairs);
    }
    let mut out: Vec<(usize, usize, FixtureValue)> = Vec::new();
    for (c, lit) in pairs {
        let Some(t) = work.idx.table(&c.table) else { continue };
        let Some(col) = work.idx.col(t, &c.column) else { continue };
        if !mutable(work, t, col) {
            continue;
        }
        let ty = &work.idx.column(t, col).ty;
        for v in near(&lit) {
            if let Some(cell) = to_cell(ty, &v) {
                if !cell.is_null() && !out.contains(&(t, col, cell.clone())) {
                    out.push((t, col, cell));
                }
            }
        }
    }
    out
}

/// Size of the mutation space for the current data.
pub struct Space {
    guided: Vec<(usize, usize, FixtureValue)>,
    boundary: Vec<Vec<(usize, Vec<FixtureValue>)>>,
    sizes: [u64; 4],
}

impl Space {
    pub fn new(work: &Work, preds: &[&Predicate]) -> Space {
        let guided = guided_values(work, preds);
        let rows = |t: usize| work.data.rows(t) as u64;
        let p: u64 = guided.iter().map(|(t, _, _)| rows(*t)).sum();
        let boundary: Vec<Vec<(usize, Vec<FixtureValue>)>> = (0..work.idx.tables.len())
            .map(|t| {
                (0..work.idx.ncols(t))
                    .filter(|&c| mutable(work, t, c))
                    .map(|c| (c, boundary_values(&work.idx.column(t, c).ty, !work.idx.tables[t].not_null[c])))
                    .filter(|(_, v)| !v.is_empty())
                    .collect()
            })
            .collect();
        let b: u64 = boundary
            .iter()
            .enumerate()
            .map(|(t, cols)| rows(t) * cols.iter().map(|(_, v)| v.len() as u64).sum::<u64>())
            .sum();
        let total_rows: u64 = (0..work.idx.tables.len()).map(rows).sum();
        Space { guided, boundary, sizes: [p, b, total_rows, total_rows] }
    }

    pub fn total(&self) -> u64 {
        self.sizes.iter().sum()
    }
}

fn locate_row(work: &Work, mut i: u64) -> Option<(usize, usize)> {
    for t in 0..work.idx.tables.len() {
        let n = work.data.rows(t) as u64;
        if i < n {
            return Some((t, i as usize));
        }
        i -= n;
    }
    None
}

/// Apply mutation number `index`.
pub fn apply_mutation(work: &mut Work, preds: &[&Predicate], index: u64) -> EngineResult<()> {
    let space = Space::new(work, preds);
    let total = space.total();
    if index >= total {
        return Err(EngineFailure::budget(format!("mutation_index {index} is outside the mutation space of size {total}"))
            .detail("mutation_space", total));
    }
    let mut i = index;
    let mut tier = 0usize;
    while i >= space.sizes[tier] {
        i -= space.sizes[tier];
        tier += 1;
    }
    let j = permute(i, space.sizes[tier], work.gen.seed, &tier.to_string());
    match tier {
        0 => {
            let mut j = j;
            for (t, c, v) in &space.guided {
                let n = work.data.rows(*t) as u64;
                if j < n {
                    work.raw_set(*t, j as usize, *c, Some(v.clone()));
                    break;
                }
                j -= n;
            }
        }
        1 => {
            let mut j = j;
            for (t, cols) in space.boundary.iter().enumerate() {
                let per_row: u64 = cols.iter().map(|(_, v)| v.len() as u64).sum();
                let block = per_row * work.data.rows(t) as u64;
                if j < block {
                    let r = (j / per_row) as usize;
                    let mut k = j % per_row;
                    for (c, vals) in cols {
                        if k < vals.len() as u64 {
                            work.raw_set(t, r, *c, Some(vals[k as usize].clone()));
                            break;
                        }
                        k -= vals.len() as u64;
                    }
                    break;
                }
                j -= block;
            }
        }
        2 => {
            if let Some((t, r)) = locate_row(work, j) {
                work.add_row(t, Some(r), 0)?;
            }
        }
        _ => {
            if let Some((t, r)) = locate_row(work, j) {
                work.remove_row(t, r)?;
            }
        }
    }
    work.commit();
    Ok(())
}

#[cfg(test)]
mod tests {
    use super::*;
    use std::collections::HashSet;

    #[test]
    fn permutation_is_bijective() {
        for n in [1u64, 2, 7, 12, 100, 257] {
            let seen: HashSet<u64> = (0..n).map(|i| permute(i, n, JsonInt(9), "x")).collect();
            assert_eq!(seen.len() as u64, n);
            assert!(seen.iter().all(|&x| x < n));
        }
    }
}
