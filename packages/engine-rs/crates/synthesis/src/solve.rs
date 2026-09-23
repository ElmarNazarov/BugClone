//! Predicate solver: makes scoped predicates and CHECK constraints hold (or not hold) by local
//! search over constructive edits.
//!
//! Every goal is a predicate with a scope table and a need: `Some(w)` (at least one scope row
//! evaluates to an accepted truth value) or `All(w)` (every scope row does). Leaves are solved by
//! proposals derived from the predicate kind (comparison neighbours, `in` literals, regex
//! samples, NULLs, date bounds, uniqueness duplicates, allowed/forbidden transitions, aggregate
//! child rows); compound predicates recurse with three-valued semantics. A bounded enumerative
//! search over the cells a leaf reads is the fallback. Every edit keeps schema constraints intact
//! (see `work`), and a repair is only accepted when the overall number of failing goal rows
//! decreases, so the search terminates. Unreached goals are reported honestly by the caller.

use protocol::{AggExpr, AggFn, ArithOp, BoolPred, CmpOp, ColExpr, EngineResult, Expr, FixtureValue, Predicate, Quantifier};

use constraints::eval::{fk_path, Scope, Tri};
use constraints::values::{as_num, lit_val, parse_time, parse_timestamp, Dec, Temporal, Val, NANOS_PER_DAY, NANOS_PER_SEC};

use crate::conv::{near, to_cell};
use crate::gen::boundary_values;
use crate::regexgen;
use crate::work::Work;

const MAX_PROPOSALS: usize = 96;
const MAX_FALLBACK_TRIALS: usize = 256;
const MAX_WITNESS_ROWS: usize = 12;
const MAX_ADDED_CHILDREN: i64 = 64;
const ROUNDS: usize = 4;

#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum Want {
    True,
    False,
    NotTrue,
    NotFalse,
}

impl Want {
    pub fn accepts(self, t: Tri) -> bool {
        match self {
            Want::True => t == Tri::True,
            Want::False => t == Tri::False,
            Want::NotTrue => t != Tri::True,
            Want::NotFalse => t != Tri::False,
        }
    }

    pub fn negate(self) -> Want {
        match self {
            Want::True => Want::False,
            Want::False => Want::True,
            Want::NotTrue => Want::NotFalse,
            Want::NotFalse => Want::NotTrue,
        }
    }

    fn leans_true(self) -> bool {
        matches!(self, Want::True | Want::NotFalse)
    }
}

#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum Need {
    Some(Want),
    All(Want),
}

/// Need that makes a scoped predicate's quantified truth equal `desired`.
pub fn need_for(q: Quantifier, negate: bool, desired: bool) -> Need {
    match (q, negate, desired) {
        (Quantifier::Exists, false, true) | (Quantifier::Exists, true, false) => Need::Some(Want::True),
        (Quantifier::Exists, false, false) | (Quantifier::Exists, true, true) => Need::All(Want::NotTrue),
        (Quantifier::Forall, false, true) | (Quantifier::Forall, true, false) => Need::All(Want::True),
        (Quantifier::Forall, false, false) | (Quantifier::Forall, true, true) => Need::Some(Want::NotTrue),
    }
}

#[derive(Debug, Clone)]
pub struct Goal<'p> {
    pub pred: &'p Predicate,
    pub scope: Option<usize>,
    pub need: Need,
}

impl<'p> Goal<'p> {
    /// Build a goal. Unscoped top-level `unique`/`transition` predicates are the conjunction of
    /// their per-row truths, so they are solved row by row over their table.
    pub fn new(work: &Work, pred: &'p Predicate, scope: Option<usize>, need: Need) -> Goal<'p> {
        if scope.is_none() {
            let table = match pred {
                Predicate::Unique(u) => work.idx.table(&u.table),
                Predicate::Transition(tp) => work.idx.table(&tp.table),
                _ => None,
            };
            if let Some(t) = table {
                let w = match need {
                    Need::Some(w) | Need::All(w) => w,
                };
                let need = match w {
                    Want::True | Want::NotFalse => Need::All(w),
                    Want::False | Want::NotTrue => Need::Some(w),
                };
                return Goal { pred, scope: Some(t), need };
            }
        }
        Goal { pred, scope, need }
    }
}

/// `(satisfied, failing rows)` of a goal.
pub fn status(work: &mut Work, g: &Goal) -> EngineResult<(bool, usize)> {
    let truths = work.with_ctx(|ctx| ctx.scoped_truths(g.scope, g.pred))?;
    Ok(match g.need {
        Need::Some(w) => {
            let ok = truths.iter().any(|t| w.accepts(*t));
            (ok, usize::from(!ok))
        }
        Need::All(w) => {
            let failing = truths.iter().filter(|t| !w.accepts(**t)).count();
            (failing == 0, failing)
        }
    })
}

fn total_failing(work: &mut Work, goals: &[Goal]) -> EngineResult<usize> {
    let mut n = 0;
    for g in goals {
        n += status(work, g)?.1;
    }
    Ok(n)
}

/// Drive all goals towards satisfaction. Goals are processed in the given order each round.
pub fn solve_goals(work: &mut Work, goals: &[Goal]) -> EngineResult<()> {
    for _ in 0..ROUNDS {
        let mut progress = false;
        let mut all_ok = true;
        for gi in 0..goals.len() {
            if work.evals > work.max_evals {
                return Ok(());
            }
            if status(work, &goals[gi])?.0 {
                continue;
            }
            all_ok = false;
            progress |= repair(work, goals, gi)?;
        }
        if all_ok || !progress {
            break;
        }
    }
    Ok(())
}

fn repair(work: &mut Work, goals: &[Goal], gi: usize) -> EngineResult<bool> {
    let g = &goals[gi];
    match (g.need, g.scope) {
        (Need::Some(w), scope) => {
            let before = total_failing(work, goals)?;
            let rows: Vec<Scope> = match scope {
                None => vec![None],
                Some(t) => (0..work.data.rows(t).min(MAX_WITNESS_ROWS)).map(|r| Some((t, r))).collect(),
            };
            for s in rows {
                let m = work.mark();
                if solve(work, s, g.pred, w, 2)? && total_failing(work, goals)? < before {
                    work.commit();
                    return Ok(true);
                }
                work.undo_to(m);
            }
            if let Some(t) = scope {
                let m = work.mark();
                if let Some(r) = work.add_row(t, None, 0)? {
                    if solve(work, Some((t, r)), g.pred, w, 2)? && total_failing(work, goals)? < before {
                        work.commit();
                        return Ok(true);
                    }
                }
                work.undo_to(m);
            }
            Ok(false)
        }
        (Need::All(w), None) => {
            let before = total_failing(work, goals)?;
            let m = work.mark();
            if solve(work, None, g.pred, w, 2)? && total_failing(work, goals)? < before {
                work.commit();
                return Ok(true);
            }
            work.undo_to(m);
            Ok(false)
        }
        (Need::All(w), Some(t)) => {
            let truths = work.with_ctx(|ctx| ctx.scoped_truths(Some(t), g.pred))?;
            let failing: Vec<usize> = truths.iter().enumerate().filter(|(_, x)| !w.accepts(**x)).map(|(r, _)| r).collect();
            let local: Vec<usize> = (0..goals.len())
                .filter(|&i| i != gi && goals[i].scope == Some(t) && matches!(goals[i].need, Need::All(_)))
                .collect();
            let mut progress = false;
            for r in failing.into_iter().rev() {
                if work.evals > work.max_evals {
                    break;
                }
                let before_local = local_failing(work, goals, &local, t, r)?;
                let m = work.mark();
                if solve(work, Some((t, r)), g.pred, w, 2)? && local_failing(work, goals, &local, t, r)? <= before_local {
                    work.commit();
                    progress = true;
                    continue;
                }
                work.undo_to(m);
                if work.remove_row(t, r)? {
                    work.commit();
                    progress = true;
                }
            }
            Ok(progress)
        }
    }
}

fn local_failing(work: &mut Work, goals: &[Goal], local: &[usize], t: usize, r: usize) -> EngineResult<usize> {
    let mut n = 0;
    for &i in local {
        if let Need::All(w) = goals[i].need {
            if !w.accepts(work.eval(Some((t, r)), goals[i].pred)?) {
                n += 1;
            }
        }
    }
    Ok(n)
}

/// Make `pred` evaluate to an accepted value at `scope`; keeps the edits on success, reverts them
/// on failure.
pub fn solve(work: &mut Work, scope: Scope, pred: &Predicate, want: Want, depth: u32) -> EngineResult<bool> {
    if work.evals > work.max_evals {
        return Ok(false);
    }
    if want.accepts(work.eval(scope, pred)?) {
        return Ok(true);
    }
    match pred {
        Predicate::And(b) => {
            if want.leans_true() {
                all_args(work, scope, pred, &b.args, want, depth)
            } else {
                some_arg(work, scope, pred, &b.args, want, depth)
            }
        }
        Predicate::Or(b) => {
            if want.leans_true() {
                some_arg(work, scope, pred, &b.args, want, depth)
            } else {
                all_args(work, scope, pred, &b.args, want, depth)
            }
        }
        Predicate::Not(b) => {
            let inner = Predicate::And(BoolPred { args: b.args.clone() });
            solve(work, scope, &inner, want.negate(), depth)
        }
        leaf => solve_leaf(work, scope, leaf, want, depth),
    }
}

fn all_args(work: &mut Work, scope: Scope, whole: &Predicate, args: &[Predicate], want: Want, depth: u32) -> EngineResult<bool> {
    let m = work.mark();
    for a in args {
        if !solve(work, scope, a, want, depth)? {
            work.undo_to(m);
            return Ok(false);
        }
    }
    if want.accepts(work.eval(scope, whole)?) {
        Ok(true)
    } else {
        work.undo_to(m);
        Ok(false)
    }
}

fn some_arg(work: &mut Work, scope: Scope, whole: &Predicate, args: &[Predicate], want: Want, depth: u32) -> EngineResult<bool> {
    for a in args {
        let m = work.mark();
        if solve(work, scope, a, want, depth)? && want.accepts(work.eval(scope, whole)?) {
            return Ok(true);
        }
        work.undo_to(m);
    }
    Ok(false)
}

// ---------------------------------------------------------------------------------- actions

#[derive(Debug, Clone)]
pub enum Action {
    Set { t: usize, r: usize, c: usize, v: FixtureValue },
    Link { r: usize, fk: usize, parent: Option<usize> },
    AddRow { t: usize },
    AddChild { fk: usize, anchor: usize, set: Option<(usize, FixtureValue)> },
    Clone { t: usize, r: usize },
    Remove { t: usize, r: usize },
}

pub type Proposal = Vec<Action>;

pub fn apply(work: &mut Work, p: &Proposal) -> EngineResult<bool> {
    for a in p {
        let ok = match a {
            Action::Set { t, r, c, v } => *r < work.data.rows(*t) && work.try_set(*t, *r, *c, v.clone())?,
            Action::Link { r, fk, parent } => {
                let f = &work.idx.fks[*fk];
                let (ct, pt) = (f.table, f.ref_table);
                *r < work.data.rows(ct) && parent.map_or(true, |p| p < work.data.rows(pt)) && work.link(*r, *fk, *parent)?
            }
            Action::AddRow { t } => work.add_row(*t, None, 0)?.is_some(),
            Action::AddChild { fk, anchor, set } => {
                let ct = work.idx.fks[*fk].table;
                match work.add_row(ct, None, 0)? {
                    Some(r) => {
                        work.link(r, *fk, Some(*anchor))?
                            && match set {
                                Some((c, v)) => work.try_set(ct, r, *c, v.clone())?,
                                None => true,
                            }
                    }
                    None => false,
                }
            }
            Action::Clone { t, r } => *r < work.data.rows(*t) && work.add_row(*t, Some(*r), 0)?.is_some(),
            Action::Remove { t, r } => *r < work.data.rows(*t) && work.remove_row(*t, *r)?,
        };
        if !ok {
            return Ok(false);
        }
    }
    Ok(true)
}

fn solve_leaf(work: &mut Work, scope: Scope, leaf: &Predicate, want: Want, depth: u32) -> EngineResult<bool> {
    let proposals = propose(work, scope, leaf, want)?;
    for p in proposals.iter().take(MAX_PROPOSALS) {
        let m = work.mark();
        if apply(work, p)? && want.accepts(work.eval(scope, leaf)?) {
            return Ok(true);
        }
        work.undo_to(m);
        if work.evals > work.max_evals {
            return Ok(false);
        }
    }
    if depth > 0 {
        for p in preps(work, scope, leaf)? {
            let m = work.mark();
            if apply(work, &p)? && solve_leaf(work, scope, leaf, want, depth - 1)? {
                return Ok(true);
            }
            work.undo_to(m);
        }
    }
    // bounded enumerative fallback over the cells the leaf reads
    let mut trials = 0usize;
    let lits = leaf_literals(leaf);
    for (t, r, c) in cells_read(work, scope, leaf)? {
        for v in value_pool(work, t, r, c, &lits) {
            trials += 1;
            if trials > MAX_FALLBACK_TRIALS || work.evals > work.max_evals {
                return Ok(false);
            }
            let m = work.mark();
            if work.try_set(t, r, c, v)? && want.accepts(work.eval(scope, leaf)?) {
                return Ok(true);
            }
            work.undo_to(m);
        }
    }
    Ok(false)
}

// ---------------------------------------------------------------------------------- helpers

fn cell_of(work: &mut Work, scope: Scope, c: &ColExpr) -> EngineResult<Option<(usize, usize, usize)>> {
    let (Some(t), true) = (work.idx.table(&c.table), scope.is_some()) else { return Ok(None) };
    let Some(col) = work.idx.col(t, &c.column) else { return Ok(None) };
    let r = work.with_ctx(|ctx| ctx.resolve_row(scope, t))?;
    Ok(r.map(|r| (t, r, col)))
}

fn exprs_of(p: &Predicate) -> Vec<&Expr> {
    match p {
        Predicate::Cmp(c) => vec![&c.left, &c.right],
        Predicate::In(i) => vec![&i.expr],
        Predicate::Regex(r) => vec![&r.expr],
        Predicate::IsNull(n) | Predicate::NotNull(n) => vec![&n.expr],
        Predicate::DateRange(d) => vec![&d.expr],
        _ => Vec::new(),
    }
}

fn collect_cols<'e>(e: &'e Expr, out: &mut Vec<&'e ColExpr>) {
    match e {
        Expr::Col(c) => out.push(c),
        Expr::Arith(a) => {
            collect_cols(&a.left, out);
            collect_cols(&a.right, out);
        }
        Expr::Len(l) => collect_cols(&l.arg, out),
        Expr::Lit(_) | Expr::Agg(_) => {}
    }
}

fn collect_aggs<'e>(e: &'e Expr, out: &mut Vec<&'e AggExpr>) {
    match e {
        Expr::Agg(a) => out.push(a),
        Expr::Arith(a) => {
            collect_aggs(&a.left, out);
            collect_aggs(&a.right, out);
        }
        Expr::Len(l) => collect_aggs(&l.arg, out),
        Expr::Lit(_) | Expr::Col(_) => {}
    }
}

fn leaf_literals(p: &Predicate) -> Vec<Val<'static>> {
    fn lits(e: &Expr, out: &mut Vec<Val<'static>>) {
        match e {
            Expr::Lit(l) => out.push(lit_val(&l.value)),
            Expr::Arith(a) => {
                lits(&a.left, out);
                lits(&a.right, out);
            }
            Expr::Len(l) => lits(&l.arg, out),
            _ => {}
        }
    }
    let mut out = Vec::new();
    for e in exprs_of(p) {
        lits(e, &mut out);
    }
    if let Predicate::In(i) = p {
        out.extend(i.values.iter().map(lit_val));
    }
    if let Predicate::DateRange(d) = p {
        for b in [&d.min, &d.max].into_iter().flatten() {
            if let Some(n) = parse_timestamp(b) {
                out.push(Val::Time(Temporal::Ts(n)));
            }
        }
    }
    out
}

/// Fallback candidate values for one cell: literals of the leaf and their neighbours, boundary
/// values of the column type and a few generated values.
fn value_pool(work: &Work, t: usize, r: usize, c: usize, lits: &[Val]) -> Vec<FixtureValue> {
    let col = work.idx.column(t, c);
    let mut out: Vec<FixtureValue> = Vec::new();
    let push = |v: FixtureValue, out: &mut Vec<FixtureValue>| {
        if !out.contains(&v) {
            out.push(v);
        }
    };
    for l in lits {
        for v in near(l) {
            if let Some(x) = to_cell(&col.ty, &v) {
                push(x, &mut out);
            }
        }
    }
    for v in boundary_values(&col.ty, !work.idx.tables[t].not_null[c]) {
        push(v, &mut out);
    }
    for salt in 0..4 {
        if let Some(v) = work.gen.value(work.idx, t, c, r, 100 + salt) {
            push(v, &mut out);
        }
    }
    out.truncate(64);
    out
}

fn cells_read(work: &mut Work, scope: Scope, leaf: &Predicate) -> EngineResult<Vec<(usize, usize, usize)>> {
    let mut cols = Vec::new();
    for e in exprs_of(leaf) {
        collect_cols(e, &mut cols);
    }
    let mut out = Vec::new();
    for c in cols {
        if let Some(cell) = cell_of(work, scope, c)? {
            if !out.contains(&cell) {
                out.push(cell);
            }
        }
    }
    Ok(out)
}

/// Preparatory edits: connect missing foreign-key hops on a column's path and give NULL operands
/// a value.
fn preps(work: &mut Work, scope: Scope, leaf: &Predicate) -> EngineResult<Vec<Proposal>> {
    let mut out = Vec::new();
    let Some((st, sr)) = scope else { return Ok(out) };
    let mut targets: Vec<usize> = Vec::new();
    let mut cols = Vec::new();
    let mut aggs = Vec::new();
    for e in exprs_of(leaf) {
        collect_cols(e, &mut cols);
        collect_aggs(e, &mut aggs);
    }
    for c in &cols {
        if let Some(t) = work.idx.table(&c.table) {
            targets.push(t);
        }
    }
    for a in &aggs {
        if let Some(f) = work.idx.table(&a.table).and_then(|t| work.idx.fk_on(t, &a.via_fk)) {
            targets.push(work.idx.fks[f].ref_table);
        }
    }
    for t in targets {
        let Some(path) = fk_path(work.idx, st, t) else { continue };
        let mut row = sr;
        for f in path {
            let next = work.with_ctx(|ctx| ctx.parents(f).of(row).first().map(|&x| x as usize))?;
            match next {
                Some(p) => row = p,
                None => {
                    let pt = work.idx.fks[f].ref_table;
                    let pc = work.data.rows(pt);
                    if pc > 0 {
                        out.push(vec![Action::Link { r: row, fk: f, parent: Some(0) }]);
                    } else {
                        out.push(vec![Action::AddRow { t: pt }, Action::Link { r: row, fk: f, parent: Some(0) }]);
                    }
                    break;
                }
            }
        }
    }
    for c in cols {
        if let Some((t, r, col)) = cell_of(work, scope, c)? {
            if work.data.value(t, r, col).is_null() {
                for salt in 0..2 {
                    if let Some(v) = work.gen.value(work.idx, t, col, r, 200 + salt) {
                        out.push(vec![Action::Set { t, r, c: col, v }]);
                    }
                }
            }
        }
    }
    Ok(out)
}

// ---------------------------------------------------------------------------------- proposals

fn propose(work: &mut Work, scope: Scope, leaf: &Predicate, want: Want) -> EngineResult<Vec<Proposal>> {
    let mut out: Vec<Proposal> = Vec::new();
    let allow_null = matches!(want, Want::NotTrue | Want::NotFalse);
    match leaf {
        Predicate::Cmp(c) => {
            let (lv, rv) = work.with_ctx(|ctx| (ctx.eval_expr(scope, &c.left), ctx.eval_expr(scope, &c.right)))?;
            let (lv, rv) = (coerce_like(lv.clone(), &rv), coerce_like(rv, &lv));
            let op = if want.leans_true() { c.op } else { c.op.negate() };
            if !matches!(rv, Val::Null | Val::Opaque) {
                expr_targets(work, scope, &c.left, &ordered_near(&rv, op), &mut out)?;
            }
            if !matches!(lv, Val::Null | Val::Opaque) {
                expr_targets(work, scope, &c.right, &ordered_near(&lv, op.flip()), &mut out)?;
            }
            if allow_null {
                null_targets(work, scope, &c.left, &mut out)?;
                null_targets(work, scope, &c.right, &mut out)?;
            }
        }
        Predicate::In(i) => {
            let lits: Vec<Val> = i.values.iter().map(lit_val).collect();
            if want.leans_true() {
                expr_targets(work, scope, &i.expr, &lits, &mut out)?;
            } else {
                let mut cands: Vec<Val> = Vec::new();
                for l in &lits {
                    cands.extend(near(l).into_iter().skip(1));
                }
                expr_targets(work, scope, &i.expr, &cands, &mut out)?;
                generated_targets(work, scope, &i.expr, &mut out)?;
            }
            if allow_null {
                null_targets(work, scope, &i.expr, &mut out)?;
            }
        }
        Predicate::Regex(rp) => {
            if want.leans_true() {
                let samples: Vec<Val> =
                    regexgen::samples(&rp.pattern, 8, rp.max_length as usize).into_iter().map(Val::Str).collect();
                expr_targets(work, scope, &rp.expr, &samples, &mut out)?;
            } else {
                let fixed: Vec<Val> = ["", "#", "0", "a", " ", "zz-9"].iter().map(|s| Val::Str(s.to_string())).collect();
                expr_targets(work, scope, &rp.expr, &fixed, &mut out)?;
                generated_targets(work, scope, &rp.expr, &mut out)?;
            }
            if allow_null {
                null_targets(work, scope, &rp.expr, &mut out)?;
            }
        }
        Predicate::IsNull(n) | Predicate::NotNull(n) => {
            let make_null = matches!(leaf, Predicate::IsNull(_)) == want.leans_true();
            if make_null {
                null_targets(work, scope, &n.expr, &mut out)?;
            } else {
                generated_targets(work, scope, &n.expr, &mut out)?;
            }
        }
        Predicate::DateRange(d) => {
            let min = d.min.as_deref().and_then(parse_timestamp);
            let max = d.max.as_deref().and_then(parse_timestamp);
            let ts = |n: i128| Val::Time(Temporal::Ts(n));
            let mut cands = Vec::new();
            if want.leans_true() {
                match (min, max) {
                    (Some(a), Some(b)) => {
                        cands.extend([ts(a), ts(b), ts(a + (b - a) / 2), ts(a + NANOS_PER_DAY), ts(b - NANOS_PER_DAY)]);
                    }
                    (Some(a), None) => cands.extend([ts(a), ts(a + NANOS_PER_DAY), ts(a + 365 * NANOS_PER_DAY)]),
                    (None, Some(b)) => cands.extend([ts(b), ts(b - NANOS_PER_DAY), ts(b - 365 * NANOS_PER_DAY)]),
                    (None, None) => {}
                }
                cands.retain(|v| match v {
                    Val::Time(Temporal::Ts(n)) => min.map_or(true, |a| *n >= a) && max.map_or(true, |b| *n <= b),
                    _ => false,
                });
            } else {
                if let Some(a) = min {
                    cands.extend([ts(a - NANOS_PER_DAY), ts(a - NANOS_PER_SEC)]);
                }
                if let Some(b) = max {
                    cands.extend([ts(b + NANOS_PER_DAY), ts(b + NANOS_PER_SEC)]);
                }
            }
            let cands: Vec<Val> = cands.into_iter().flat_map(|v| date_variants(&v)).collect();
            expr_targets(work, scope, &d.expr, &cands, &mut out)?;
            if allow_null {
                null_targets(work, scope, &d.expr, &mut out)?;
            }
        }
        Predicate::Unique(u) => unique_proposals(work, scope, u, want, &mut out)?,
        Predicate::Transition(tp) => transition_proposals(work, scope, tp, want, &mut out)?,
        Predicate::And(_) | Predicate::Or(_) | Predicate::Not(_) => {}
    }
    Ok(out)
}

/// Interpret a string operand like the other side of a comparison (as `compare` does), so its
/// neighbours are numeric or temporal steps instead of string edits.
fn coerce_like<'s>(v: Val<'s>, like: &Val<'s>) -> Val<'s> {
    let Val::Str(s) = &v else { return v };
    let coerced = match like {
        Val::Num(_) => Dec::parse(s).map(Val::Num),
        Val::Time(Temporal::Time(_)) => parse_time(s).map(|n| Val::Time(Temporal::Time(n))),
        Val::Time(_) => parse_timestamp(s).map(|n| Val::Time(Temporal::Ts(n))),
        _ => None,
    };
    coerced.unwrap_or(v)
}

/// Neighbours of `v` with the step in the direction `x op v` needs first.
fn ordered_near<'s>(v: &Val<'s>, op: CmpOp) -> Vec<Val<'s>> {
    let mut n = near(v);
    if matches!(op, CmpOp::Lt | CmpOp::Le) && n.len() > 2 {
        n.swap(1, 2);
    }
    n
}

/// Date-only variants of a timestamp (midnight) so date columns can take the value too.
fn date_variants<'s>(v: &Val<'s>) -> Vec<Val<'s>> {
    match v {
        Val::Time(Temporal::Ts(n)) => {
            let day = n.div_euclid(NANOS_PER_DAY);
            let mut out = vec![v.clone()];
            if let Ok(d) = i64::try_from(day) {
                out.push(Val::Time(Temporal::Date(d)));
            }
            out
        }
        other => vec![other.clone()],
    }
}

fn null_targets(work: &mut Work, scope: Scope, e: &Expr, out: &mut Vec<Proposal>) -> EngineResult<()> {
    match e {
        Expr::Col(c) => {
            if let Some((t, r, col)) = cell_of(work, scope, c)? {
                out.push(vec![Action::Set { t, r, c: col, v: FixtureValue::Null }]);
            }
            // unlink a nullable foreign key on the path: the column then reads as NULL
            if let (Some((st, sr)), Some(t)) = (scope, work.idx.table(&c.table)) {
                if let Some(path) = fk_path(work.idx, st, t) {
                    if let Some(&f) = path.first() {
                        if work.idx.fks[f].nullable {
                            out.push(vec![Action::Link { r: sr, fk: f, parent: None }]);
                        }
                    }
                }
            }
        }
        Expr::Arith(a) => {
            null_targets(work, scope, &a.left, out)?;
            null_targets(work, scope, &a.right, out)?;
        }
        Expr::Len(l) => null_targets(work, scope, &l.arg, out)?,
        Expr::Agg(a) if matches!(a.func, AggFn::Min | AggFn::Max) => {
            // min/max over no non-null children is NULL
            if let Some((t, _fk, _anchor, kids)) = agg_rows(work, scope, a)? {
                out.push(kids.iter().rev().map(|&k| Action::Remove { t, r: k }).collect());
            }
        }
        Expr::Agg(_) | Expr::Lit(_) => {}
    }
    Ok(())
}

fn generated_targets(work: &mut Work, scope: Scope, e: &Expr, out: &mut Vec<Proposal>) -> EngineResult<()> {
    if let Expr::Col(c) = e {
        if let Some((t, r, col)) = cell_of(work, scope, c)? {
            for salt in 0..6 {
                if let Some(v) = work.gen.value(work.idx, t, col, r, 300 + salt) {
                    out.push(vec![Action::Set { t, r, c: col, v }]);
                }
            }
            for v in boundary_values(&work.idx.column(t, col).ty, false) {
                out.push(vec![Action::Set { t, r, c: col, v }]);
            }
        }
    }
    Ok(())
}

/// Proposals that make expression `e` evaluate to one of `targets`.
fn expr_targets(work: &mut Work, scope: Scope, e: &Expr, targets: &[Val], out: &mut Vec<Proposal>) -> EngineResult<()> {
    match e {
        Expr::Lit(_) => {}
        Expr::Col(c) => {
            if let Some((t, r, col)) = cell_of(work, scope, c)? {
                let ty = &work.idx.column(t, col).ty;
                for v in targets {
                    if v.is_null() {
                        continue;
                    }
                    if let Some(cell) = to_cell(ty, v) {
                        out.push(vec![Action::Set { t, r, c: col, v: cell }]);
                    }
                }
            }
        }
        Expr::Arith(a) => {
            let (lv, rv) = work.with_ctx(|ctx| (ctx.eval_expr(scope, &a.left), ctx.eval_expr(scope, &a.right)))?;
            if let Some(k) = as_num(&rv) {
                let inv: Vec<Val> = targets
                    .iter()
                    .filter_map(|x| match as_num(x) {
                        Some(x) => match a.op {
                            ArithOp::Add => x.sub(k),
                            ArithOp::Sub => x.add(k),
                            ArithOp::Mul if k.m != 0 => x.div(k, 6),
                            ArithOp::Mul => None,
                        },
                        _ => None,
                    })
                    .map(Val::Num)
                    .collect();
                expr_targets(work, scope, &a.left, &inv, out)?;
            }
            if let Some(k) = as_num(&lv) {
                let inv: Vec<Val> = targets
                    .iter()
                    .filter_map(|x| match as_num(x) {
                        Some(x) => match a.op {
                            ArithOp::Add => x.sub(k),
                            ArithOp::Sub => k.sub(x),
                            ArithOp::Mul if k.m != 0 => x.div(k, 6),
                            ArithOp::Mul => None,
                        },
                        _ => None,
                    })
                    .map(Val::Num)
                    .collect();
                expr_targets(work, scope, &a.right, &inv, out)?;
            }
        }
        Expr::Len(l) => {
            if let Expr::Col(c) = l.arg.as_ref() {
                if let Some((t, r, col)) = cell_of(work, scope, c)? {
                    let cur = work.data.value(t, r, col).text().unwrap_or_default();
                    let ty = &work.idx.column(t, col).ty;
                    for v in targets {
                        let Val::Num(d) = v else { continue };
                        let Some(n) = d.to_i64().filter(|n| (0..=100_000).contains(n)) else { continue };
                        let n = n as usize;
                        let mut s: String = cur.chars().take(n).collect();
                        while s.chars().count() < n {
                            s.push('x');
                        }
                        if let Some(cell) = to_cell(ty, &Val::Str(s)) {
                            out.push(vec![Action::Set { t, r, c: col, v: cell }]);
                        }
                    }
                }
            }
        }
        Expr::Agg(a) => agg_targets(work, scope, a, targets, out)?,
    }
    Ok(())
}

type AggRows = Option<(usize, usize, usize, Vec<usize>)>;

/// `(child table, fk, anchor row, child rows)` of an aggregate at `scope`.
fn agg_rows(work: &mut Work, scope: Scope, a: &AggExpr) -> EngineResult<AggRows> {
    let Some(t) = work.idx.table(&a.table) else { return Ok(None) };
    let Some(fk) = work.idx.fk_on(t, &a.via_fk) else { return Ok(None) };
    let anchor_t = work.idx.fks[fk].ref_table;
    let res = work.with_ctx(|ctx| {
        let anchor = ctx.resolve_row(scope, anchor_t)?;
        let kids = ctx.agg_children(scope, t, fk)?;
        Some((anchor, kids))
    })?;
    Ok(res.map(|(anchor, kids)| (t, fk, anchor, kids)))
}

fn agg_targets(work: &mut Work, scope: Scope, a: &AggExpr, targets: &[Val], out: &mut Vec<Proposal>) -> EngineResult<()> {
    let Some((t, fk, anchor, kids)) = agg_rows(work, scope, a)? else { return Ok(()) };
    let col = a.column.as_ref().and_then(|c| work.idx.col(t, c));
    let ty = col.map(|c| work.idx.column(t, c).ty.clone());
    let vals: Vec<(usize, Val)> = match col {
        Some(c) => work.with_ctx(|ctx| {
            kids.iter()
                .map(|&k| (k, constraints::values::col_val(&ctx.idx.column(t, c).ty, ctx.data.value(t, k, c))))
                .collect()
        })?,
        None => kids.iter().map(|&k| (k, Val::Num(Dec::ONE))).collect(),
    };
    let non_null: Vec<(usize, Val)> = vals.iter().filter(|(_, v)| !v.is_null()).cloned().collect();
    for target in targets {
        match a.func {
            AggFn::Count => {
                let Val::Num(d) = target else { continue };
                let Some(k) = d.to_i64().filter(|k| *k >= 0) else { continue };
                let n = if col.is_some() { non_null.len() } else { kids.len() } as i64;
                if k > n {
                    if k - n > MAX_ADDED_CHILDREN {
                        continue;
                    }
                    out.push((0..k - n).map(|_| Action::AddChild { fk, anchor, set: None }).collect());
                } else if k < n {
                    let drop = (n - k) as usize;
                    match col {
                        Some(c) if !work.idx.tables[t].not_null[c] => {
                            out.push(
                                non_null
                                    .iter()
                                    .rev()
                                    .take(drop)
                                    .map(|(r, _)| Action::Set { t, r: *r, c, v: FixtureValue::Null })
                                    .collect(),
                            );
                        }
                        _ => {
                            let mut rows: Vec<usize> = kids.iter().rev().take(drop).copied().collect();
                            rows.sort_unstable_by(|x, y| y.cmp(x));
                            out.push(rows.into_iter().map(|r| Action::Remove { t, r }).collect());
                        }
                    }
                }
            }
            AggFn::Sum => {
                let (Some(c), Some(ty), Val::Num(x)) = (col, ty.as_ref(), target) else { continue };
                let mut sum = Dec::ZERO;
                for (_, v) in &non_null {
                    if let Val::Num(d) = v {
                        sum = sum.add(*d).unwrap_or(sum);
                    }
                }
                let Some(delta) = x.sub(sum) else { continue };
                if delta.m == 0 {
                    continue;
                }
                if let Some((k, Val::Num(v))) = non_null.first() {
                    if let Some(cell) = v.add(delta).and_then(|nv| to_cell(ty, &Val::Num(nv))) {
                        out.push(vec![Action::Set { t, r: *k, c, v: cell }]);
                    }
                }
                if let Some(cell) = to_cell(ty, &Val::Num(delta)) {
                    out.push(vec![Action::AddChild { fk, anchor, set: Some((c, cell)) }]);
                }
            }
            AggFn::Min | AggFn::Max => {
                let (Some(c), Some(ty)) = (col, ty.as_ref()) else { continue };
                let Some(cell) = to_cell(ty, target) else { continue };
                if cell.is_null() {
                    continue;
                }
                let mut p = Vec::new();
                for (k, v) in &non_null {
                    let beyond = match constraints::values::compare(v, target) {
                        Some(o) => {
                            if a.func == AggFn::Max {
                                o.is_gt()
                            } else {
                                o.is_lt()
                            }
                        }
                        None => false,
                    };
                    if beyond {
                        p.push(Action::Set { t, r: *k, c, v: cell.clone() });
                    }
                }
                if p.is_empty() {
                    if let Some((k, _)) = non_null.first() {
                        p.push(Action::Set { t, r: *k, c, v: cell.clone() });
                    }
                }
                if !p.is_empty() {
                    out.push(p);
                }
                out.push(vec![Action::AddChild { fk, anchor, set: Some((c, cell)) }]);
            }
        }
    }
    Ok(())
}

fn unique_proposals(work: &mut Work, scope: Scope, u: &protocol::UniquePred, want: Want, out: &mut Vec<Proposal>) -> EngineResult<()> {
    let Some(t) = work.idx.table(&u.table) else { return Ok(()) };
    let cols: Vec<usize> = u.columns.iter().filter_map(|c| work.idx.col(t, c)).collect();
    if cols.len() != u.columns.len() {
        return Ok(());
    }
    let row = match scope {
        Some((st, r)) if st == t => Some(r),
        _ => None,
    };
    let n = work.data.rows(t);
    if want.leans_true() {
        let rows: Vec<usize> = match row {
            Some(r) => vec![r],
            None => (0..n).collect(),
        };
        for r in rows.into_iter().take(MAX_WITNESS_ROWS) {
            for &c in &cols {
                for salt in 0..6 {
                    if let Some(v) = work.gen.value(work.idx, t, c, r, 400 + salt) {
                        out.push(vec![Action::Set { t, r, c, v }]);
                    }
                }
                if !work.idx.tables[t].not_null[c] {
                    out.push(vec![Action::Set { t, r, c, v: FixtureValue::Null }]);
                }
            }
        }
    } else {
        let r = row.unwrap_or(0);
        for o in (0..n).filter(|&o| o != r).take(MAX_WITNESS_ROWS) {
            out.push(cols.iter().map(|&c| Action::Set { t, r, c, v: work.data.value(t, o, c).clone() }).collect());
        }
        if r < n {
            out.push(vec![Action::Clone { t, r }]);
        }
    }
    Ok(())
}

fn transition_proposals(
    work: &mut Work,
    scope: Scope,
    tp: &protocol::TransitionPred,
    want: Want,
    out: &mut Vec<Proposal>,
) -> EngineResult<()> {
    let (Some(t), Some(c)) = (work.idx.table(&tp.table), work.idx.table(&tp.table).and_then(|t| work.idx.col(t, &tp.column)))
    else {
        return Ok(());
    };
    let r = match scope {
        Some((st, r)) if st == t => r,
        _ => {
            if work.data.rows(t) == 0 {
                return Ok(());
            }
            0
        }
    };
    let prev = work.with_ctx(|ctx| ctx.predecessors(t)[r].map(|p| ctx.data.value(t, p as usize, c).text()))?;
    let mut states: Vec<String> = Vec::new();
    for (a, b) in &tp.allowed {
        for s in [a, b] {
            if !states.contains(s) {
                states.push(s.clone());
            }
        }
    }
    if let Some(labels) = &work.idx.column(t, c).ty.enum_values {
        for l in labels {
            if !states.contains(l) {
                states.push(l.clone());
            }
        }
    }
    let allowed = |a: &str, b: &str| tp.allowed.iter().any(|(x, y)| x == a && y == b);
    let mentioned = |s: &str| tp.allowed.iter().any(|(x, y)| x == s || y == s);
    let mut cands: Vec<String> = Vec::new();
    match (&prev, want.leans_true()) {
        (Some(Some(p)), true) => cands.extend(tp.allowed.iter().filter(|(a, _)| a == p).map(|(_, b)| b.clone())),
        (Some(Some(p)), false) => cands.extend(states.iter().filter(|s| !allowed(p, s)).cloned()),
        (_, true) => cands.extend(states.iter().filter(|s| mentioned(s)).cloned()),
        (_, false) => {
            cands.extend(states.iter().filter(|s| !mentioned(s)).cloned());
            for salt in 0..4 {
                if let Some(v) = work.gen.value(work.idx, t, c, r, 500 + salt).and_then(|v| v.text()) {
                    if !mentioned(&v) {
                        cands.push(v);
                    }
                }
            }
        }
    }
    let ty = work.idx.column(t, c).ty.clone();
    for s in cands {
        if let Some(cell) = to_cell(&ty, &Val::Str(s)) {
            out.push(vec![Action::Set { t, r, c, v: cell }]);
        }
    }
    if matches!(want, Want::NotTrue | Want::NotFalse) && !work.idx.tables[t].not_null[c] {
        out.push(vec![Action::Set { t, r, c, v: FixtureValue::Null }]);
    }
    Ok(())
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn needs_follow_quantifier_semantics() {
        assert_eq!(need_for(Quantifier::Exists, false, true), Need::Some(Want::True));
        assert_eq!(need_for(Quantifier::Exists, false, false), Need::All(Want::NotTrue));
        assert_eq!(need_for(Quantifier::Forall, false, true), Need::All(Want::True));
        assert_eq!(need_for(Quantifier::Forall, true, true), Need::Some(Want::NotTrue));
        assert_eq!(need_for(Quantifier::Exists, true, true), Need::All(Want::NotTrue));
        assert!(Want::NotTrue.accepts(Tri::Unknown));
        assert!(!Want::False.accepts(Tri::Unknown));
        assert_eq!(Want::NotTrue.negate(), Want::NotFalse);
    }
}
