// SPDX-License-Identifier: Apache-2.0
//! Privacy pass for base-derived candidates (FR-30): sensitive columns never keep copied values,
//! and forbidden exact values never appear in any output. Key columns are replaced consistently,
//! so references stay intact. Errors name columns only, never values.

use std::collections::HashSet;

use protocol::{EngineFailure, EngineResult, FixtureValue};

use constraints::values::{key_atom, KeyAtom};

use crate::conv::cell_text;
use crate::work::Work;

/// Sensitive `(table, column)` pairs: schema flags plus `table.column` names from the request.
pub fn sensitive_columns(work: &Work, names: &[String]) -> EngineResult<Vec<(usize, usize)>> {
    let idx = work.idx;
    let mut out: Vec<(usize, usize)> = Vec::new();
    for (t, table) in idx.schema.tables.iter().enumerate() {
        for (c, col) in table.columns.iter().enumerate() {
            if col.sensitive {
                out.push((t, c));
            }
        }
    }
    for name in names {
        let resolved = name.rsplit_once('.').and_then(|(table, column)| {
            let t = idx.table(table)?;
            Some((t, idx.col(t, column)?))
        });
        match resolved {
            Some(tc) => out.push(tc),
            None => {
                return Err(
                    EngineFailure::schema(format!("sensitive column {name} is not part of the schema")).detail("column", name.clone())
                )
            }
        }
    }
    out.sort_unstable();
    out.dedup();
    Ok(out)
}

fn column_atoms(work: &Work, t: usize, c: usize) -> HashSet<KeyAtom> {
    let kind = work.idx.kind(t, c);
    (0..work.data.rows(t)).map(|r| key_atom(kind, work.data.value(t, r, c))).filter(|a| !a.is_null()).collect()
}

fn unsynthesizable(work: &Work, t: usize, c: usize, what: &str) -> EngineFailure {
    let name = format!("{}.{}", work.idx.tables[t].name, work.idx.column(t, c).name);
    EngineFailure::invalid(format!("{what} in column {name} cannot be replaced: its type has no synthetic generator"))
        .detail("column", name)
}

/// A key value for `(t, c)` that no row currently uses.
fn unused_key(work: &mut Work, t: usize, c: usize, used: &mut HashSet<KeyAtom>, forbidden: &HashSet<String>) -> Option<FixtureValue> {
    let kind = work.idx.kind(t, c);
    for _ in 0..100_000 {
        let v = work.next_key_value(t, c)?;
        if cell_text(&v).is_some_and(|s| forbidden.contains(&s)) {
            continue;
        }
        let a = key_atom(kind, &v);
        if used.insert(a) {
            return Some(v);
        }
    }
    None
}

/// Replace every value of sensitive columns. Reference columns follow their parent keys.
pub fn scrub_sensitive(work: &mut Work, cols: &[(usize, usize)], forbidden: &HashSet<String>) -> EngineResult<()> {
    for &(t, c) in cols {
        if work.facts[t].fk_child[c] || work.data.rows(t) == 0 {
            continue;
        }
        if work.idx.tables[t].key_cols[c] {
            let mut used = column_atoms(work, t, c);
            // children per referencing foreign key, computed once before any change
            let mut kids: Vec<(usize, usize, Vec<Vec<usize>>)> = Vec::new();
            for f in work.facts[t].referenced_by[c].clone() {
                let fk = work.idx.fks[f].clone();
                let pos = fk.ref_cols.iter().position(|&x| x == c).unwrap_or(0);
                let rows = work.data.rows(t);
                let lists = work.with_ctx(|ctx| {
                    let ch = ctx.children(f);
                    (0..rows).map(|r| ch.of(r).iter().map(|&x| x as usize).collect()).collect()
                })?;
                kids.push((fk.table, fk.cols[pos], lists));
            }
            for r in 0..work.data.rows(t) {
                work.deadline.tick()?;
                if work.data.value(t, r, c).is_null() {
                    continue;
                }
                let v = unused_key(work, t, c, &mut used, forbidden).ok_or_else(|| unsynthesizable(work, t, c, "a sensitive key"))?;
                work.raw_set(t, r, c, Some(v.clone()));
                for (ct, cc, lists) in &kids {
                    for &k in &lists[r] {
                        if work.facts[*ct].referenced_by[*cc].is_empty() {
                            work.raw_set(*ct, k, *cc, Some(v.clone()));
                        } else {
                            work.replace_key_cell(*ct, k, *cc, v.clone(), 1)?;
                        }
                    }
                }
            }
        } else {
            for r in 0..work.data.rows(t) {
                work.deadline.tick()?;
                if work.data.value(t, r, c).is_null() {
                    continue;
                }
                let mut replacement = None;
                for salt in 0..16 {
                    if let Some(v) = work.gen.value(work.idx, t, c, r, 0x5e00 + salt) {
                        if !cell_text(&v).is_some_and(|s| forbidden.contains(&s)) {
                            replacement = Some(v);
                            break;
                        }
                    }
                }
                let v = match replacement {
                    Some(v) => v,
                    None if !work.idx.tables[t].not_null[c] => FixtureValue::Null,
                    None => return Err(unsynthesizable(work, t, c, "a sensitive value")),
                };
                work.raw_set(t, r, c, Some(v));
            }
        }
    }
    work.commit();
    Ok(())
}

/// Replace every cell whose text equals a forbidden value.
pub fn scrub_forbidden(work: &mut Work, forbidden: &HashSet<String>) -> EngineResult<()> {
    if forbidden.is_empty() {
        return Ok(());
    }
    let is_forbidden = |v: &FixtureValue| cell_text(v).is_some_and(|s| forbidden.contains(&s));
    for t in 0..work.idx.tables.len() {
        for c in 0..work.idx.ncols(t) {
            if work.facts[t].fk_child[c] {
                continue;
            }
            let mut used: Option<HashSet<KeyAtom>> = None;
            for r in 0..work.data.rows(t) {
                work.deadline.tick()?;
                if !is_forbidden(work.data.value(t, r, c)) {
                    continue;
                }
                if work.idx.tables[t].key_cols[c] {
                    if used.is_none() {
                        used = Some(column_atoms(work, t, c));
                    }
                    let set = used.as_mut().expect("initialized above");
                    let v = unused_key(work, t, c, set, forbidden).ok_or_else(|| unsynthesizable(work, t, c, "a forbidden key"))?;
                    work.replace_key_cell(t, r, c, v, 0)?;
                } else {
                    let mut replacement = None;
                    for salt in 0..16 {
                        if let Some(v) = work.gen.value(work.idx, t, c, r, 0x7000 + salt) {
                            if !is_forbidden(&v) {
                                replacement = Some(v);
                                break;
                            }
                        }
                    }
                    let v = match replacement {
                        Some(v) => v,
                        None if !work.idx.tables[t].not_null[c] => FixtureValue::Null,
                        None => return Err(unsynthesizable(work, t, c, "a forbidden value")),
                    };
                    work.raw_set(t, r, c, Some(v));
                }
            }
        }
    }
    // reference columns follow their parents; anything left could not be replaced
    for t in 0..work.idx.tables.len() {
        for r in 0..work.data.rows(t) {
            for c in 0..work.idx.ncols(t) {
                if is_forbidden(work.data.value(t, r, c)) {
                    return Err(unsynthesizable(work, t, c, "a forbidden value"));
                }
            }
        }
    }
    work.commit();
    Ok(())
}
