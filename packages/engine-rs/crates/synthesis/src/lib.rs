// SPDX-License-Identifier: Apache-2.0
//! `candidate.generate` and `candidate.score` (§7.5, FR-30..32, T-09).
//!
//! Strategies:
//! - `targeted`: plan rows from targets and predicates (or start from `base_fixture`), then solve
//!   CHECK constraints and every scoped predicate so it holds.
//! - `negative_control`: like `targeted`, but witness predicates (those that need *some* row:
//!   `exists`, or negated `forall`) are made **not** to hold while rule predicates (`forall`,
//!   negated `exists`) and CHECK constraints still hold. Starting from a base fixture keeps the
//!   control as close as possible to the failing data.
//! - `mutation`: one deterministic single-step mutation of `base_fixture` selected by
//!   `mutation_index` (see [`mutate`]).
//!
//! Output depends only on the request (seed, schema, predicates, base fixture, index) and
//! [`protocol::GENERATOR_VERSION`]. `satisfied`/`unsatisfied` list predicate ids by their actual
//! truth on the produced fixture; `violations` is the full validation of the produced fixture
//! plus every constraint of a populated table that the engine could not verify
//! (`unsupported_constraint`), so unknown constraints never pass silently.

pub mod conv;
pub mod gen;
pub mod mutate;
pub mod plan;
pub mod privacy;
pub mod regexgen;
pub mod score;
pub mod solve;
pub mod work;

use std::collections::HashSet;

use protocol::canonical::fixture_hash;
use protocol::checks::check_generate_input;
use protocol::{
    CandidateGenerateInput, CandidateGenerateResult, ConstraintViolation, Deadline, EngineFailure, EngineResult, Fixture, GenerateStrategy,
    GenerationProvenance, Predicate, ViolationKind, GENERATOR_VERSION,
};

use constraints::data::{load, Dataset};
use constraints::eval::{analyze_scoped, EvalCtx};
use constraints::validate::{evaluable_checks, validate_data};
use constraints::{SccAnalysis, SchemaIndex};

pub use score::score;

use gen::Gen;
use solve::{need_for, Goal, Need, Want};
use work::{table_facts, Work};

/// Constraints of populated tables that the engine cannot verify.
fn unverified_constraints(idx: &SchemaIndex, fixture: &Fixture) -> Vec<ConstraintViolation> {
    let mut out = Vec::new();
    let checks: HashSet<(usize, usize)> = evaluable_checks(idx).into_iter().collect();
    for (t, table) in idx.schema.tables.iter().enumerate() {
        if !fixture.tables.get(&table.name).is_some_and(|rows| !rows.is_empty()) {
            continue;
        }
        for u in &table.unsupported {
            out.push(ConstraintViolation {
                kind: ViolationKind::UnsupportedConstraint,
                table: table.name.clone(),
                row_key: None,
                constraint: None,
                detail: format!("unsupported schema object was not verified: {u}"),
            });
        }
        for (k, chk) in table.checks.iter().enumerate() {
            if !checks.contains(&(t, k)) {
                out.push(ConstraintViolation {
                    kind: ViolationKind::UnsupportedConstraint,
                    table: table.name.clone(),
                    row_key: None,
                    constraint: Some(chk.name.clone()),
                    detail: "CHECK constraint is outside the supported predicate subset and was not verified".into(),
                });
            }
        }
        for obj in &idx.schema.unsupported {
            let prefix = format!("{}.", table.name);
            if obj.object == table.name || obj.object.starts_with(&prefix) {
                out.push(ConstraintViolation {
                    kind: ViolationKind::UnsupportedConstraint,
                    table: table.name.clone(),
                    row_key: None,
                    constraint: Some(obj.object.clone()),
                    detail: format!("unsupported schema object was not verified: {}", obj.reason),
                });
            }
        }
    }
    out
}

/// `candidate.generate`.
pub fn generate(inp: &CandidateGenerateInput, deadline: &Deadline) -> EngineResult<CandidateGenerateResult> {
    check_generate_input(inp)?;
    let idx = SchemaIndex::new(&inp.schema)?;
    let analysis = SccAnalysis::new(&idx);
    let gen = Gen { seed: inp.seed };
    let max_rows = usize::try_from(inp.max_rows).unwrap_or(usize::MAX);

    let mut scopes = Vec::with_capacity(inp.predicates.len());
    for sp in &inp.predicates {
        scopes.push(analyze_scoped(&idx, sp).map_err(|e| e.into_failure(&sp.id))?);
    }
    let mut min_rows = vec![0usize; idx.tables.len()];
    for tg in &inp.targets {
        let t = idx.table(&tg.table).ok_or_else(|| {
            EngineFailure::schema(format!("target table {} is not part of the schema", tg.table)).detail("table", tg.table.clone())
        })?;
        min_rows[t] = min_rows[t].max(tg.min_rows as usize);
    }
    let forbidden: HashSet<String> = inp.forbidden_values.iter().cloned().collect();
    let facts = table_facts(&idx);

    let data = match (&inp.base_fixture, inp.strategy) {
        (None, GenerateStrategy::Mutation) => {
            return Err(EngineFailure::invalid("strategy mutation requires base_fixture"));
        }
        (Some(base), _) => {
            let loaded = load(&idx, base, deadline)?;
            loaded.require_known()?;
            Dataset::from_borrowed(&loaded.data)
        }
        (None, _) => {
            let mut tables = HashSet::new();
            let mut fks = HashSet::new();
            for (sp, scope) in inp.predicates.iter().zip(&scopes) {
                plan::predicate_needs(&idx, *scope, &sp.predicate, &mut tables, &mut fks);
            }
            let counts = plan::plan_counts(&idx, &facts, &min_rows, &tables, &fks, max_rows)?;
            plan::build(&idx, &analysis, &facts, &gen, &counts, deadline)?
        }
    };
    if data.total_rows() > max_rows {
        return Err(EngineFailure::budget(format!("base_fixture has {} rows but max_rows is {max_rows}", data.total_rows()))
            .detail("max_rows", max_rows as u64));
    }
    let base_derived = inp.base_fixture.is_some();
    let mut work = Work::new(&idx, &analysis, gen, deadline, data, max_rows, min_rows);
    let sensitive = privacy::sensitive_columns(&work, &inp.sensitive_columns)?;
    if base_derived {
        privacy::scrub_sensitive(&mut work, &sensitive, &forbidden)?;
    }
    privacy::scrub_forbidden(&mut work, &forbidden)?;

    match inp.strategy {
        GenerateStrategy::Mutation => {
            let preds: Vec<&Predicate> = inp.predicates.iter().map(|p| &p.predicate).collect();
            mutate::apply_mutation(&mut work, &preds, inp.mutation_index)?;
        }
        GenerateStrategy::Targeted | GenerateStrategy::NegativeControl => {
            let negative = inp.strategy == GenerateStrategy::NegativeControl;
            let mut checks: Vec<Goal> = Vec::new();
            for (t, k) in evaluable_checks(&idx) {
                if let Some(p) = idx.def(t).checks[k].predicate.as_ref() {
                    checks.push(Goal { pred: p, scope: Some(t), need: Need::All(Want::NotFalse) });
                }
            }
            let mut rules = Vec::new();
            let mut witnesses = Vec::new();
            let mut any_trigger = false;
            for (sp, scope) in inp.predicates.iter().zip(&scopes) {
                let trigger = matches!(need_for(sp.quantifier, sp.negate, true), Need::Some(_));
                any_trigger |= trigger;
                let desired = !(negative && trigger);
                let goal = Goal::new(&work, &sp.predicate, *scope, need_for(sp.quantifier, sp.negate, desired));
                match goal.need {
                    Need::All(_) => rules.push(goal),
                    Need::Some(_) => witnesses.push(goal),
                }
            }
            if negative && !any_trigger {
                return Err(EngineFailure::invalid(
                    "negative_control needs at least one witness predicate (exists, or negated forall) to make false",
                ));
            }
            let goals: Vec<Goal> = checks.into_iter().chain(rules).chain(witnesses).collect();
            solve::solve_goals(&mut work, &goals)?;
        }
    }
    privacy::scrub_forbidden(&mut work, &forbidden)?;
    if work.total_rows() > max_rows {
        return Err(EngineFailure::budget(format!("generated fixture exceeds max_rows {max_rows}")).detail("max_rows", max_rows as u64));
    }

    let fixture = work.data.to_fixture(&idx);
    drop(work);
    let (candidate_hash, bytes) = fixture_hash(&fixture);
    let loaded = load(&idx, &fixture, deadline)?;
    let mut violations = validate_data(&idx, &analysis, &loaded.data, Some(&loaded), deadline)?;
    violations.extend(unverified_constraints(&idx, &fixture));
    let ctx = EvalCtx::new(&idx, &loaded.data, deadline);
    let mut satisfied = Vec::new();
    let mut unsatisfied = Vec::new();
    for (sp, scope) in inp.predicates.iter().zip(&scopes) {
        if ctx.holds(sp, *scope) {
            satisfied.push(sp.id.clone());
        } else {
            unsatisfied.push(sp.id.clone());
        }
    }
    ctx.take_failure()?;
    Ok(CandidateGenerateResult {
        row_count: fixture.row_count() as u64,
        fixture,
        candidate_hash,
        bytes,
        satisfied,
        unsatisfied,
        violations,
        provenance: GenerationProvenance {
            seed: inp.seed,
            generator_version: GENERATOR_VERSION.to_string(),
            strategy: inp.strategy.as_str().to_string(),
            mutation_index: inp.mutation_index,
        },
    })
}
