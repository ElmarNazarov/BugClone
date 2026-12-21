// SPDX-License-Identifier: Apache-2.0
//! Mutable working dataset for synthesis with an undo log. Every edit goes through checks that
//! keep schema constraints intact (types, NOT NULL, primary keys, unique constraints and foreign
//! keys), so solver proposals can only violate CHECK constraints and predicates, which the solver
//! evaluates explicitly.

use std::collections::HashSet;

use protocol::{Deadline, EngineResult, FixtureValue};

use constraints::data::Dataset;
use constraints::eval::{EvalCtx, LinkCache, Scope, Tri};
use constraints::schema::SchemaIndex;
use constraints::values::{check_type, KeyAtom};
use constraints::SccAnalysis;

use crate::gen::Gen;

/// Recursion bound when adding parent rows for NOT NULL foreign keys.
const MAX_PARENT_DEPTH: u32 = 8;

#[derive(Debug, Clone)]
enum Change {
    Set { t: usize, r: usize, c: usize, old: Option<FixtureValue> },
    Add { t: usize },
    Remove { t: usize, r: usize, row: Vec<Option<FixtureValue>> },
}

/// Static per-table facts used by edit checks.
#[derive(Debug, Clone, Default)]
pub struct TableFacts {
    /// Column is a child column of some foreign key of this table.
    pub fk_child: Vec<bool>,
    /// Foreign keys (from any table) whose referenced columns include this column.
    pub referenced_by: Vec<Vec<usize>>,
    /// Primary key and unique column sets.
    pub key_sets: Vec<Vec<usize>>,
    /// Foreign keys of this table whose child columns are exactly a key set (one-to-one).
    pub one_to_one: HashSet<usize>,
}

pub fn table_facts(idx: &SchemaIndex) -> Vec<TableFacts> {
    let mut out: Vec<TableFacts> = idx
        .tables
        .iter()
        .enumerate()
        .map(|(t, info)| {
            let n = idx.ncols(t);
            let mut key_sets = Vec::new();
            if !info.pk.is_empty() {
                key_sets.push(info.pk.clone());
            }
            for (_, cols) in &info.uniques {
                key_sets.push(cols.clone());
            }
            TableFacts { fk_child: vec![false; n], referenced_by: vec![Vec::new(); n], key_sets, one_to_one: HashSet::new() }
        })
        .collect();
    for fk in &idx.fks {
        for &c in &fk.cols {
            out[fk.table].fk_child[c] = true;
        }
        for &c in &fk.ref_cols {
            out[fk.ref_table].referenced_by[c].push(fk.id);
        }
        let mut cols = fk.cols.clone();
        cols.sort_unstable();
        let exact = out[fk.table].key_sets.iter().any(|s| {
            let mut s = s.clone();
            s.sort_unstable();
            s == cols
        });
        if exact && !fk.is_self() {
            out[fk.table].one_to_one.insert(fk.id);
        }
    }
    out
}

pub struct Work<'a, 's> {
    pub idx: &'a SchemaIndex<'s>,
    pub analysis: &'a SccAnalysis,
    pub facts: Vec<TableFacts>,
    pub gen: Gen,
    pub deadline: &'a Deadline,
    pub data: Dataset<FixtureValue>,
    pub max_rows: usize,
    pub min_rows: Vec<usize>,
    pub evals: u64,
    /// Evaluation budget for the solver (the work stops improving once exceeded).
    pub max_evals: u64,
    links: LinkCache,
    log: Vec<Change>,
    next_ordinal: Vec<u64>,
}

impl<'a, 's> Work<'a, 's> {
    pub fn new(
        idx: &'a SchemaIndex<'s>,
        analysis: &'a SccAnalysis,
        gen: Gen,
        deadline: &'a Deadline,
        data: Dataset<FixtureValue>,
        max_rows: usize,
        min_rows: Vec<usize>,
    ) -> Self {
        let next_ordinal = data.tables.iter().map(|rows| rows.len() as u64 + 1).collect();
        Work {
            idx,
            analysis,
            facts: table_facts(idx),
            gen,
            deadline,
            data,
            max_rows,
            min_rows,
            evals: 0,
            max_evals: 200_000,
            links: LinkCache::default(),
            log: Vec::new(),
            next_ordinal,
        }
    }

    // ------------------------------------------------------------------ evaluation

    /// Run `f` with an evaluation context over the current data, reusing cached links.
    pub fn with_ctx<R>(&mut self, f: impl FnOnce(&EvalCtx<'a, '_, FixtureValue>) -> R) -> EngineResult<R> {
        self.deadline.tick()?;
        self.evals += 1;
        let links = std::mem::take(&mut self.links);
        let ctx = EvalCtx::new(self.idx, &self.data, self.deadline).with_links(links);
        let out = f(&ctx);
        let failure = ctx.take_failure();
        self.links = ctx.into_links();
        failure?;
        Ok(out)
    }

    pub fn eval(&mut self, scope: Scope, p: &protocol::Predicate) -> EngineResult<Tri> {
        self.with_ctx(|ctx| ctx.eval_pred(scope, p))
    }

    fn invalidate(&mut self) {
        self.links = LinkCache::default();
    }

    // ------------------------------------------------------------------ undo log

    pub fn mark(&self) -> usize {
        self.log.len()
    }

    pub fn undo_to(&mut self, mark: usize) {
        while self.log.len() > mark {
            let Some(ch) = self.log.pop() else { break };
            match ch {
                Change::Set { t, r, c, old } => {
                    if self.idx.tables[t].key_cols[c] {
                        self.invalidate();
                    }
                    self.data.tables[t][r][c] = old;
                }
                Change::Add { t } => {
                    self.data.tables[t].pop();
                    self.invalidate();
                }
                Change::Remove { t, r, row } => {
                    self.data.tables[t].insert(r, row);
                    self.invalidate();
                }
            }
        }
    }

    /// Forget the undo history (accepted edits become permanent).
    pub fn commit(&mut self) {
        self.log.clear();
    }

    // ------------------------------------------------------------------ raw edits

    pub fn total_rows(&self) -> usize {
        self.data.total_rows()
    }

    pub fn raw_set(&mut self, t: usize, r: usize, c: usize, v: Option<FixtureValue>) {
        if self.data.tables[t][r][c] == v {
            return;
        }
        if self.idx.tables[t].key_cols[c] {
            self.invalidate();
        }
        let old = std::mem::replace(&mut self.data.tables[t][r][c], v);
        self.log.push(Change::Set { t, r, c, old });
    }

    fn push_row(&mut self, t: usize) -> usize {
        let n = self.idx.ncols(t);
        self.data.tables[t].push(vec![None; n]);
        self.log.push(Change::Add { t });
        self.invalidate();
        self.data.tables[t].len() - 1
    }

    // ------------------------------------------------------------------ constraint-aware edits

    fn atoms(&self, t: usize, r: usize, cols: &[usize], over: Option<(usize, &FixtureValue)>) -> Option<Vec<KeyAtom>> {
        let mut out = Vec::with_capacity(cols.len());
        for &c in cols {
            let v = match over {
                Some((oc, ov)) if oc == c => ov,
                _ => self.data.value(t, r, c),
            };
            if v.is_null() {
                return None;
            }
            out.push(constraints::values::key_atom(self.idx.kind(t, c), v));
        }
        Some(out)
    }

    /// Would row `r` collide with another row on key set `cols` (with an optional override)?
    pub fn collides(&self, t: usize, r: usize, cols: &[usize], over: Option<(usize, &FixtureValue)>) -> bool {
        let Some(mine) = self.atoms(t, r, cols, over) else { return false };
        (0..self.data.rows(t)).any(|o| o != r && self.atoms(t, o, cols, None).as_ref() == Some(&mine))
    }

    /// Rows of the child table of `fk` that reference row `r` of its parent table.
    pub fn children_of(&mut self, fk: usize, r: usize) -> EngineResult<Vec<usize>> {
        self.with_ctx(|ctx| ctx.children(fk).of(r).iter().map(|&x| x as usize).collect())
    }

    fn has_children(&mut self, t: usize, r: usize, fks: &[usize]) -> EngineResult<bool> {
        for &f in fks {
            debug_assert_eq!(self.idx.fks[f].ref_table, t);
            if !self.children_of(f, r)?.is_empty() {
                return Ok(true);
            }
        }
        Ok(false)
    }

    /// Can cell `(t, r, c)` take `v` without breaking schema constraints?
    pub fn can_set(&mut self, t: usize, r: usize, c: usize, v: &FixtureValue) -> EngineResult<bool> {
        let col = self.idx.column(t, c);
        if col.is_generated() || self.facts[t].fk_child[c] {
            return Ok(false);
        }
        if v.is_null() {
            if self.idx.tables[t].not_null[c] {
                return Ok(false);
            }
        } else if check_type(&col.ty, v).is_err() {
            return Ok(false);
        }
        if self.data.value(t, r, c) == v && self.data.present(t, r, c) {
            return Ok(true);
        }
        let referenced = self.facts[t].referenced_by[c].clone();
        if !referenced.is_empty() && self.has_children(t, r, &referenced)? {
            return Ok(false);
        }
        for set in self.facts[t].key_sets.clone() {
            if set.contains(&c) && self.collides(t, r, &set, Some((c, v))) {
                return Ok(false);
            }
        }
        Ok(true)
    }

    /// Set a cell if allowed; returns whether the cell now holds `v`.
    pub fn try_set(&mut self, t: usize, r: usize, c: usize, v: FixtureValue) -> EngineResult<bool> {
        if !self.can_set(t, r, c, &v)? {
            return Ok(false);
        }
        self.raw_set(t, r, c, Some(v));
        Ok(true)
    }

    /// Point foreign key `fk` of child row `r` at `parent` (or NULL). Checks NOT NULL and key-set
    /// uniqueness of the child columns.
    pub fn link(&mut self, r: usize, fk: usize, parent: Option<usize>) -> EngineResult<bool> {
        let f = self.idx.fks[fk].clone();
        let t = f.table;
        let mut values = Vec::with_capacity(f.cols.len());
        for (i, &c) in f.cols.iter().enumerate() {
            let v = match parent {
                Some(p) => self.data.value(f.ref_table, p, f.ref_cols[i]).clone(),
                None => FixtureValue::Null,
            };
            if v.is_null() && self.idx.tables[t].not_null[c] {
                return Ok(false);
            }
            if !v.is_null() && check_type(&self.idx.column(t, c).ty, &v).is_err() {
                return Ok(false);
            }
            values.push((c, v));
        }
        if parent.is_some() && values.iter().any(|(_, v)| v.is_null()) {
            return Ok(false);
        }
        // children of this row that reference the columns being changed would be orphaned
        let mut referenced = Vec::new();
        for &(c, _) in &values {
            referenced.extend(self.facts[t].referenced_by[c].iter().copied());
        }
        if !referenced.is_empty() && self.has_children(t, r, &referenced)? {
            return Ok(false);
        }
        let m = self.mark();
        for (c, v) in values {
            self.raw_set(t, r, c, Some(v));
        }
        for set in self.facts[t].key_sets.clone() {
            if set.iter().any(|c| f.cols.contains(c)) && self.collides(t, r, &set, None) {
                self.undo_to(m);
                return Ok(false);
            }
        }
        Ok(true)
    }

    /// Key value for the next ordinal of table `t` (callers check uniqueness).
    pub fn next_key_value(&mut self, t: usize, c: usize) -> Option<FixtureValue> {
        let ord = self.next_ordinal[t];
        self.next_ordinal[t] += 1;
        self.gen.key_value(self.idx, t, c, ord)
    }

    /// Next unused key value for column `c` of table `t`.
    fn fresh_value(&mut self, t: usize, c: usize, r: usize, salt: u32) -> Option<FixtureValue> {
        let is_pk = self.idx.tables[t].pk.contains(&c);
        if !is_pk {
            if let Some(v) = self.gen.value(self.idx, t, c, r, salt) {
                if salt < 8 {
                    return Some(v);
                }
            }
        }
        let ord = self.next_ordinal[t];
        self.next_ordinal[t] += 1;
        self.gen.key_value(self.idx, t, c, ord)
    }

    /// Give row `r` unique values in every key set that collides, changing only non-FK columns.
    /// Returns false when a collision cannot be resolved.
    pub fn make_keys_unique(&mut self, t: usize, r: usize) -> bool {
        for set in self.facts[t].key_sets.clone() {
            let free: Vec<usize> = set.iter().copied().filter(|&c| !self.facts[t].fk_child[c]).collect();
            let mut attempts = 0u32;
            while self.collides(t, r, &set, None) {
                let Some(&c) = free.first() else { return false };
                attempts += 1;
                if attempts > 10_000 {
                    return false;
                }
                match self.fresh_value(t, c, r, attempts) {
                    Some(v) => self.raw_set(t, r, c, Some(v)),
                    None => return false,
                }
            }
        }
        true
    }

    /// Fill non-key, non-FK cells of row `r` with generated values (or copy them from `template`).
    fn fill_values(&mut self, t: usize, r: usize, template: Option<usize>) {
        for c in 0..self.idx.ncols(t) {
            if self.facts[t].fk_child[c] {
                continue;
            }
            let col = self.idx.column(t, c);
            if col.is_generated() {
                continue;
            }
            let v = if self.idx.tables[t].pk.contains(&c) {
                let ord = self.next_ordinal[t];
                self.next_ordinal[t] += 1;
                self.gen.key_value(self.idx, t, c, ord)
            } else if let Some(src) = template {
                self.data.tables[t][src][c].clone()
            } else {
                match self.gen.value(self.idx, t, c, r, 0) {
                    Some(v) => Some(v),
                    None if !self.idx.tables[t].not_null[c] => Some(FixtureValue::Null),
                    None => None,
                }
            };
            self.raw_set(t, r, c, v);
        }
    }

    /// Default parent row for a new child row.
    fn default_parent(&mut self, fk: usize, r: usize, depth: u32) -> EngineResult<Option<Option<usize>>> {
        let f = self.idx.fks[fk].clone();
        if f.is_self() {
            return Ok(Some(if r > 0 {
                Some(r - 1)
            } else if f.nullable {
                None
            } else {
                Some(r)
            }));
        }
        if f.nullable && self.analysis.is_back_edge(self.idx, fk) {
            return Ok(Some(None));
        }
        let pc = self.data.rows(f.ref_table);
        if self.facts[f.table].one_to_one.contains(&fk) {
            for p in 0..pc {
                if self.children_of(fk, p)?.is_empty() {
                    return Ok(Some(Some(p)));
                }
            }
        } else if pc > 0 {
            return Ok(Some(Some(r % pc)));
        }
        if f.nullable {
            return Ok(Some(None));
        }
        if depth >= MAX_PARENT_DEPTH {
            return Ok(None);
        }
        Ok(self.add_row(f.ref_table, None, depth + 1)?.map(Some))
    }

    /// Append a row with fresh keys, generated values (or values copied from `template`) and
    /// foreign keys pointing at existing parents (adding parents for NOT NULL references when a
    /// parent table is empty). Returns `None` (with no change) when it cannot be done.
    pub fn add_row(&mut self, t: usize, template: Option<usize>, depth: u32) -> EngineResult<Option<usize>> {
        if self.total_rows() >= self.max_rows {
            return Ok(None);
        }
        let m = self.mark();
        let r = self.push_row(t);
        self.fill_values(t, r, template);
        let fks = self.idx.tables[t].fks.clone();
        for fk in fks {
            let parent = match template {
                Some(src) if !self.facts[t].one_to_one.contains(&fk) => {
                    for c in self.idx.fks[fk].cols.clone() {
                        let v = self.data.tables[t][src][c].clone();
                        self.raw_set(t, r, c, v);
                    }
                    continue;
                }
                _ => match self.default_parent(fk, r, depth)? {
                    Some(p) => p,
                    None => {
                        self.undo_to(m);
                        return Ok(None);
                    }
                },
            };
            if !self.link(r, fk, parent)? {
                // try the remaining parents before giving up (composite keys made of references)
                let f = self.idx.fks[fk].clone();
                let mut linked = false;
                for p in 0..self.data.rows(f.ref_table) {
                    if Some(p) != parent && self.link(r, fk, Some(p))? {
                        linked = true;
                        break;
                    }
                }
                if !(linked || f.nullable && self.link(r, fk, None)?) {
                    self.undo_to(m);
                    return Ok(None);
                }
            }
        }
        if !self.make_keys_unique(t, r) {
            self.undo_to(m);
            return Ok(None);
        }
        Ok(Some(r))
    }

    /// Remove row `r` if nothing references it and the table keeps its minimum row count.
    pub fn remove_row(&mut self, t: usize, r: usize) -> EngineResult<bool> {
        if self.data.rows(t) <= self.min_rows[t] {
            return Ok(false);
        }
        let incoming = self.idx.tables[t].incoming.clone();
        for f in incoming {
            let ch = self.children_of(f, r)?;
            if ch.iter().any(|&c| !(self.idx.fks[f].is_self() && c == r)) {
                return Ok(false);
            }
        }
        let row = self.data.tables[t].remove(r);
        self.log.push(Change::Remove { t, r, row });
        self.invalidate();
        Ok(true)
    }

    /// Replace a key cell and update every child reference to it (recursively for keys that are
    /// themselves referenced). Used by the privacy pass.
    pub fn replace_key_cell(&mut self, t: usize, r: usize, c: usize, new: FixtureValue, depth: u32) -> EngineResult<()> {
        let referenced = self.facts[t].referenced_by[c].clone();
        let mut updates: Vec<(usize, usize, usize)> = Vec::new();
        for f in referenced {
            let fk = self.idx.fks[f].clone();
            let pos = fk.ref_cols.iter().position(|&x| x == c).unwrap_or(0);
            for child in self.children_of(f, r)? {
                updates.push((fk.table, child, fk.cols[pos]));
            }
        }
        self.raw_set(t, r, c, Some(new.clone()));
        if depth < MAX_PARENT_DEPTH {
            for (ct, cr, cc) in updates {
                if self.facts[ct].referenced_by[cc].is_empty() {
                    self.raw_set(ct, cr, cc, Some(new.clone()));
                } else {
                    self.replace_key_cell(ct, cr, cc, new.clone(), depth + 1)?;
                }
            }
        }
        Ok(())
    }
}
