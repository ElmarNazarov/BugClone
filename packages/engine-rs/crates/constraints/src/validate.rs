// SPDX-License-Identifier: Apache-2.0
//! `graph.validate`: fixture validation against schema constraints (T-07, FR-28, FR-31).
//!
//! Violations are reported per row with the row key; messages name columns and constraints but
//! never echo cell values.

use std::collections::HashMap;

use protocol::{ColumnDefault, ConstraintViolation, Deadline, EngineResult, Fixture, FixtureValue, GraphValidateResult, ViolationKind};

use crate::data::{index_rows, key_of, load, row_key, Dataset, Loaded};
use crate::eval::{analyze_predicate, EvalCtx, Tri};
use crate::graph::{tarjan_scc, SccAnalysis};
use crate::schema::SchemaIndex;
use crate::values::{check_type, key_map, KeyMap};

/// Schema-level unsupported entries: declared unsupported objects, opaque or unevaluable CHECK
/// constraints, and unloadable cycles.
pub fn schema_unsupported(idx: &SchemaIndex, analysis: &SccAnalysis) -> Vec<String> {
    let mut out = Vec::new();
    for u in &idx.schema.unsupported {
        out.push(format!("{}: {}", u.object, u.reason));
    }
    for (t, table) in idx.schema.tables.iter().enumerate() {
        for u in &table.unsupported {
            out.push(format!("{}: {u}", table.name));
        }
        for chk in &table.checks {
            match (&chk.predicate, chk.supported) {
                (Some(p), true) => {
                    if let Err(issue) = analyze_predicate(idx, Some(t), p) {
                        out.push(format!("check {}.{}: {}", table.name, chk.name, issue.message()));
                    }
                }
                _ => out.push(format!("check {}.{}: expression is not expressed in the supported predicate subset", table.name, chk.name)),
            }
        }
    }
    out.extend(analysis.unsupported(idx));
    out
}

/// Indices of evaluable CHECK constraints per table: `(table, check index)`.
pub fn evaluable_checks(idx: &SchemaIndex) -> Vec<(usize, usize)> {
    let mut out = Vec::new();
    for (t, table) in idx.schema.tables.iter().enumerate() {
        for (k, chk) in table.checks.iter().enumerate() {
            if let (Some(p), true) = (&chk.predicate, chk.supported) {
                if analyze_predicate(idx, Some(t), p).is_ok() {
                    out.push((t, k));
                }
            }
        }
    }
    out
}

fn violation(
    kind: ViolationKind,
    table: &str,
    row_key: Option<Vec<FixtureValue>>,
    constraint: Option<String>,
    detail: String,
) -> ConstraintViolation {
    ConstraintViolation { kind, table: table.to_string(), row_key, constraint, detail }
}

/// Validate `data` (already resolved against the schema). `loaded` supplies unknown tables and
/// columns when validating a raw fixture.
pub fn validate_data<V: std::borrow::Borrow<FixtureValue>>(
    idx: &SchemaIndex,
    analysis: &SccAnalysis,
    data: &Dataset<V>,
    loaded: Option<&Loaded>,
    deadline: &Deadline,
) -> EngineResult<Vec<ConstraintViolation>> {
    let mut out = Vec::new();
    if let Some(l) = loaded {
        for t in &l.unknown_tables {
            out.push(violation(ViolationKind::UnknownTable, t, None, None, "table is not part of the schema".into()));
        }
    }
    let mut unknown_cols: HashMap<usize, Vec<(usize, &str)>> = HashMap::new();
    if let Some(l) = loaded {
        for (t, r, c) in &l.unknown_columns {
            unknown_cols.entry(*t).or_default().push((*r, c.as_str()));
        }
    }
    let checks = evaluable_checks(idx);
    let ctx = EvalCtx::new(idx, data, deadline);
    for t in 0..idx.tables.len() {
        let info = &idx.tables[t];
        let def = idx.def(t);
        let name = &info.name;
        let rows = data.rows(t);
        if let Some(list) = unknown_cols.get(&t) {
            for &(r, c) in list {
                out.push(violation(
                    ViolationKind::UnknownColumn,
                    name,
                    Some(row_key(idx, data, t, r)),
                    None,
                    format!("column {c} is not part of the table"),
                ));
            }
        }
        // row-local checks
        for r in 0..rows {
            deadline.tick()?;
            let mut key: Option<Vec<FixtureValue>> = None;
            let mut rk = || key.get_or_insert_with(|| row_key(idx, data, t, r)).clone();
            for (c, col) in def.columns.iter().enumerate() {
                let present = data.present(t, r, c);
                let v = data.value(t, r, c);
                let in_pk = info.pk.contains(&c);
                if in_pk {
                    if v.is_null() {
                        out.push(violation(
                            ViolationKind::PkNull,
                            name,
                            Some(rk()),
                            None,
                            format!("primary key column {} is {}", col.name, if present { "null" } else { "missing" }),
                        ));
                    }
                } else if v.is_null() && info.not_null[c] && (present || (col.default == ColumnDefault::None && !col.is_generated())) {
                    out.push(violation(
                        ViolationKind::NotNull,
                        name,
                        Some(rk()),
                        None,
                        format!("column {} is NOT NULL{}", col.name, if present { "" } else { " and has no default" }),
                    ));
                }
                if !v.is_null() {
                    if let Err(msg) = check_type(&col.ty, v) {
                        out.push(violation(ViolationKind::TypeMismatch, name, Some(rk()), None, format!("column {}: {msg}", col.name)));
                    }
                }
            }
        }
        // primary key duplicates
        if !info.pk.is_empty() {
            let mut seen: KeyMap<usize> = key_map(rows);
            for r in 0..rows {
                deadline.tick()?;
                if let Some(k) = key_of(idx, data, t, r, &info.pk, t, &info.pk) {
                    if let Some(first) = seen.get(&k) {
                        out.push(violation(
                            ViolationKind::PkDuplicate,
                            name,
                            Some(row_key(idx, data, t, r)),
                            None,
                            format!("duplicate primary key (first seen at row {first})"),
                        ));
                    } else {
                        seen.insert(k, r);
                    }
                }
            }
        }
        // unique constraints (NULLs are distinct)
        for (uname, cols) in &info.uniques {
            let mut seen: KeyMap<usize> = key_map(rows);
            for r in 0..rows {
                deadline.tick()?;
                if let Some(k) = key_of(idx, data, t, r, cols, t, cols) {
                    if let Some(first) = seen.get(&k) {
                        out.push(violation(
                            ViolationKind::UniqueViolation,
                            name,
                            Some(row_key(idx, data, t, r)),
                            Some(uname.clone()),
                            format!("duplicate value (first seen at row {first})"),
                        ));
                    } else {
                        seen.insert(k, r);
                    }
                }
            }
        }
        // foreign keys
        for &f in &info.fks {
            let fk = &idx.fks[f];
            let parents = index_rows(idx, data, fk.ref_table, &fk.ref_cols, deadline)?;
            for r in 0..rows {
                deadline.tick()?;
                if let Some(k) = key_of(idx, data, t, r, &fk.cols, fk.ref_table, &fk.ref_cols) {
                    if !parents.contains_key(&k) {
                        out.push(violation(
                            ViolationKind::FkOrphan,
                            name,
                            Some(row_key(idx, data, t, r)),
                            Some(fk.name.clone()),
                            format!("no {} row matches the referenced key", idx.tables[fk.ref_table].name),
                        ));
                    }
                }
            }
        }
        // CHECK constraints in the predicate subset
        for &(ct, k) in checks.iter().filter(|(ct, _)| *ct == t) {
            let chk = &idx.def(ct).checks[k];
            let pred = chk.predicate.as_ref().expect("evaluable check has a predicate");
            for r in 0..rows {
                deadline.tick()?;
                if ctx.eval_pred(Some((t, r)), pred) == Tri::False {
                    out.push(violation(
                        ViolationKind::CheckFailed,
                        name,
                        Some(row_key(idx, data, t, r)),
                        Some(chk.name.clone()),
                        "CHECK constraint evaluates to false".into(),
                    ));
                }
            }
        }
        ctx.take_failure()?;
    }
    out.extend(cycle_violations(idx, analysis, data, deadline)?);
    Ok(out)
}

/// Data-level loadability of cyclic components: rows of unloadable cycles, non-null references
/// along back edges, and row cycles through non-deferrable self references.
fn cycle_violations<V: std::borrow::Borrow<FixtureValue>>(
    idx: &SchemaIndex,
    analysis: &SccAnalysis,
    data: &Dataset<V>,
    deadline: &Deadline,
) -> EngineResult<Vec<ConstraintViolation>> {
    let mut out = Vec::new();
    for &c in &analysis.order {
        if !analysis.cyclic[c] {
            continue;
        }
        let names = analysis.names(idx, c).join(", ");
        if !analysis.loadable[c] {
            for &t in &analysis.comps[c] {
                if data.rows(t) > 0 {
                    out.push(violation(
                        ViolationKind::UnsupportedCycle,
                        &idx.tables[t].name,
                        None,
                        None,
                        format!("table belongs to the unloadable cycle [{names}]"),
                    ));
                }
            }
            continue;
        }
        for &t in &analysis.comps[c] {
            for &f in &idx.tables[t].fks {
                if !analysis.is_back_edge(idx, f) {
                    continue;
                }
                let fk = &idx.fks[f];
                for r in 0..data.rows(t) {
                    deadline.tick()?;
                    if fk.cols.iter().all(|&col| !data.value(t, r, col).is_null()) {
                        out.push(violation(
                            ViolationKind::UnsupportedCycle,
                            &idx.tables[t].name,
                            Some(row_key(idx, data, t, r)),
                            Some(fk.name.clone()),
                            format!("non-deferrable reference against the load order of cycle [{names}] needs a two-phase load"),
                        ));
                    }
                }
            }
            let self_fks: Vec<usize> =
                idx.tables[t].fks.iter().copied().filter(|&f| idx.fks[f].is_self() && !idx.fks[f].deferrable).collect();
            if self_fks.is_empty() {
                continue;
            }
            let n = data.rows(t);
            let mut adj = vec![Vec::new(); n];
            for &f in &self_fks {
                let fk = &idx.fks[f];
                let parents = index_rows(idx, data, t, &fk.ref_cols, deadline)?;
                for (r, edges) in adj.iter_mut().enumerate() {
                    if let Some(k) = key_of(idx, data, t, r, &fk.cols, t, &fk.ref_cols) {
                        if let Some(ps) = parents.get(&k) {
                            edges.extend(ps.iter().map(|&p| p as usize).filter(|&p| p != r));
                        }
                    }
                }
            }
            let fk_names: Vec<&str> = self_fks.iter().map(|&f| idx.fks[f].name.as_str()).collect();
            let mut on_cycle: Vec<usize> = tarjan_scc(n, &adj).into_iter().filter(|s| s.len() > 1).flatten().collect();
            on_cycle.sort_unstable();
            for r in on_cycle {
                out.push(violation(
                    ViolationKind::UnsupportedCycle,
                    &idx.tables[t].name,
                    Some(row_key(idx, data, t, r)),
                    Some(fk_names.join(",")),
                    "rows reference each other in a cycle through a non-deferrable foreign key".into(),
                ));
            }
        }
    }
    Ok(out)
}

/// `graph.validate`.
pub fn validate_fixture(idx: &SchemaIndex, fixture: &Fixture, deadline: &Deadline) -> EngineResult<GraphValidateResult> {
    let analysis = SccAnalysis::new(idx);
    let loaded = load(idx, fixture, deadline)?;
    let violations = validate_data(idx, &analysis, &loaded.data, Some(&loaded), deadline)?;
    Ok(GraphValidateResult {
        valid: violations.is_empty(),
        violations,
        load_order: analysis.load_order(idx),
        deferred_groups: analysis.deferred_groups(idx),
        unsupported: schema_unsupported(idx, &analysis),
    })
}

#[cfg(test)]
mod tests {
    use super::*;
    use protocol::DatasetSchema;

    fn run(schema: &str, fixture: &str) -> GraphValidateResult {
        let s: DatasetSchema = serde_json::from_str(schema).unwrap();
        let f: Fixture = serde_json::from_str(fixture).unwrap();
        let idx = SchemaIndex::new(&s).unwrap();
        validate_fixture(&idx, &f, &Deadline::unlimited()).unwrap()
    }

    const SCHEMA: &str = r#"{"tables":[
      {"name":"p","primary_key":["a","b"],"columns":[
         {"name":"a","type":{"kind":"integer"},"nullable":false},
         {"name":"b","type":{"kind":"varchar","length":3},"nullable":false},
         {"name":"n","type":{"kind":"integer"},"nullable":false}],
       "uniques":[{"name":"p_n","columns":["n"]}],
       "checks":[{"name":"n_pos","expression":"n > 0","supported":true,
                  "predicate":{"kind":"cmp","left":{"kind":"col","table":"p","column":"n"},"op":"gt","right":{"kind":"lit","value":0}}},
                 {"name":"opaque","expression":"weird(n)"}]},
      {"name":"c","primary_key":["id"],"columns":[
         {"name":"id","type":{"kind":"integer"},"nullable":false},
         {"name":"pa","type":{"kind":"integer"}},
         {"name":"pb","type":{"kind":"varchar"}},
         {"name":"parent","type":{"kind":"integer"}}],
       "foreign_keys":[{"name":"c_p","columns":["pa","pb"],"ref_table":"p","ref_columns":["a","b"]},
                       {"name":"c_tree","columns":["parent"],"ref_table":"c","ref_columns":["id"]}]}
    ]}"#;

    #[test]
    fn valid_fixture_passes() {
        let r = run(
            SCHEMA,
            r#"{"tables":{"p":[{"a":1,"b":"x","n":1}],"c":[{"id":1,"pa":1,"pb":"x","parent":null},{"id":2,"pa":null,"pb":"zz","parent":1}]}}"#,
        );
        assert!(r.valid, "{:?}", r.violations);
        assert_eq!(r.load_order, vec![vec!["p".to_string()], vec!["c".to_string()]]);
        assert!(r.unsupported.iter().any(|u| u.contains("opaque")));
    }

    // req: T-07
    #[test]
    fn every_violation_kind_detected() {
        let r = run(
            SCHEMA,
            r#"{"tables":{
              "p":[{"a":1,"b":"x","n":1},{"a":1,"b":"x","n":1},{"a":2,"b":"long!","n":-1},{"a":null,"b":"y","n":5}],
              "c":[{"id":1,"pa":9,"pb":"q","parent":2},{"id":2,"pa":null,"pb":null,"parent":1,"ghost":3},{"id":3,"pa":"1","pb":"x","parent":null}],
              "zzz":[{}]
            }}"#,
        );
        let kinds: Vec<ViolationKind> = r.violations.iter().map(|v| v.kind).collect();
        for k in [
            ViolationKind::UnknownTable,
            ViolationKind::UnknownColumn,
            ViolationKind::PkDuplicate,
            ViolationKind::PkNull,
            ViolationKind::UniqueViolation,
            ViolationKind::TypeMismatch,
            ViolationKind::CheckFailed,
            ViolationKind::FkOrphan,
            ViolationKind::UnsupportedCycle,
        ] {
            assert!(kinds.contains(&k), "missing {k:?} in {kinds:?}");
        }
        assert!(!r.valid);
        // details name columns and constraints, never cell values
        assert!(r.violations.iter().all(|v| !v.detail.contains("long!")));
    }

    #[test]
    fn missing_not_null_without_default() {
        let r = run(SCHEMA, r#"{"tables":{"p":[{"a":1,"b":"x"}]}}"#);
        assert_eq!(r.violations.len(), 1);
        assert_eq!(r.violations[0].kind, ViolationKind::NotNull);
    }
}
