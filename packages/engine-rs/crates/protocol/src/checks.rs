//! Field constraints that the Python models enforce with `Field(...)` arguments (min/max length,
//! ranges, id pattern). Violations map to `INVALID_INPUT`.

use crate::dataset::{
    DatasetSchema, Expr, Predicate, ScopedPredicate, TableTarget,
};
use crate::engine::{CandidateGenerateInput, ReduceNextInput};
use crate::error::{EngineFailure, EngineResult};

fn fail(path: &str, what: &str) -> EngineFailure {
    EngineFailure::invalid(format!("{path}: {what}")).detail("field", path.to_string())
}

pub fn check_schema(s: &DatasetSchema) -> EngineResult<()> {
    for (ti, t) in s.tables.iter().enumerate() {
        let p = format!("schema.tables[{ti}]");
        if t.columns.is_empty() {
            return Err(fail(&format!("{p}.columns"), "at least one column is required"));
        }
        for (ci, c) in t.columns.iter().enumerate() {
            let cp = format!("{p}.columns[{ci}].type");
            if c.ty.length == Some(0) {
                return Err(fail(&format!("{cp}.length"), "must be >= 1"));
            }
            if c.ty.precision == Some(0) {
                return Err(fail(&format!("{cp}.precision"), "must be >= 1"));
            }
        }
        for (fi, fk) in t.foreign_keys.iter().enumerate() {
            if fk.columns.is_empty() || fk.ref_columns.is_empty() {
                return Err(fail(&format!("{p}.foreign_keys[{fi}]"), "columns and ref_columns need at least one entry"));
            }
        }
        for (ui, u) in t.uniques.iter().enumerate() {
            if u.columns.is_empty() {
                return Err(fail(&format!("{p}.uniques[{ui}].columns"), "at least one column is required"));
            }
        }
        for (ki, chk) in t.checks.iter().enumerate() {
            if let Some(pred) = &chk.predicate {
                check_predicate(pred, &format!("{p}.checks[{ki}].predicate"))?;
            }
        }
    }
    Ok(())
}

fn check_expr(e: &Expr, path: &str) -> EngineResult<()> {
    match e {
        Expr::Arith(a) => {
            check_expr(&a.left, &format!("{path}.left"))?;
            check_expr(&a.right, &format!("{path}.right"))
        }
        Expr::Len(l) => check_expr(&l.arg, &format!("{path}.arg")),
        _ => Ok(()),
    }
}

pub fn check_predicate(p: &Predicate, path: &str) -> EngineResult<()> {
    match p {
        Predicate::Cmp(c) => {
            check_expr(&c.left, &format!("{path}.left"))?;
            check_expr(&c.right, &format!("{path}.right"))
        }
        Predicate::In(i) => {
            if i.values.is_empty() || i.values.len() > 1000 {
                return Err(fail(&format!("{path}.values"), "must contain between 1 and 1000 values"));
            }
            check_expr(&i.expr, &format!("{path}.expr"))
        }
        Predicate::Regex(r) => {
            if r.pattern.chars().count() > 128 {
                return Err(fail(&format!("{path}.pattern"), "at most 128 characters"));
            }
            if r.max_length == 0 || r.max_length > 4096 {
                return Err(fail(&format!("{path}.max_length"), "must be between 1 and 4096"));
            }
            check_expr(&r.expr, &format!("{path}.expr"))
        }
        Predicate::IsNull(n) | Predicate::NotNull(n) => check_expr(&n.expr, &format!("{path}.expr")),
        Predicate::Unique(u) => {
            if u.columns.is_empty() {
                return Err(fail(&format!("{path}.columns"), "at least one column is required"));
            }
            Ok(())
        }
        Predicate::DateRange(d) => check_expr(&d.expr, &format!("{path}.expr")),
        Predicate::Transition(_) => Ok(()),
        Predicate::And(b) | Predicate::Or(b) | Predicate::Not(b) => {
            if b.args.is_empty() {
                return Err(fail(&format!("{path}.args"), "at least one argument is required"));
            }
            for (i, a) in b.args.iter().enumerate() {
                check_predicate(a, &format!("{path}.args[{i}]"))?;
            }
            Ok(())
        }
    }
}

/// `^[a-z0-9][a-z0-9_\-]{0,63}$`
pub fn valid_predicate_id(id: &str) -> bool {
    let bytes = id.as_bytes();
    if bytes.is_empty() || bytes.len() > 64 {
        return false;
    }
    let head_ok = bytes[0].is_ascii_lowercase() || bytes[0].is_ascii_digit();
    head_ok
        && bytes[1..]
            .iter()
            .all(|b| b.is_ascii_lowercase() || b.is_ascii_digit() || *b == b'_' || *b == b'-')
}

pub fn check_scoped(sp: &ScopedPredicate, path: &str) -> EngineResult<()> {
    if !valid_predicate_id(&sp.id) {
        return Err(fail(&format!("{path}.id"), "must match ^[a-z0-9][a-z0-9_-]{0,63}$"));
    }
    check_predicate(&sp.predicate, &format!("{path}.predicate"))
}

pub fn check_target(t: &TableTarget, path: &str) -> EngineResult<()> {
    if t.min_rows > 100_000 {
        return Err(fail(&format!("{path}.min_rows"), "must be between 0 and 100000"));
    }
    Ok(())
}

pub fn check_generate_input(inp: &CandidateGenerateInput) -> EngineResult<()> {
    check_schema(&inp.schema)?;
    for (i, sp) in inp.predicates.iter().enumerate() {
        check_scoped(sp, &format!("predicates[{i}]"))?;
    }
    for (i, t) in inp.targets.iter().enumerate() {
        check_target(t, &format!("targets[{i}]"))?;
    }
    if inp.max_rows == 0 || inp.max_rows > 1_000_000 {
        return Err(fail("max_rows", "must be between 1 and 1000000"));
    }
    Ok(())
}

pub fn check_reduce_input(inp: &ReduceNextInput) -> EngineResult<()> {
    check_schema(&inp.schema)?;
    if inp.max_evaluations == 0 {
        return Err(fail("max_evaluations", "must be >= 1"));
    }
    Ok(())
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn predicate_id_pattern() {
        assert!(valid_predicate_id("overship"));
        assert!(valid_predicate_id("0a_-b"));
        assert!(!valid_predicate_id(""));
        assert!(!valid_predicate_id("_a"));
        assert!(!valid_predicate_id("Abc"));
        assert!(!valid_predicate_id(&"a".repeat(65)));
        assert!(valid_predicate_id(&"a".repeat(64)));
    }
}
