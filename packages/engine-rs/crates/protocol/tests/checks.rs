// SPDX-License-Identifier: Apache-2.0
//! Field constraints of engine requests (`protocol::checks`): ill-formed input is rejected with
//! `INVALID_INPUT` and a `field` detail naming the offending path.

use protocol::checks::{check_generate_input, check_predicate, check_reduce_input, check_schema, check_scoped, check_target};
use protocol::{
    CandidateGenerateInput, DatasetSchema, EngineErrorCode, EngineFailure, EngineResult, Predicate, ReduceNextInput, ScopedPredicate,
    TableTarget,
};
use serde_json::{json, Value};

fn base_schema() -> Value {
    json!({"tables":[
      {"name":"public.customers","primary_key":["id"],"columns":[
         {"name":"id","type":{"kind":"integer"},"nullable":false},
         {"name":"email","type":{"kind":"varchar","length":64}},
         {"name":"balance","type":{"kind":"numeric","precision":10,"scale":2}}],
       "uniques":[{"name":"customers_email_key","columns":["email"]}],
       "checks":[{"name":"balance_ok","expression":"balance >= 0","supported":true,
         "predicate":{"kind":"cmp","left":{"kind":"col","table":"public.customers","column":"balance"},"op":"ge","right":{"kind":"lit","value":0}}}]},
      {"name":"public.orders","primary_key":["id"],"columns":[
         {"name":"id","type":{"kind":"integer"},"nullable":false},
         {"name":"customer_id","type":{"kind":"integer"}}],
       "foreign_keys":[{"name":"orders_customer","columns":["customer_id"],"ref_table":"public.customers","ref_columns":["id"]}]}
    ]})
}

fn schema(v: Value) -> DatasetSchema {
    serde_json::from_value(v).unwrap()
}

fn pred(v: Value) -> Predicate {
    serde_json::from_value(v).unwrap()
}

fn rejected(r: EngineResult<()>, field: &str) -> EngineFailure {
    let err = r.expect_err("input must be rejected");
    assert_eq!(err.code, EngineErrorCode::InvalidInput);
    assert_eq!(err.details["field"], field);
    assert!(err.message.starts_with(&format!("{field}: ")), "message: {}", err.message);
    err
}

fn col() -> Value {
    json!({"kind":"col","table":"public.customers","column":"email"})
}

// req: T-07
#[test]
fn well_formed_schema_passes() {
    assert_eq!(check_schema(&schema(base_schema())), Ok(()));
}

// req: T-07
#[test]
fn ill_formed_schema_parts_are_named() {
    let mut v = base_schema();
    v["tables"][1]["columns"] = json!([]);
    rejected(check_schema(&schema(v)), "schema.tables[1].columns");

    let mut v = base_schema();
    v["tables"][0]["columns"][1]["type"]["length"] = json!(0);
    rejected(check_schema(&schema(v)), "schema.tables[0].columns[1].type.length");

    let mut v = base_schema();
    v["tables"][0]["columns"][2]["type"]["precision"] = json!(0);
    rejected(check_schema(&schema(v)), "schema.tables[0].columns[2].type.precision");

    let mut v = base_schema();
    v["tables"][1]["foreign_keys"][0]["columns"] = json!([]);
    rejected(check_schema(&schema(v)), "schema.tables[1].foreign_keys[0]");
    let mut v = base_schema();
    v["tables"][1]["foreign_keys"][0]["ref_columns"] = json!([]);
    rejected(check_schema(&schema(v)), "schema.tables[1].foreign_keys[0]");

    let mut v = base_schema();
    v["tables"][0]["uniques"][0]["columns"] = json!([]);
    rejected(check_schema(&schema(v)), "schema.tables[0].uniques[0].columns");

    let mut v = base_schema();
    v["tables"][0]["checks"][0]["predicate"] = json!({"kind":"in","expr":col(),"values":[]});
    rejected(check_schema(&schema(v)), "schema.tables[0].checks[0].predicate.values");
}

// req: T-07
#[test]
fn predicate_limits() {
    let ok = pred(json!({"kind":"and","args":[
        {"kind":"in","expr":{"kind":"len","arg":col()},"values":[1]},
        {"kind":"regex","expr":col(),"pattern":"^a","max_length":4096},
        {"kind":"is_null","expr":{"kind":"arith","op":"add","left":{"kind":"lit","value":1},"right":{"kind":"lit","value":2}}},
        {"kind":"unique","table":"public.customers","columns":["email"]},
        {"kind":"date_range","expr":col(),"min":"2024-01-01"},
        {"kind":"transition","table":"public.customers","column":"email","allowed":[["a","b"]]}]}));
    assert_eq!(check_predicate(&ok, "p"), Ok(()));

    let values: Vec<i32> = (0..1001).collect();
    rejected(check_predicate(&pred(json!({"kind":"in","expr":col(),"values":values})), "p"), "p.values");
    let values: Vec<i32> = (0..1000).collect();
    assert_eq!(check_predicate(&pred(json!({"kind":"in","expr":col(),"values":values})), "p"), Ok(()));

    let long = "a".repeat(129);
    rejected(check_predicate(&pred(json!({"kind":"regex","expr":col(),"pattern":long})), "p"), "p.pattern");
    assert_eq!(
        check_predicate(&pred(json!({"kind":"regex","expr":col(),"pattern":"é".repeat(128)})), "p"),
        Ok(()),
        "characters, not bytes"
    );
    for max in [0, 4097] {
        rejected(check_predicate(&pred(json!({"kind":"regex","expr":col(),"pattern":"a","max_length":max})), "p"), "p.max_length");
    }
    rejected(check_predicate(&pred(json!({"kind":"unique","table":"public.customers","columns":[]})), "p"), "p.columns");
    for kind in ["and", "or", "not"] {
        rejected(check_predicate(&pred(json!({"kind":kind,"args":[]})), "p"), "p.args");
    }
    let nested = pred(json!({"kind":"not","args":[{"kind":"or","args":[
        {"kind":"is_null","expr":col()},{"kind":"in","expr":col(),"values":[]}]}]}));
    rejected(check_predicate(&nested, "p"), "p.args[0].args[1].values");
}

// req: T-07
#[test]
fn scoped_predicate_ids_and_targets() {
    let sp =
        |id: &str| -> ScopedPredicate { serde_json::from_value(json!({"id":id,"predicate":{"kind":"is_null","expr":col()}})).unwrap() };
    assert_eq!(check_scoped(&sp("overship-1"), "predicates[0]"), Ok(()));
    rejected(check_scoped(&sp("Over Ship"), "predicates[0]"), "predicates[0].id");
    let bad_body: ScopedPredicate = serde_json::from_value(json!({"id":"ok","predicate":{"kind":"and","args":[]}})).unwrap();
    rejected(check_scoped(&bad_body, "predicates[2]"), "predicates[2].predicate.args");

    let target = |min_rows: u32| TableTarget { table: "public.customers".into(), min_rows };
    assert_eq!(check_target(&target(100_000), "targets[0]"), Ok(()));
    rejected(check_target(&target(100_001), "targets[0]"), "targets[0].min_rows");
}

fn generate_input(extra: Value) -> CandidateGenerateInput {
    let mut v = json!({"schema": base_schema(), "predicates":[{"id":"p","predicate":{"kind":"is_null","expr":col()}}],
                       "targets":[{"table":"public.customers","min_rows":2}]});
    for (k, val) in extra.as_object().unwrap() {
        v[k] = val.clone();
    }
    serde_json::from_value(v).unwrap()
}

// req: T-07
#[test]
fn generate_input_checks_every_part() {
    assert_eq!(check_generate_input(&generate_input(json!({}))), Ok(()));
    rejected(check_generate_input(&generate_input(json!({"max_rows":0}))), "max_rows");
    rejected(check_generate_input(&generate_input(json!({"max_rows":1_000_001}))), "max_rows");
    assert_eq!(check_generate_input(&generate_input(json!({"max_rows":1_000_000}))), Ok(()));
    rejected(
        check_generate_input(&generate_input(
            json!({"predicates":[{"id":"ok","predicate":{"kind":"is_null","expr":col()}},{"id":"_bad","predicate":{"kind":"is_null","expr":col()}}]}),
        )),
        "predicates[1].id",
    );
    rejected(
        check_generate_input(&generate_input(json!({"targets":[{"table":"public.orders","min_rows":200_000}]}))),
        "targets[0].min_rows",
    );
    let mut bad_schema = base_schema();
    bad_schema["tables"][0]["columns"] = json!([]);
    rejected(check_generate_input(&generate_input(json!({"schema":bad_schema}))), "schema.tables[0].columns");
}

// req: T-07
#[test]
fn reduce_input_needs_an_evaluation_budget() {
    let input = |schema: Value, max_evaluations: u64| -> ReduceNextInput {
        serde_json::from_value(json!({"schema":schema,"reference_fixture":{"tables":{}},"max_evaluations":max_evaluations})).unwrap()
    };
    assert_eq!(check_reduce_input(&input(base_schema(), 1)), Ok(()));
    rejected(check_reduce_input(&input(base_schema(), 0)), "max_evaluations");
    let mut bad = base_schema();
    bad["tables"][0]["uniques"][0]["columns"] = json!([]);
    rejected(check_reduce_input(&input(bad, 5)), "schema.tables[0].uniques[0].columns");
}
