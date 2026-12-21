// SPDX-License-Identifier: Apache-2.0
//! `reduce.next_candidate`: oracle-guided, dependency-aware delta debugging (§7.4, FR-29, T-08).
//!
//! The engine is stateless between calls: the complete search state is returned to the caller as
//! an opaque JSON object and passed back together with the oracle outcome of the proposed
//! candidate. Given the same inputs and outcomes the sequence of candidates is identical.
//!
//! Search:
//! 1. `R` = upward foreign-key closure of the roots (never removed). Removable rows `C` are the
//!    remaining reference rows.
//! 2. Row pass: ddmin over `C`. A *subset* test keeps one chunk plus its ancestors; a
//!    *complement* test removes one chunk together with every row that depends on it (down
//!    closure), so every candidate is closed under foreign keys by construction.
//! 3. Attribute pass: ddmin over simplifiable non-key attributes of the best candidate; removing
//!    a unit sets the attribute to the simplest valid value of its type (NULL, 0, '', false).
//!    Later row passes (after an attribute pass changed the candidate) start at single-unit
//!    granularity: one dependency-aware removal per remaining row.
//! 4. Passes alternate until a full row pass and a full attribute pass accept nothing: the result
//!    is then 1-minimal with respect to single dependency-aware row removals and single attribute
//!    simplifications (`one_minimal`). Exhausting `max_evaluations` returns the best-found
//!    candidate with `budget_exhausted`.
//!
//! `infra` outcomes never count as "failure disappeared": the same candidate is proposed again
//! (each retry consumes budget). `invalid` outcomes reject the candidate. Candidates already
//! evaluated are answered from the hash cache (`cache_hits`).

pub mod ddmin;

use std::collections::{BTreeMap, BTreeSet, HashMap};

use protocol::canonical::{content_hash_value, fixture_hash};
use protocol::checks::check_reduce_input;
use protocol::{
    BestCandidate, CandidateProposal, ColumnKind, Deadline, EngineFailure, EngineResult, Fixture, FixtureValue, JsonInt, ReduceCoverage,
    ReduceNextInput, ReduceNextResult, ReduceOutcome, ReduceStatus, Row, RowRef,
};
use rand_chacha::rand_core::{RngCore, SeedableRng};
use rand_chacha::ChaCha8Rng;
use serde::{Deserialize, Serialize};
use serde_json::Value;
use sha2::{Digest, Sha256};

use constraints::data::{load, resolve_roots, row_key, Loaded, RowGraph};
use constraints::eval::{has_aggregate, EvalCtx, Tri};
use constraints::schema::SchemaIndex;
use constraints::validate::evaluable_checks;
use constraints::values::check_type;

use ddmin::{Ddmin, Test};

const STATE_VERSION: u32 = 2;

#[derive(Debug, Clone, Copy, PartialEq, Eq, Serialize, Deserialize)]
#[serde(rename_all = "snake_case")]
enum Phase {
    Rows,
    Attrs,
    Done,
}

#[derive(Debug, Clone, PartialEq, Serialize, Deserialize)]
#[serde(deny_unknown_fields)]
struct Pending {
    hash: String,
    /// Canonical size of the pending candidate.
    bytes: u64,
    keep: Vec<u32>,
    simplified: Vec<(u32, u32)>,
    test: Test,
}

#[derive(Debug, Clone, PartialEq, Serialize, Deserialize)]
#[serde(deny_unknown_fields)]
struct ReduceState {
    v: u32,
    reference_hash: String,
    schema_hash: String,
    roots_hash: String,
    seed: JsonInt,
    phase: Phase,
    status: ReduceStatus,
    pass: u32,
    changed: bool,
    /// Removable rows of the best candidate (sorted global row ids).
    keep: Vec<u32>,
    /// Attributes simplified in the best candidate: (global row id, column index), sorted.
    simplified: Vec<(u32, u32)>,
    best_hash: String,
    best_bytes: u64,
    dd: Ddmin,
    /// Attribute units of the current attribute pass (dd units index this list).
    attr_units: Vec<(u32, u32)>,
    pending: Option<Pending>,
    cache: BTreeMap<String, ReduceOutcome>,
    tested_rows: BTreeSet<u32>,
    tested_attrs: BTreeSet<(u32, u32)>,
    evaluations: u64,
    cache_hits: u64,
}

fn corrupt(what: &str) -> EngineFailure {
    EngineFailure::invalid(format!("reduce state is corrupt: {what}"))
}

fn seeded_rng(seed: JsonInt, label: &str) -> ChaCha8Rng {
    let mut h = Sha256::new();
    h.update(b"bugclone-reduce/1\0");
    h.update(seed.to_le_bytes());
    h.update(label.as_bytes());
    let digest: [u8; 32] = h.finalize().into();
    ChaCha8Rng::from_seed(digest)
}

fn shuffle<T>(items: &mut [T], seed: JsonInt, label: &str) {
    if seed.0 == 0 || items.len() < 2 {
        return;
    }
    let mut rng = seeded_rng(seed, label);
    for i in (1..items.len()).rev() {
        let j = (rng.next_u64() % (i as u64 + 1)) as usize;
        items.swap(i, j);
    }
}

fn value_rank(v: &FixtureValue) -> u8 {
    match v {
        FixtureValue::Null => 0,
        FixtureValue::Bool(_) => 1,
        FixtureValue::Int(_) => 2,
        FixtureValue::Str(_) => 3,
    }
}

fn canonical_len(v: &FixtureValue) -> usize {
    let mut buf = Vec::new();
    protocol::canonical::write_fixture_value(v, &mut buf);
    buf.len()
}

/// Simplest valid value for a column, if the type has one.
fn simple_value(idx: &SchemaIndex, t: usize, c: usize) -> Option<FixtureValue> {
    let col = idx.column(t, c);
    let mut options = Vec::new();
    if !idx.tables[t].not_null[c] {
        options.push(FixtureValue::Null);
    }
    let k = col.ty.kind;
    if k.is_numeric() {
        options.push(FixtureValue::Int(0));
    } else if k.is_text() {
        options.push(FixtureValue::Str(String::new()));
    } else if k == ColumnKind::Boolean {
        options.push(FixtureValue::Bool(false));
    } else if k == ColumnKind::Enum {
        if let Some(first) = col.ty.enum_values.as_ref().and_then(|v| v.first()) {
            options.push(FixtureValue::Str(first.clone()));
        }
    }
    options.into_iter().filter(|v| v.is_null() || check_type(&col.ty, v).is_ok()).min_by_key(|v| (canonical_len(v), value_rank(v)))
}

struct Ctx<'a, 's> {
    idx: &'a SchemaIndex<'s>,
    loaded: &'a Loaded<'a>,
    graph: &'a RowGraph,
    root_mark: Vec<bool>,
    deadline: &'a Deadline,
    checks: Vec<(usize, usize)>,
    row_checks_needed: bool,
    simple: Vec<Vec<Option<FixtureValue>>>,
}

impl Ctx<'_, '_> {
    fn locate(&self, gid: u32) -> (usize, usize) {
        self.graph.locate(gid as usize)
    }

    fn mark_of(&self, keep: &[u32]) -> Vec<bool> {
        let mut m = self.root_mark.clone();
        for &g in keep {
            m[g as usize] = true;
        }
        m
    }

    fn materialize(&self, keep: &[u32], simplified: &[(u32, u32)]) -> Fixture {
        let mark = self.mark_of(keep);
        let mut simp: HashMap<u32, Vec<u32>> = HashMap::new();
        for &(g, c) in simplified {
            simp.entry(g).or_default().push(c);
        }
        let mut tables = BTreeMap::new();
        for t in self.idx.tables_by_name() {
            let src = self.loaded.source[t];
            let mut rows: Vec<Row> = Vec::new();
            for (r, row) in src.iter().enumerate() {
                let g = self.graph.gid(t, r);
                if !mark[g] {
                    continue;
                }
                let mut row = row.clone();
                if let Some(cols) = simp.get(&(g as u32)) {
                    for &c in cols {
                        if let Some(v) = &self.simple[t][c as usize] {
                            row.insert(self.idx.column(t, c as usize).name.clone(), v.clone());
                        }
                    }
                }
                rows.push(row);
            }
            if !rows.is_empty() {
                tables.insert(self.idx.tables[t].name.clone(), rows);
            }
        }
        Fixture { tables, ..Default::default() }
    }

    /// Attribute units of a configuration: non-key, present, not yet simplest.
    fn attr_units(&self, keep: &[u32], simplified: &[(u32, u32)]) -> Vec<(u32, u32)> {
        let done: BTreeSet<(u32, u32)> = simplified.iter().copied().collect();
        let mark = self.mark_of(keep);
        let mut out = Vec::new();
        for (g, &m) in mark.iter().enumerate() {
            if !m {
                continue;
            }
            let (t, r) = self.locate(g as u32);
            for c in 0..self.idx.ncols(t) {
                let Some(simple) = &self.simple[t][c] else { continue };
                if done.contains(&(g as u32, c as u32)) || !self.loaded.data.present(t, r, c) {
                    continue;
                }
                let cur = self.loaded.data.value(t, r, c);
                if cur != simple && (canonical_len(simple), value_rank(simple)) < (canonical_len(cur), value_rank(cur)) {
                    out.push((g as u32, c as u32));
                }
            }
        }
        out
    }

    /// Constraints the reduction can break: CHECK predicates (all rows when they read other rows,
    /// otherwise only rows whose attributes changed).
    fn prevalidate(&self, fixture: &Fixture, changed_rows: &[(usize, usize)], attr_test: bool) -> EngineResult<bool> {
        if self.checks.is_empty() || (!attr_test && !self.row_checks_needed) {
            return Ok(true);
        }
        let cand = load(self.idx, fixture, self.deadline)?;
        let ctx = EvalCtx::new(self.idx, &cand.data, self.deadline);
        let changed_tables: BTreeSet<usize> = changed_rows.iter().map(|&(t, _)| t).collect();
        for &(t, k) in &self.checks {
            let pred = self.idx.def(t).checks[k].predicate.as_ref().expect("evaluable check");
            let global = has_aggregate(pred);
            if attr_test && !global && !changed_tables.contains(&t) {
                continue;
            }
            if !attr_test && !global {
                continue;
            }
            for r in 0..cand.data.rows(t) {
                self.deadline.tick()?;
                if ctx.eval_pred(Some((t, r)), pred) == Tri::False {
                    ctx.take_failure()?;
                    return Ok(false);
                }
            }
        }
        ctx.take_failure()?;
        Ok(true)
    }

    fn removed_refs(&self, before: &[u32], after: &[u32]) -> Vec<RowRef> {
        let after: BTreeSet<u32> = after.iter().copied().collect();
        let mut gone: Vec<(String, usize, usize)> = before
            .iter()
            .filter(|g| !after.contains(g))
            .map(|&g| {
                let (t, r) = self.locate(g);
                (self.idx.tables[t].name.clone(), t, r)
            })
            .collect();
        gone.sort();
        gone.into_iter().map(|(name, t, r)| RowRef { table: name, key: row_key(self.idx, &self.loaded.data, t, r) }).collect()
    }
}

fn hash_json<T: Serialize>(v: &T) -> EngineResult<String> {
    let value = serde_json::to_value(v).map_err(|_| EngineFailure::internal("failed to serialize input for hashing"))?;
    Ok(content_hash_value(&value))
}

/// One step of the reduction loop.
pub fn reduce_next(inp: &ReduceNextInput, deadline: &Deadline) -> EngineResult<ReduceNextResult> {
    check_reduce_input(inp)?;
    let idx = SchemaIndex::new(&inp.schema)?;
    let loaded = load(&idx, &inp.reference_fixture, deadline)?;
    loaded.require_known()?;
    let graph = RowGraph::build(&idx, &loaded.data, deadline)?;
    let roots = resolve_roots(&idx, &loaded.data, &graph, &inp.roots, deadline)?;
    let mut root_mark = vec![false; graph.total];
    graph.up_closure(roots, &mut root_mark);
    let checks = evaluable_checks(&idx);
    let row_checks_needed = checks.iter().any(|&(t, k)| idx.def(t).checks[k].predicate.as_ref().is_some_and(has_aggregate));
    let simple = (0..idx.tables.len())
        .map(|t| {
            (0..idx.ncols(t))
                .map(|c| {
                    let col = idx.column(t, c);
                    if idx.tables[t].key_cols[c] || col.is_generated() {
                        None
                    } else {
                        simple_value(&idx, t, c)
                    }
                })
                .collect()
        })
        .collect();
    let ctx = Ctx { idx: &idx, loaded: &loaded, graph: &graph, root_mark, deadline, checks, row_checks_needed, simple };

    let (reference_hash, _) = fixture_hash(&inp.reference_fixture);
    let schema_hash = hash_json(&inp.schema)?;
    let roots_hash = hash_json(&inp.roots)?;

    // The best fixture materialized while creating a fresh state, reused for the first answer.
    let mut fresh_best: Option<Fixture> = None;
    let mut st = match &inp.state {
        None => {
            if inp.last_result.is_some() {
                return Err(EngineFailure::invalid("last_result given without state"));
            }
            let mut keep: Vec<u32> = (0..graph.total).filter(|&g| !ctx.root_mark[g]).map(|g| g as u32).collect();
            keep.sort_unstable();
            let mut units = keep.clone();
            shuffle(&mut units, inp.seed, "rows/0");
            let best = ctx.materialize(&keep, &[]);
            let (best_hash, best_bytes) = fixture_hash(&best);
            fresh_best = Some(best);
            ReduceState {
                v: STATE_VERSION,
                reference_hash: reference_hash.clone(),
                schema_hash: schema_hash.clone(),
                roots_hash: roots_hash.clone(),
                seed: inp.seed,
                phase: Phase::Rows,
                status: ReduceStatus::Searching,
                pass: 0,
                changed: false,
                keep,
                simplified: Vec::new(),
                best_hash,
                best_bytes,
                dd: Ddmin::new(units),
                attr_units: Vec::new(),
                pending: None,
                cache: BTreeMap::new(),
                tested_rows: BTreeSet::new(),
                tested_attrs: BTreeSet::new(),
                evaluations: 0,
                cache_hits: 0,
            }
        }
        Some(map) => {
            let st: ReduceState = serde_json::from_value(Value::Object(map.clone())).map_err(|_| corrupt("unreadable"))?;
            if st.v != STATE_VERSION {
                return Err(corrupt("unsupported state version"));
            }
            if st.reference_hash != reference_hash || st.schema_hash != schema_hash || st.roots_hash != roots_hash || st.seed != inp.seed {
                return Err(EngineFailure::invalid(
                    "reduce state does not belong to this reduction (schema, reference fixture, roots or seed changed)",
                ));
            }
            let total = graph.total as u32;
            let gid_ok = |g: &u32| *g < total && !ctx.root_mark[*g as usize];
            let attr_ok = |(g, c): &(u32, u32)| *g < total && (*c as usize) < idx.ncols(graph.locate(*g as usize).0);
            if !st.keep.iter().all(gid_ok) || !st.simplified.iter().all(attr_ok) || !st.attr_units.iter().all(attr_ok) {
                return Err(corrupt("row or attribute reference out of range"));
            }
            let unit_limit = if st.phase == Phase::Attrs { st.attr_units.len() as u32 } else { total };
            if !st.dd.units.iter().all(|&u| u < unit_limit) {
                return Err(corrupt("unit out of range"));
            }
            st
        }
    };

    if st.phase == Phase::Done {
        return finish_result(&ctx, st, None, None);
    }

    if let Some(p) = st.pending.take() {
        let last = inp.last_result.as_ref().ok_or_else(|| EngineFailure::invalid("last_result is required: a candidate is pending"))?;
        if last.candidate_hash != p.hash {
            return Err(EngineFailure::invalid("last_result.candidate_hash does not match the pending candidate")
                .detail("expected", p.hash.clone()));
        }
        st.evaluations += 1;
        match last.outcome {
            ReduceOutcome::Infra => {
                if st.evaluations >= inp.max_evaluations {
                    return finish(&ctx, st, ReduceStatus::BudgetExhausted, None);
                }
                let fixture = ctx.materialize(&p.keep, &p.simplified);
                st.pending = Some(p);
                return finish_result(&ctx, st, Some(fixture), None);
            }
            ReduceOutcome::Matched => {
                st.cache.insert(p.hash.clone(), ReduceOutcome::Matched);
                accept(&mut st, p);
            }
            outcome @ (ReduceOutcome::NotMatched | ReduceOutcome::Invalid) => {
                st.cache.insert(p.hash.clone(), outcome);
                reject(&mut st, &p.test);
            }
        }
    } else if inp.last_result.is_some() {
        return Err(EngineFailure::invalid("last_result given but no candidate is pending"));
    }

    loop {
        deadline.check()?;
        if st.evaluations >= inp.max_evaluations {
            return finish(&ctx, st, ReduceStatus::BudgetExhausted, fresh_best.take());
        }
        let Some(test) = st.dd.current() else {
            match st.phase {
                Phase::Rows => {
                    if st.pass == 0 || st.changed {
                        let units = ctx.attr_units(&st.keep, &st.simplified);
                        let mut order: Vec<u32> = (0..units.len() as u32).collect();
                        shuffle(&mut order, inp.seed, &format!("attrs/{}", st.pass));
                        st.attr_units = units;
                        st.dd = Ddmin::new(order);
                        st.phase = Phase::Attrs;
                        st.changed = false;
                        continue;
                    }
                    return finish(&ctx, st, ReduceStatus::OneMinimal, fresh_best.take());
                }
                Phase::Attrs => {
                    if st.changed {
                        st.pass += 1;
                        let mut units = st.keep.clone();
                        shuffle(&mut units, inp.seed, &format!("rows/{}", st.pass));
                        // The rows were reduced by the earlier passes: re-check them one removal
                        // at a time (the 1-minimality certificate) instead of a ddmin from
                        // granularity 1, whose coarse chunks were already tried.
                        st.dd = Ddmin::singles(units);
                        st.attr_units.clear();
                        st.phase = Phase::Rows;
                        st.changed = false;
                        continue;
                    }
                    return finish(&ctx, st, ReduceStatus::OneMinimal, fresh_best.take());
                }
                Phase::Done => return finish_result(&ctx, st, None, fresh_best.take()),
            }
        };
        let (keep, simplified, changed_rows) = candidate_of(&ctx, &st, &test);
        if keep == st.keep && simplified == st.simplified {
            st.dd.reject();
            continue;
        }
        let fixture = ctx.materialize(&keep, &simplified);
        let (hash, bytes) = fixture_hash(&fixture);
        if hash == st.best_hash {
            st.dd.reject();
            continue;
        }
        if let Some(&cached) = st.cache.get(&hash) {
            st.cache_hits += 1;
            let p = Pending { hash, bytes, keep, simplified, test };
            if cached == ReduceOutcome::Matched {
                accept(&mut st, p);
            } else {
                reject(&mut st, &p.test);
            }
            continue;
        }
        if !ctx.prevalidate(&fixture, &changed_rows, st.phase == Phase::Attrs)? {
            st.cache.insert(hash, ReduceOutcome::Invalid);
            reject(&mut st, &test);
            continue;
        }
        st.pending = Some(Pending { hash, bytes, keep, simplified, test });
        return finish_result(&ctx, st, Some(fixture), fresh_best.take());
    }
}

/// Materialize a ddmin test into `(keep, simplified, changed attribute rows)`.
/// `(kept rows, simplified attributes, rows whose attributes changed)`.
type Materialized = (Vec<u32>, Vec<(u32, u32)>, Vec<(usize, usize)>);

fn candidate_of(ctx: &Ctx, st: &ReduceState, test: &Test) -> Materialized {
    match st.phase {
        Phase::Rows => {
            let keep = match test {
                Test::Subset { units } => {
                    let mut mark = ctx.root_mark.clone();
                    ctx.graph.up_closure(units.iter().map(|&u| u as usize), &mut mark);
                    st.keep.iter().copied().filter(|&g| mark[g as usize]).collect()
                }
                Test::Complement { units } => {
                    let within = ctx.mark_of(&st.keep);
                    let gone = ctx.graph.down_closure(units.iter().map(|&u| u as usize), &within);
                    st.keep.iter().copied().filter(|&g| !gone[g as usize]).collect()
                }
            };
            (keep, st.simplified.clone(), Vec::new())
        }
        Phase::Attrs => {
            let newly: Vec<(u32, u32)> = match test {
                Test::Subset { units } => {
                    let kept: BTreeSet<u32> = units.iter().copied().collect();
                    st.dd.units.iter().filter(|u| !kept.contains(u)).map(|&u| st.attr_units[u as usize]).collect()
                }
                Test::Complement { units } => units.iter().map(|&u| st.attr_units[u as usize]).collect(),
            };
            let changed: Vec<(usize, usize)> = newly.iter().map(|&(g, _)| ctx.locate(g)).collect();
            let mut simplified = st.simplified.clone();
            simplified.extend(newly);
            simplified.sort_unstable();
            simplified.dedup();
            (st.keep.clone(), simplified, changed)
        }
        Phase::Done => (st.keep.clone(), st.simplified.clone(), Vec::new()),
    }
}

fn accept(st: &mut ReduceState, p: Pending) {
    let was_subset = matches!(p.test, Test::Subset { .. });
    let remaining: Vec<u32> = match st.phase {
        Phase::Rows => {
            let keep: BTreeSet<u32> = p.keep.iter().copied().collect();
            st.dd.units.iter().copied().filter(|u| keep.contains(u)).collect()
        }
        _ => {
            let simp: BTreeSet<(u32, u32)> = p.simplified.iter().copied().collect();
            st.dd.units.iter().copied().filter(|&u| !simp.contains(&st.attr_units[u as usize])).collect()
        }
    };
    st.keep = p.keep;
    st.simplified = p.simplified;
    st.best_hash = p.hash;
    st.best_bytes = p.bytes;
    st.changed = true;
    st.tested_rows.clear();
    st.tested_attrs.clear();
    st.dd.accept(remaining, was_subset);
}

fn reject(st: &mut ReduceState, test: &Test) {
    if let Test::Complement { units } = test {
        if units.len() == 1 {
            match st.phase {
                Phase::Rows => {
                    st.tested_rows.insert(units[0]);
                }
                Phase::Attrs => {
                    st.tested_attrs.insert(st.attr_units[units[0] as usize]);
                }
                Phase::Done => {}
            }
        }
    }
    st.dd.reject();
}

fn finish(ctx: &Ctx, mut st: ReduceState, status: ReduceStatus, fresh_best: Option<Fixture>) -> EngineResult<ReduceNextResult> {
    st.phase = Phase::Done;
    st.status = status;
    st.pending = None;
    finish_result(ctx, st, None, fresh_best)
}

/// Build the answer. `fresh_best` is the best fixture materialized for a state created in this
/// call (still current: nothing can be accepted before the first evaluation); otherwise the best
/// fixture is materialized from the state. Hashes and sizes come from the state.
fn finish_result(
    ctx: &Ctx,
    st: ReduceState,
    candidate_fixture: Option<Fixture>,
    fresh_best: Option<Fixture>,
) -> EngineResult<ReduceNextResult> {
    let best_fixture = match fresh_best {
        Some(f) if st.simplified.is_empty() && st.evaluations == 0 => f,
        _ => ctx.materialize(&st.keep, &st.simplified),
    };
    let (best_hash, best_bytes) = (st.best_hash.clone(), st.best_bytes);
    let attr_units = ctx.attr_units(&st.keep, &st.simplified);
    let tested_rows = st.keep.iter().filter(|g| st.tested_rows.contains(g)).count() as u64;
    let tested_attrs = attr_units.iter().filter(|a| st.tested_attrs.contains(a)).count() as u64;
    let coverage =
        ReduceCoverage { tested_removals: tested_rows + tested_attrs, total_removals: st.keep.len() as u64 + attr_units.len() as u64 };
    let candidate = match (&st.pending, candidate_fixture) {
        (Some(p), Some(fixture)) => Some(CandidateProposal {
            candidate_hash: p.hash.clone(),
            row_count: fixture.row_count() as u64,
            bytes: p.bytes,
            removed: ctx.removed_refs(&st.keep, &p.keep),
            fixture,
        }),
        _ => None,
    };
    let done = st.phase == Phase::Done;
    let status = if done { st.status } else { ReduceStatus::Searching };
    let best =
        BestCandidate { candidate_hash: best_hash, row_count: best_fixture.row_count() as u64, bytes: best_bytes, fixture: best_fixture };
    let evaluations = st.evaluations;
    let cache_hits = st.cache_hits;
    let state = match serde_json::to_value(&st) {
        Ok(Value::Object(m)) => m,
        _ => return Err(EngineFailure::internal("failed to serialize reduce state")),
    };
    Ok(ReduceNextResult { state, candidate, done, status, best, coverage, evaluations, cache_hits })
}

/// Convenience used by tests and benchmarks: run the whole loop against an in-process oracle.
pub fn run_to_completion(
    base: &ReduceNextInput,
    deadline: &Deadline,
    mut oracle: impl FnMut(&Fixture) -> ReduceOutcome,
) -> EngineResult<ReduceNextResult> {
    let mut inp = base.clone();
    inp.state = None;
    inp.last_result = None;
    loop {
        let res = reduce_next(&inp, deadline)?;
        if res.done {
            return Ok(res);
        }
        let cand = res.candidate.as_ref().ok_or_else(|| EngineFailure::internal("searching step without candidate"))?;
        let outcome = oracle(&cand.fixture);
        inp.state = Some(res.state.clone());
        inp.last_result = Some(protocol::ReduceLastResult { candidate_hash: cand.candidate_hash.clone(), outcome });
    }
}
