// SPDX-License-Identifier: Apache-2.0
//! Predicate DSL evaluation with SQL three-valued logic (§7.5 "Compile predicates").
//!
//! Semantics (documented in the engine README):
//! * `col` reads the scope row, or a parent row reached from the scope table through the shortest
//!   chain of foreign keys (ties: lowest foreign-key declaration order). Unreachable -> unsupported.
//! * `agg` aggregates child rows of `table` whose foreign key `via_fk` references the anchor row
//!   (the scope row, or the parent the scope reaches in `via_fk.ref_table`). `sum` over no rows is
//!   0, `count` counts rows (or non-null values of `column`), `min`/`max` over no rows are NULL.
//! * `arith` is exact decimal arithmetic; `len` counts characters.
//! * `cmp`/`in` follow SQL NULL semantics; `regex` uses search semantics on values of at most
//!   `max_length` characters (longer values -> unknown).
//! * `unique` with a scope row of the same table: that row's tuple occurs once (NULLs distinct);
//!   otherwise: the whole table has no duplicate tuple.
//! * `transition`: rows of `table` are grouped by the columns of its first foreign key and ordered
//!   by primary key; the first row of a group must hold a known state, every later row must form
//!   an allowed `(previous, current)` pair. Scope rows of other tables test every row.
//! * `not` negates the conjunction of its arguments.
//! * A scoped predicate holds for a row only when it evaluates to TRUE; CHECK constraints fail
//!   only when they evaluate to FALSE (SQL CHECK semantics).

use std::borrow::Borrow;
use std::cell::RefCell;
use std::cmp::Ordering;
use std::collections::{HashMap, HashSet, VecDeque};
use std::rc::Rc;

use protocol::{AggFn, ArithOp, CmpOp, Deadline, EngineFailure, EngineResult, Expr, FixtureValue, Predicate, Quantifier, ScopedPredicate};
use regex::{Regex, RegexBuilder};

use crate::data::{fk_links, key_of, Csr, Dataset};
use crate::schema::SchemaIndex;
use crate::values::{as_num, col_val, compare, key_atom, key_map, lit_val, parse_timestamp, Dec, KeyAtom, KeyMap, Temporal, Val};

#[derive(Debug, Clone, Copy, PartialEq, Eq, Hash)]
pub enum Tri {
    True,
    False,
    Unknown,
}

impl Tri {
    pub fn from_bool(b: bool) -> Tri {
        if b {
            Tri::True
        } else {
            Tri::False
        }
    }

    #[allow(clippy::should_implement_trait)] // reads like the SQL operator it models
    pub fn not(self) -> Tri {
        match self {
            Tri::True => Tri::False,
            Tri::False => Tri::True,
            Tri::Unknown => Tri::Unknown,
        }
    }

    pub fn and(self, o: Tri) -> Tri {
        match (self, o) {
            (Tri::False, _) | (_, Tri::False) => Tri::False,
            (Tri::True, Tri::True) => Tri::True,
            _ => Tri::Unknown,
        }
    }

    pub fn or(self, o: Tri) -> Tri {
        match (self, o) {
            (Tri::True, _) | (_, Tri::True) => Tri::True,
            (Tri::False, Tri::False) => Tri::False,
            _ => Tri::Unknown,
        }
    }
}

/// Why a predicate cannot be evaluated against a schema.
#[derive(Debug, Clone, PartialEq, Eq)]
pub enum PredIssue {
    /// References a table, column or foreign key the schema does not declare.
    Schema(String),
    /// Well-formed but outside the supported subset (e.g. unreachable column).
    Unsupported(String),
    /// Malformed (bad regex, unparseable date bound, missing aggregate column).
    Invalid(String),
}

impl PredIssue {
    pub fn message(&self) -> &str {
        match self {
            PredIssue::Schema(m) | PredIssue::Unsupported(m) | PredIssue::Invalid(m) => m,
        }
    }

    pub fn into_failure(self, predicate_id: &str) -> EngineFailure {
        let f = match &self {
            PredIssue::Schema(m) => EngineFailure::schema(format!("predicate {predicate_id}: {m}")),
            PredIssue::Unsupported(m) => EngineFailure::unsupported(format!("predicate {predicate_id}: {m}")),
            PredIssue::Invalid(m) => EngineFailure::invalid(format!("predicate {predicate_id}: {m}")),
        };
        f.detail("predicate_id", predicate_id.to_string())
    }
}

pub type Scope = Option<(usize, usize)>;

pub fn compile_regex(pattern: &str) -> Result<Regex, PredIssue> {
    RegexBuilder::new(pattern).size_limit(1 << 20).dfa_size_limit(1 << 20).build().map_err(|e| match e {
        regex::Error::CompiledTooBig(_) => PredIssue::Unsupported("regex is too complex".into()),
        _ => PredIssue::Invalid("regex pattern does not compile".into()),
    })
}

/// Shortest chain of foreign keys from table `from` to table `to` (child -> parent direction).
pub fn fk_path(idx: &SchemaIndex, from: usize, to: usize) -> Option<Vec<usize>> {
    if from == to {
        return Some(Vec::new());
    }
    let mut prev: HashMap<usize, (usize, usize)> = HashMap::new();
    let mut seen = HashSet::from([from]);
    let mut q = VecDeque::from([from]);
    while let Some(t) = q.pop_front() {
        for &f in &idx.tables[t].fks {
            let p = idx.fks[f].ref_table;
            if seen.insert(p) {
                prev.insert(p, (t, f));
                if p == to {
                    let mut path = Vec::new();
                    let mut cur = to;
                    while cur != from {
                        let (pt, pf) = prev[&cur];
                        path.push(pf);
                        cur = pt;
                    }
                    path.reverse();
                    return Some(path);
                }
                q.push_back(p);
            }
        }
    }
    None
}

fn first_table_ref(idx: &SchemaIndex, p: &Predicate) -> Option<usize> {
    fn in_expr(idx: &SchemaIndex, e: &Expr) -> Option<usize> {
        match e {
            Expr::Col(c) => idx.table(&c.table),
            Expr::Agg(a) => {
                let t = idx.table(&a.table)?;
                let f = idx.fk_on(t, &a.via_fk)?;
                Some(idx.fks[f].ref_table)
            }
            Expr::Arith(a) => in_expr(idx, &a.left).or_else(|| in_expr(idx, &a.right)),
            Expr::Len(l) => in_expr(idx, &l.arg),
            Expr::Lit(_) => None,
        }
    }
    match p {
        Predicate::Cmp(c) => in_expr(idx, &c.left).or_else(|| in_expr(idx, &c.right)),
        Predicate::In(i) => in_expr(idx, &i.expr),
        Predicate::Regex(r) => in_expr(idx, &r.expr),
        Predicate::IsNull(n) | Predicate::NotNull(n) => in_expr(idx, &n.expr),
        Predicate::DateRange(d) => in_expr(idx, &d.expr),
        Predicate::Unique(_) | Predicate::Transition(_) => None,
        Predicate::And(b) | Predicate::Or(b) | Predicate::Not(b) => b.args.iter().find_map(|a| first_table_ref(idx, a)),
    }
}

/// Scope table of a scoped predicate: explicit, else the first table a column/aggregate reads.
pub fn scope_of(idx: &SchemaIndex, sp: &ScopedPredicate) -> Result<Option<usize>, PredIssue> {
    match &sp.scope_table {
        Some(name) => idx.table(name).map(Some).ok_or_else(|| PredIssue::Schema(format!("scope table {name} is not part of the schema"))),
        None => Ok(first_table_ref(idx, &sp.predicate)),
    }
}

fn analyze_expr(idx: &SchemaIndex, scope: Option<usize>, e: &Expr) -> Result<(), PredIssue> {
    match e {
        Expr::Lit(_) => Ok(()),
        Expr::Col(c) => {
            let t = idx.table(&c.table).ok_or_else(|| PredIssue::Schema(format!("unknown table {}", c.table)))?;
            idx.col(t, &c.column).ok_or_else(|| PredIssue::Schema(format!("unknown column {}.{}", c.table, c.column)))?;
            let s = scope.ok_or_else(|| PredIssue::Unsupported(format!("column {}.{} needs a scope table", c.table, c.column)))?;
            if fk_path(idx, s, t).is_none() {
                return Err(PredIssue::Unsupported(format!(
                    "column {}.{} is not reachable from scope table {} through foreign keys",
                    c.table, c.column, idx.tables[s].name
                )));
            }
            Ok(())
        }
        Expr::Agg(a) => {
            let t = idx.table(&a.table).ok_or_else(|| PredIssue::Schema(format!("unknown table {}", a.table)))?;
            let f = idx.fk_on(t, &a.via_fk).ok_or_else(|| PredIssue::Schema(format!("unknown foreign key {} on {}", a.via_fk, a.table)))?;
            match &a.column {
                Some(col) => {
                    idx.col(t, col).ok_or_else(|| PredIssue::Schema(format!("unknown column {}.{col}", a.table)))?;
                }
                None if a.func != AggFn::Count => {
                    return Err(PredIssue::Invalid(format!("aggregate over {} needs a column", a.table)));
                }
                None => {}
            }
            let anchor = idx.fks[f].ref_table;
            let s = scope.ok_or_else(|| PredIssue::Unsupported(format!("aggregate over {} needs a scope table", a.table)))?;
            if fk_path(idx, s, anchor).is_none() {
                return Err(PredIssue::Unsupported(format!(
                    "aggregate anchor {} is not reachable from scope table {}",
                    idx.tables[anchor].name, idx.tables[s].name
                )));
            }
            Ok(())
        }
        Expr::Arith(a) => {
            analyze_expr(idx, scope, &a.left)?;
            analyze_expr(idx, scope, &a.right)
        }
        Expr::Len(l) => analyze_expr(idx, scope, &l.arg),
    }
}

/// Static check that a predicate can be evaluated with scope table `scope`.
pub fn analyze_predicate(idx: &SchemaIndex, scope: Option<usize>, p: &Predicate) -> Result<(), PredIssue> {
    match p {
        Predicate::Cmp(c) => {
            analyze_expr(idx, scope, &c.left)?;
            analyze_expr(idx, scope, &c.right)
        }
        Predicate::In(i) => analyze_expr(idx, scope, &i.expr),
        Predicate::Regex(r) => {
            compile_regex(&r.pattern)?;
            analyze_expr(idx, scope, &r.expr)
        }
        Predicate::IsNull(n) | Predicate::NotNull(n) => analyze_expr(idx, scope, &n.expr),
        Predicate::Unique(u) => {
            let t = idx.table(&u.table).ok_or_else(|| PredIssue::Schema(format!("unknown table {}", u.table)))?;
            for c in &u.columns {
                idx.col(t, c).ok_or_else(|| PredIssue::Schema(format!("unknown column {}.{c}", u.table)))?;
            }
            Ok(())
        }
        Predicate::DateRange(d) => {
            for b in [&d.min, &d.max].into_iter().flatten() {
                if parse_timestamp(b).is_none() {
                    return Err(PredIssue::Invalid("date_range bound is not an ISO-8601 date or timestamp".into()));
                }
            }
            analyze_expr(idx, scope, &d.expr)
        }
        Predicate::Transition(tp) => {
            let t = idx.table(&tp.table).ok_or_else(|| PredIssue::Schema(format!("unknown table {}", tp.table)))?;
            idx.col(t, &tp.column).ok_or_else(|| PredIssue::Schema(format!("unknown column {}.{}", tp.table, tp.column)))?;
            Ok(())
        }
        Predicate::And(b) | Predicate::Or(b) | Predicate::Not(b) => {
            for a in &b.args {
                analyze_predicate(idx, scope, a)?;
            }
            Ok(())
        }
    }
}

/// Static check of a scoped predicate; returns its effective scope table.
pub fn analyze_scoped(idx: &SchemaIndex, sp: &ScopedPredicate) -> Result<Option<usize>, PredIssue> {
    let scope = scope_of(idx, sp)?;
    analyze_predicate(idx, scope, &sp.predicate)?;
    Ok(scope)
}

/// Does the predicate contain an aggregate (it then depends on other rows)?
pub fn has_aggregate(p: &Predicate) -> bool {
    fn e(x: &Expr) -> bool {
        match x {
            Expr::Agg(_) => true,
            Expr::Arith(a) => e(&a.left) || e(&a.right),
            Expr::Len(l) => e(&l.arg),
            _ => false,
        }
    }
    match p {
        Predicate::Cmp(c) => e(&c.left) || e(&c.right),
        Predicate::In(i) => e(&i.expr),
        Predicate::Regex(r) => e(&r.expr),
        Predicate::IsNull(n) | Predicate::NotNull(n) => e(&n.expr),
        Predicate::DateRange(d) => e(&d.expr),
        Predicate::Unique(_) | Predicate::Transition(_) => true,
        Predicate::And(b) | Predicate::Or(b) | Predicate::Not(b) => b.args.iter().any(has_aggregate),
    }
}

fn cmp_holds(op: CmpOp, ord: Ordering) -> bool {
    match op {
        CmpOp::Eq => ord == Ordering::Equal,
        CmpOp::Ne => ord != Ordering::Equal,
        CmpOp::Lt => ord == Ordering::Less,
        CmpOp::Le => ord != Ordering::Greater,
        CmpOp::Gt => ord == Ordering::Greater,
        CmpOp::Ge => ord != Ordering::Less,
    }
}

pub fn cmp_tri(op: CmpOp, a: &Val, b: &Val) -> Tri {
    match compare(a, b) {
        Some(o) => Tri::from_bool(cmp_holds(op, o)),
        None => Tri::Unknown,
    }
}

fn cell_text(v: &FixtureValue) -> Option<String> {
    v.text()
}

type FkPath = Rc<Vec<usize>>;
type KeyCounts = Rc<KeyMap<u32>>;

/// Foreign-key row links of a dataset. They stay valid while key columns and the set of rows are
/// unchanged, so callers that only edit non-key cells can carry them between contexts.
#[derive(Debug, Clone, Default)]
pub struct LinkCache {
    pub parents: HashMap<usize, Rc<Csr>>,
    pub children: HashMap<usize, Rc<Csr>>,
}

/// Evaluation context with lazily built row indexes. Indexes reflect the dataset at construction
/// time; build a new context after mutating data.
pub struct EvalCtx<'s, 'd, V> {
    pub idx: &'s SchemaIndex<'s>,
    pub data: &'d Dataset<V>,
    deadline: &'d Deadline,
    parent_links: RefCell<HashMap<usize, Rc<Csr>>>,
    child_links: RefCell<HashMap<usize, Rc<Csr>>>,
    paths: RefCell<HashMap<(usize, usize), Option<FkPath>>>,
    regexes: RefCell<HashMap<String, Option<Rc<Regex>>>>,
    uniques: RefCell<HashMap<(usize, Vec<usize>), KeyCounts>>,
    predecessors: RefCell<HashMap<usize, Rc<Vec<Option<u32>>>>>,
    failure: RefCell<Option<EngineFailure>>,
}

impl<'s, 'd, V: Borrow<FixtureValue>> EvalCtx<'s, 'd, V> {
    pub fn new(idx: &'s SchemaIndex<'s>, data: &'d Dataset<V>, deadline: &'d Deadline) -> Self {
        EvalCtx {
            idx,
            data,
            deadline,
            parent_links: RefCell::default(),
            child_links: RefCell::default(),
            paths: RefCell::default(),
            regexes: RefCell::default(),
            uniques: RefCell::default(),
            predecessors: RefCell::default(),
            failure: RefCell::default(),
        }
    }

    /// Reuse links computed by an earlier context over the same rows and key values.
    pub fn with_links(self, links: LinkCache) -> Self {
        *self.parent_links.borrow_mut() = links.parents;
        *self.child_links.borrow_mut() = links.children;
        self
    }

    /// Links computed so far, for reuse by a later context.
    pub fn into_links(self) -> LinkCache {
        LinkCache { parents: self.parent_links.into_inner(), children: self.child_links.into_inner() }
    }

    /// First deadline failure observed during evaluation (evaluation itself never errors).
    pub fn take_failure(&self) -> EngineResult<()> {
        match self.failure.borrow_mut().take() {
            Some(f) => Err(f),
            None => Ok(()),
        }
    }

    fn note(&self, r: EngineResult<()>) -> bool {
        if let Err(e) = r {
            let mut f = self.failure.borrow_mut();
            if f.is_none() {
                *f = Some(e);
            }
            false
        } else {
            true
        }
    }

    pub fn parents(&self, fk: usize) -> Rc<Csr> {
        if let Some(c) = self.parent_links.borrow().get(&fk) {
            return c.clone();
        }
        let built = match fk_links(self.idx, self.data, fk, self.deadline) {
            Ok(c) => c,
            Err(e) => {
                self.note(Err(e));
                Csr::from_pairs(self.data.rows(self.idx.fks[fk].table), Vec::new())
            }
        };
        let rc = Rc::new(built);
        self.parent_links.borrow_mut().insert(fk, rc.clone());
        rc
    }

    pub fn children(&self, fk: usize) -> Rc<Csr> {
        if let Some(c) = self.child_links.borrow().get(&fk) {
            return c.clone();
        }
        let parents = self.parents(fk);
        let rc = Rc::new(parents.transpose(self.data.rows(self.idx.fks[fk].ref_table)));
        self.child_links.borrow_mut().insert(fk, rc.clone());
        rc
    }

    fn path(&self, from: usize, to: usize) -> Option<Rc<Vec<usize>>> {
        if let Some(p) = self.paths.borrow().get(&(from, to)) {
            return p.clone();
        }
        let p = fk_path(self.idx, from, to).map(Rc::new);
        self.paths.borrow_mut().insert((from, to), p.clone());
        p
    }

    /// Row of `target` reached from the scope row (first matching parent along the path).
    pub fn resolve_row(&self, scope: Scope, target: usize) -> Option<usize> {
        let (t, r) = scope?;
        let path = self.path(t, target)?;
        let mut row = r;
        for &f in path.iter() {
            let links = self.parents(f);
            row = *links.of(row).first()? as usize;
        }
        Some(row)
    }

    fn regex(&self, pattern: &str) -> Option<Rc<Regex>> {
        if let Some(r) = self.regexes.borrow().get(pattern) {
            return r.clone();
        }
        let r = compile_regex(pattern).ok().map(Rc::new);
        self.regexes.borrow_mut().insert(pattern.to_string(), r.clone());
        r
    }

    pub fn eval_expr(&self, scope: Scope, e: &Expr) -> Val<'s> {
        match e {
            Expr::Lit(l) => lit_val(&l.value),
            Expr::Col(c) => {
                let (Some(t), Some(_)) = (self.idx.table(&c.table), scope) else { return Val::Null };
                let Some(col) = self.idx.col(t, &c.column) else { return Val::Null };
                match self.resolve_row(scope, t) {
                    Some(r) => col_val(&self.idx.column(t, col).ty, self.data.value(t, r, col)),
                    None => Val::Null,
                }
            }
            Expr::Agg(a) => self.eval_agg(scope, a),
            Expr::Arith(a) => {
                let l = self.eval_expr(scope, &a.left);
                let r = self.eval_expr(scope, &a.right);
                match (l, r) {
                    (Val::Null, _) | (_, Val::Null) => Val::Null,
                    (l, r) => match (as_num(&l), as_num(&r)) {
                        (Some(x), Some(y)) => {
                            let res = match a.op {
                                ArithOp::Add => x.add(y),
                                ArithOp::Sub => x.sub(y),
                                ArithOp::Mul => x.mul(y),
                            };
                            res.map(Val::Num).unwrap_or(Val::Opaque)
                        }
                        _ => Val::Opaque,
                    },
                }
            }
            Expr::Len(l) => match self.eval_expr(scope, &l.arg) {
                Val::Null => Val::Null,
                v => match v.text() {
                    Some(s) => Val::Num(Dec::from_i64(s.chars().count() as i64)),
                    None => Val::Opaque,
                },
            },
        }
    }

    /// Child rows (of the aggregate table) linked to the anchor row of `via_fk`.
    pub fn agg_children(&self, scope: Scope, table: usize, fk: usize) -> Option<Vec<usize>> {
        let anchor_t = self.idx.fks[fk].ref_table;
        let anchor = self.resolve_row(scope, anchor_t)?;
        let ch = self.children(fk);
        let _ = table;
        Some(ch.of(anchor).iter().map(|&c| c as usize).collect())
    }

    fn eval_agg(&self, scope: Scope, a: &protocol::AggExpr) -> Val<'s> {
        let Some(t) = self.idx.table(&a.table) else { return Val::Null };
        let Some(fk) = self.idx.fk_on(t, &a.via_fk) else { return Val::Null };
        let Some(rows) = self.agg_children(scope, t, fk) else { return Val::Null };
        let col = a.column.as_ref().and_then(|c| self.idx.col(t, c));
        let vals = || {
            rows.iter().filter_map(move |&r| {
                let c = col?;
                let v = col_val(&self.idx.column(t, c).ty, self.data.value(t, r, c));
                if v.is_null() {
                    None
                } else {
                    Some(v)
                }
            })
        };
        match a.func {
            AggFn::Count => {
                let n = if col.is_some() { vals().count() } else { rows.len() };
                Val::Num(Dec::from_i64(n as i64))
            }
            AggFn::Sum => {
                let mut acc = Dec::ZERO;
                for v in vals() {
                    match v {
                        Val::Num(d) => match acc.add(d) {
                            Some(s) => acc = s,
                            None => return Val::Opaque,
                        },
                        _ => return Val::Opaque,
                    }
                }
                Val::Num(acc)
            }
            AggFn::Min | AggFn::Max => {
                let mut best: Option<Val<'s>> = None;
                for v in vals() {
                    best = match best {
                        None => Some(v),
                        Some(b) => match compare(&v, &b) {
                            Some(o) => {
                                let take = if a.func == AggFn::Min { o == Ordering::Less } else { o == Ordering::Greater };
                                Some(if take { v } else { b })
                            }
                            None => return Val::Opaque,
                        },
                    };
                }
                best.unwrap_or(Val::Null)
            }
        }
    }

    fn unique_counts(&self, t: usize, cols: &[usize]) -> KeyCounts {
        let key = (t, cols.to_vec());
        if let Some(m) = self.uniques.borrow().get(&key) {
            return m.clone();
        }
        let mut m: KeyMap<u32> = key_map(self.data.rows(t));
        for r in 0..self.data.rows(t) {
            if !self.note(self.deadline.tick()) {
                break;
            }
            if let Some(k) = key_of(self.idx, self.data, t, r, cols, t, cols) {
                *m.entry(k).or_default() += 1;
            }
        }
        let rc = Rc::new(m);
        self.uniques.borrow_mut().insert(key, rc.clone());
        rc
    }

    /// Previous row of each row in its transition group (`None` for the first row of a group).
    pub fn predecessors(&self, t: usize) -> Rc<Vec<Option<u32>>> {
        if let Some(p) = self.predecessors.borrow().get(&t) {
            return p.clone();
        }
        let n = self.data.rows(t);
        let group_cols: Vec<usize> = self.idx.tables[t].fks.first().map(|&f| self.idx.fks[f].cols.clone()).unwrap_or_default();
        let pk = &self.idx.tables[t].pk;
        let mut keyed: Vec<(Vec<KeyAtom>, Vec<KeyAtom>, usize)> = (0..n)
            .map(|r| {
                let g = group_cols.iter().map(|&c| key_atom(self.idx.kind(t, c), self.data.value(t, r, c))).collect();
                let o = pk.iter().map(|&c| key_atom(self.idx.kind(t, c), self.data.value(t, r, c))).collect();
                (g, o, r)
            })
            .collect();
        keyed.sort();
        let mut pred = vec![None; n];
        for w in keyed.windows(2) {
            if w[0].0 == w[1].0 {
                pred[w[1].2] = Some(w[0].2 as u32);
            }
        }
        let rc = Rc::new(pred);
        self.predecessors.borrow_mut().insert(t, rc.clone());
        rc
    }

    fn transition_row(&self, tp: &protocol::TransitionPred, t: usize, c: usize, r: usize) -> Tri {
        let Some(cur) = cell_text(self.data.value(t, r, c)) else { return Tri::Unknown };
        let preds = self.predecessors(t);
        match preds[r] {
            None => Tri::from_bool(tp.allowed.iter().any(|(a, b)| *a == cur || *b == cur)),
            Some(p) => match cell_text(self.data.value(t, p as usize, c)) {
                None => Tri::Unknown,
                Some(prev) => Tri::from_bool(tp.allowed.iter().any(|(a, b)| *a == prev && *b == cur)),
            },
        }
    }

    pub fn eval_pred(&self, scope: Scope, p: &Predicate) -> Tri {
        match p {
            Predicate::Cmp(c) => cmp_tri(c.op, &self.eval_expr(scope, &c.left), &self.eval_expr(scope, &c.right)),
            Predicate::In(i) => {
                let v = self.eval_expr(scope, &i.expr);
                if v.is_null() {
                    return Tri::Unknown;
                }
                let mut unknown = false;
                for x in &i.values {
                    match compare(&v, &lit_val(x)) {
                        Some(Ordering::Equal) => return Tri::True,
                        Some(_) => {}
                        None => unknown = true,
                    }
                }
                if unknown {
                    Tri::Unknown
                } else {
                    Tri::False
                }
            }
            Predicate::Regex(rp) => {
                let v = self.eval_expr(scope, &rp.expr);
                let Some(text) = v.text() else { return Tri::Unknown };
                if text.chars().count() > rp.max_length as usize {
                    return Tri::Unknown;
                }
                match self.regex(&rp.pattern) {
                    Some(re) => Tri::from_bool(re.is_match(&text)),
                    None => Tri::Unknown,
                }
            }
            Predicate::IsNull(n) => Tri::from_bool(self.eval_expr(scope, &n.expr).is_null()),
            Predicate::NotNull(n) => Tri::from_bool(!self.eval_expr(scope, &n.expr).is_null()),
            Predicate::Unique(u) => {
                let Some(t) = self.idx.table(&u.table) else { return Tri::Unknown };
                let cols: Option<Vec<usize>> = u.columns.iter().map(|c| self.idx.col(t, c)).collect();
                let Some(cols) = cols else { return Tri::Unknown };
                let counts = self.unique_counts(t, &cols);
                match scope {
                    Some((st, r)) if st == t => match key_of(self.idx, self.data, t, r, &cols, t, &cols) {
                        None => Tri::True,
                        Some(k) => Tri::from_bool(counts.get(&k).copied().unwrap_or(0) <= 1),
                    },
                    _ => Tri::from_bool(counts.values().all(|&n| n <= 1)),
                }
            }
            Predicate::DateRange(d) => {
                let v = match self.eval_expr(scope, &d.expr) {
                    Val::Null => return Tri::Unknown,
                    Val::Time(t) => t,
                    Val::Str(s) => match parse_timestamp(&s) {
                        Some(n) => Temporal::Ts(n),
                        None => return Tri::Unknown,
                    },
                    _ => return Tri::Unknown,
                };
                let mut res = Tri::True;
                if let Some(min) = d.min.as_deref().and_then(parse_timestamp) {
                    res = res.and(match v.cmp_temporal(&Temporal::Ts(min)) {
                        Some(o) => Tri::from_bool(o != Ordering::Less),
                        None => Tri::Unknown,
                    });
                }
                if let Some(max) = d.max.as_deref().and_then(parse_timestamp) {
                    res = res.and(match v.cmp_temporal(&Temporal::Ts(max)) {
                        Some(o) => Tri::from_bool(o != Ordering::Greater),
                        None => Tri::Unknown,
                    });
                }
                res
            }
            Predicate::Transition(tp) => {
                let Some(t) = self.idx.table(&tp.table) else { return Tri::Unknown };
                let Some(c) = self.idx.col(t, &tp.column) else { return Tri::Unknown };
                match scope {
                    Some((st, r)) if st == t => self.transition_row(tp, t, c, r),
                    _ => {
                        let mut acc = Tri::True;
                        for r in 0..self.data.rows(t) {
                            acc = acc.and(self.transition_row(tp, t, c, r));
                            if acc == Tri::False {
                                break;
                            }
                        }
                        acc
                    }
                }
            }
            Predicate::And(b) => {
                let mut acc = Tri::True;
                for a in &b.args {
                    acc = acc.and(self.eval_pred(scope, a));
                    if acc == Tri::False {
                        break;
                    }
                }
                acc
            }
            Predicate::Or(b) => {
                let mut acc = Tri::False;
                for a in &b.args {
                    acc = acc.or(self.eval_pred(scope, a));
                    if acc == Tri::True {
                        break;
                    }
                }
                acc
            }
            Predicate::Not(b) => {
                let mut acc = Tri::True;
                for a in &b.args {
                    acc = acc.and(self.eval_pred(scope, a));
                    if acc == Tri::False {
                        break;
                    }
                }
                acc.not()
            }
        }
    }

    /// Truth value per scope row (one entry for unscoped predicates).
    pub fn scoped_truths(&self, scope_table: Option<usize>, p: &Predicate) -> Vec<Tri> {
        match scope_table {
            Some(t) => (0..self.data.rows(t))
                .map(|r| {
                    self.note(self.deadline.tick());
                    self.eval_pred(Some((t, r)), p)
                })
                .collect(),
            None => vec![self.eval_pred(None, p)],
        }
    }

    /// Quantified truth of a scoped predicate including `negate`.
    pub fn holds(&self, sp: &ScopedPredicate, scope_table: Option<usize>) -> bool {
        let truths = self.scoped_truths(scope_table, &sp.predicate);
        let base = match sp.quantifier {
            Quantifier::Exists => truths.contains(&Tri::True),
            Quantifier::Forall => truths.iter().all(|t| *t == Tri::True),
        };
        base != sp.negate
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use crate::data::load;
    use protocol::{DatasetSchema, Fixture};

    fn setup() -> (DatasetSchema, Fixture) {
        let s: DatasetSchema = serde_json::from_str(
            r#"{"tables":[
              {"name":"public.orders","primary_key":["id"],"columns":[
                 {"name":"id","type":{"kind":"integer"},"nullable":false},
                 {"name":"quantity","type":{"kind":"integer"},"nullable":false},
                 {"name":"status","type":{"kind":"enum","enum_values":["new","paid","shipped"]}},
                 {"name":"placed","type":{"kind":"date"}}]},
              {"name":"public.shipments","primary_key":["id"],"columns":[
                 {"name":"id","type":{"kind":"integer"},"nullable":false},
                 {"name":"order_id","type":{"kind":"integer"},"nullable":false},
                 {"name":"qty","type":{"kind":"numeric"},"nullable":false},
                 {"name":"state","type":{"kind":"text"}}],
               "foreign_keys":[{"name":"ship_order","columns":["order_id"],"ref_table":"public.orders","ref_columns":["id"]}]}
            ]}"#,
        )
        .unwrap();
        let f: Fixture = serde_json::from_str(
            r#"{"tables":{
              "public.orders":[{"id":1,"quantity":15,"status":"paid","placed":"2024-03-01"},{"id":2,"quantity":5,"status":"new","placed":"2023-12-31"}],
              "public.shipments":[{"id":10,"order_id":1,"qty":"10","state":"packed"},{"id":11,"order_id":1,"qty":"8.0","state":"sent"},{"id":12,"order_id":2,"qty":"5","state":"packed"}]
            }}"#,
        )
        .unwrap();
        (s, f)
    }

    fn sp(json: &str) -> ScopedPredicate {
        serde_json::from_str(json).unwrap()
    }

    #[test]
    fn overshipment_exists() {
        let (s, f) = setup();
        let idx = SchemaIndex::new(&s).unwrap();
        let d = Deadline::unlimited();
        let l = load(&idx, &f, &d).unwrap();
        let ctx = EvalCtx::new(&idx, &l.data, &d);
        let p = sp(r#"{"id":"overship","scope_table":"public.orders","predicate":{"kind":"cmp",
            "left":{"kind":"agg","fn":"sum","table":"public.shipments","column":"qty","via_fk":"ship_order"},
            "op":"gt","right":{"kind":"col","table":"public.orders","column":"quantity"}}}"#);
        let scope = analyze_scoped(&idx, &p).unwrap();
        assert_eq!(ctx.scoped_truths(scope, &p.predicate), vec![Tri::True, Tri::False]);
        assert!(ctx.holds(&p, scope));
        let mut neg = p.clone();
        neg.negate = true;
        assert!(!ctx.holds(&neg, scope));
    }

    #[test]
    fn parent_columns_enums_dates_regex_transition() {
        let (s, f) = setup();
        let idx = SchemaIndex::new(&s).unwrap();
        let d = Deadline::unlimited();
        let l = load(&idx, &f, &d).unwrap();
        let ctx = EvalCtx::new(&idx, &l.data, &d);
        let parent = sp(r#"{"id":"p","scope_table":"public.shipments","predicate":{"kind":"cmp",
            "left":{"kind":"col","table":"public.orders","column":"status"},"op":"ge","right":{"kind":"lit","value":"paid"}}}"#);
        let scope = analyze_scoped(&idx, &parent).unwrap();
        assert_eq!(ctx.scoped_truths(scope, &parent.predicate), vec![Tri::True, Tri::True, Tri::False]);
        let dr = sp(
            r#"{"id":"d","predicate":{"kind":"date_range","expr":{"kind":"col","table":"public.orders","column":"placed"},"min":"2024-01-01"}}"#,
        );
        let scope = analyze_scoped(&idx, &dr).unwrap();
        assert_eq!(scope, Some(0));
        assert_eq!(ctx.scoped_truths(scope, &dr.predicate), vec![Tri::True, Tri::False]);
        let rx = sp(
            r#"{"id":"r","scope_table":"public.shipments","predicate":{"kind":"regex","expr":{"kind":"col","table":"public.shipments","column":"state"},"pattern":"^pa"}}"#,
        );
        assert_eq!(ctx.scoped_truths(Some(1), &rx.predicate), vec![Tri::True, Tri::False, Tri::True]);
        let tr = sp(
            r#"{"id":"t","scope_table":"public.shipments","predicate":{"kind":"transition","table":"public.shipments","column":"state","allowed":[["packed","sent"]]}}"#,
        );
        assert_eq!(ctx.scoped_truths(Some(1), &tr.predicate), vec![Tri::True, Tri::True, Tri::True]);
        let bad = sp(
            r#"{"id":"t","scope_table":"public.shipments","predicate":{"kind":"transition","table":"public.shipments","column":"state","allowed":[["sent","packed"]]}}"#,
        );
        assert_eq!(ctx.scoped_truths(Some(1), &bad.predicate), vec![Tri::True, Tri::False, Tri::True]);
        let uq = sp(
            r#"{"id":"u","scope_table":"public.shipments","predicate":{"kind":"not","args":[{"kind":"unique","table":"public.shipments","columns":["state"]}]}}"#,
        );
        assert_eq!(ctx.scoped_truths(Some(1), &uq.predicate), vec![Tri::True, Tri::False, Tri::True]);
    }

    #[test]
    fn null_semantics_and_issues() {
        let (s, _) = setup();
        let idx = SchemaIndex::new(&s).unwrap();
        let unreachable = sp(
            r#"{"id":"x","scope_table":"public.orders","predicate":{"kind":"is_null","expr":{"kind":"col","table":"public.shipments","column":"state"}}}"#,
        );
        assert!(matches!(analyze_scoped(&idx, &unreachable), Err(PredIssue::Unsupported(_))));
        let unknown = sp(
            r#"{"id":"x","scope_table":"public.orders","predicate":{"kind":"is_null","expr":{"kind":"col","table":"public.orders","column":"nope"}}}"#,
        );
        assert!(matches!(analyze_scoped(&idx, &unknown), Err(PredIssue::Schema(_))));
        let badre =
            sp(r#"{"id":"x","scope_table":"public.orders","predicate":{"kind":"regex","expr":{"kind":"lit","value":"a"},"pattern":"("}}"#);
        assert!(matches!(analyze_scoped(&idx, &badre), Err(PredIssue::Invalid(_))));
        assert_eq!(Tri::Unknown.and(Tri::False), Tri::False);
        assert_eq!(Tri::Unknown.or(Tri::True), Tri::True);
        assert_eq!(cmp_tri(CmpOp::Eq, &Val::Null, &Val::Null), Tri::Unknown);
    }
}
