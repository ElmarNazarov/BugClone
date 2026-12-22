// SPDX-License-Identifier: Apache-2.0
//! Predicate DSL semantics (§7.5 "Compile predicates"): SQL three-valued logic, scope inference,
//! static analysis issues, NULL/opaque propagation through expressions and aggregates, and
//! deadline failures surfaced by the evaluation context. Synthetic data only.

use constraints::data::load;
use constraints::eval::{analyze_scoped, cmp_tri, compile_regex, fk_path, has_aggregate, scope_of, EvalCtx, PredIssue, Tri};
use constraints::values::lit_val;
use constraints::SchemaIndex;
use protocol::{CmpOp, DatasetSchema, Deadline, EngineErrorCode, Fixture, Predicate, ScopedPredicate};
use serde_json::json;

use Tri::{False as F, True as T, Unknown as U};

/// customers <- orders <- items (two hops), with typed columns for every evaluation path.
const SCHEMA: &str = r#"{"tables":[
  {"name":"public.customers","primary_key":["id"],"columns":[
     {"name":"id","type":{"kind":"integer"},"nullable":false},
     {"name":"name","type":{"kind":"text"}},
     {"name":"tier","type":{"kind":"enum","enum_values":["basic","gold"]}}]},
  {"name":"public.orders","primary_key":["id"],"columns":[
     {"name":"id","type":{"kind":"integer"},"nullable":false},
     {"name":"customer_id","type":{"kind":"integer"}},
     {"name":"quantity","type":{"kind":"integer"},"nullable":false},
     {"name":"total","type":{"kind":"numeric"}},
     {"name":"status","type":{"kind":"text"}},
     {"name":"placed","type":{"kind":"date"}},
     {"name":"slot","type":{"kind":"time"}},
     {"name":"note","type":{"kind":"text"}}],
   "foreign_keys":[{"name":"orders_customer","columns":["customer_id"],"ref_table":"public.customers","ref_columns":["id"]}]},
  {"name":"public.items","primary_key":["id"],"columns":[
     {"name":"id","type":{"kind":"integer"},"nullable":false},
     {"name":"order_id","type":{"kind":"integer"},"nullable":false},
     {"name":"qty","type":{"kind":"numeric"}},
     {"name":"label","type":{"kind":"text"}},
     {"name":"state","type":{"kind":"text"}}],
   "foreign_keys":[{"name":"items_order","columns":["order_id"],"ref_table":"public.orders","ref_columns":["id"]}]}
]}"#;

/// Order 11 has no customer; order 10 has three items (one NULL qty), order 11 none, order 12 two
/// (one with a qty that is not a number, so it reads as opaque).
const FIXTURE: &str = r#"{"tables":{
  "public.customers":[{"id":1,"name":"Synthetic Ann","tier":"gold"},{"id":2,"name":null,"tier":"basic"}],
  "public.orders":[
    {"id":10,"customer_id":1,"quantity":7,"total":"2.50","status":"new","placed":"2024-05-01","slot":"10:00:00","note":"2024-06-01"},
    {"id":11,"customer_id":null,"quantity":3,"total":null,"status":"paid","placed":null,"slot":null,"note":"not a date"},
    {"id":12,"customer_id":2,"quantity":5,"total":"1.25","status":null,"placed":"2023-01-01","slot":"11:00:00","note":null}],
  "public.items":[
    {"id":100,"order_id":10,"qty":"4","label":"alpha","state":"new"},
    {"id":101,"order_id":10,"qty":"6.5","label":"beta","state":"paid"},
    {"id":102,"order_id":10,"qty":null,"label":"gamma","state":"shipped"},
    {"id":103,"order_id":12,"qty":"oops","label":null,"state":null},
    {"id":104,"order_id":12,"qty":"1","label":"delta","state":"paid"}]
}}"#;

fn schema() -> DatasetSchema {
    serde_json::from_str(SCHEMA).unwrap()
}

fn fixture() -> Fixture {
    serde_json::from_str(FIXTURE).unwrap()
}

fn pred(v: serde_json::Value) -> Predicate {
    serde_json::from_value(v).unwrap()
}

fn scoped(v: serde_json::Value) -> ScopedPredicate {
    serde_json::from_value(v).unwrap()
}

fn col(table: &str, column: &str) -> serde_json::Value {
    json!({"kind":"col","table":format!("public.{table}"),"column":column})
}

fn lit(v: serde_json::Value) -> serde_json::Value {
    json!({"kind":"lit","value":v})
}

fn cmp(left: serde_json::Value, op: &str, right: serde_json::Value) -> serde_json::Value {
    json!({"kind":"cmp","left":left,"op":op,"right":right})
}

fn agg(func: &str, column: Option<&str>) -> serde_json::Value {
    let mut a = json!({"kind":"agg","fn":func,"table":"public.items","via_fk":"items_order"});
    if let Some(c) = column {
        a["column"] = json!(c);
    }
    a
}

/// Truth per row of scope table "public.<table>" (one entry when `table` is None).
fn truths(table: Option<&str>, p: serde_json::Value) -> Vec<Tri> {
    let s = schema();
    let idx = SchemaIndex::new(&s).unwrap();
    let f = fixture();
    let d = Deadline::unlimited();
    let l = load(&idx, &f, &d).unwrap();
    let ctx = EvalCtx::new(&idx, &l.data, &d);
    let scope = table.map(|t| idx.table(&format!("public.{t}")).unwrap());
    let out = ctx.scoped_truths(scope, &pred(p));
    assert_eq!(ctx.take_failure(), Ok(()), "an unlimited deadline never fails");
    out
}

// req: FR-28, T-07
#[test]
fn three_valued_connectives_follow_sql() {
    assert_eq!(U.not(), U);
    assert_eq!(T.not(), F);
    assert_eq!(T.and(U), U);
    assert_eq!(U.and(U), U);
    assert_eq!(T.and(T), T);
    assert_eq!(F.or(F), F);
    assert_eq!(F.or(U), U);
    assert_eq!(U.or(U), U);
    assert_eq!(U.or(T), T);
    assert_eq!(Tri::from_bool(false), F);
}

// req: FR-28, T-07
#[test]
fn comparison_operators_and_null() {
    let one = lit_val(&json!(1));
    let two = lit_val(&json!(2));
    assert_eq!(cmp_tri(CmpOp::Ne, &one, &two), T);
    assert_eq!(cmp_tri(CmpOp::Ne, &two, &two), F);
    assert_eq!(cmp_tri(CmpOp::Lt, &one, &two), T);
    assert_eq!(cmp_tri(CmpOp::Lt, &two, &one), F);
    assert_eq!(cmp_tri(CmpOp::Le, &two, &two), T);
    assert_eq!(cmp_tri(CmpOp::Le, &two, &one), F);
    assert_eq!(cmp_tri(CmpOp::Lt, &one, &lit_val(&json!(null))), U);
    assert_eq!(cmp_tri(CmpOp::Eq, &one, &lit_val(&json!([1]))), U, "JSON arrays are opaque");
}

// req: FR-28, T-07
#[test]
fn issues_map_to_typed_failures_naming_the_predicate() {
    let schema = PredIssue::Schema("unknown table public.nope".into());
    let unsupported = PredIssue::Unsupported("column needs a scope table".into());
    let invalid = PredIssue::Invalid("regex pattern does not compile".into());
    assert_eq!(schema.message(), "unknown table public.nope");
    assert_eq!(unsupported.message(), "column needs a scope table");
    assert_eq!(invalid.message(), "regex pattern does not compile");

    let f = schema.into_failure("p-schema");
    assert_eq!(f.code, EngineErrorCode::SchemaMismatch);
    assert_eq!(f.message, "predicate p-schema: unknown table public.nope");
    assert_eq!(f.details["predicate_id"], "p-schema");
    let f = invalid.into_failure("p-invalid");
    assert_eq!(f.code, EngineErrorCode::InvalidInput);
    assert_eq!(f.details["predicate_id"], "p-invalid");
    let f = unsupported.into_failure("p-unsupported");
    assert_eq!(f.code, EngineErrorCode::UnsupportedConstraint);
}

// req: FR-28, T-07
#[test]
fn regex_compilation_issues() {
    assert!(compile_regex("^ab+$").is_ok());
    assert!(matches!(compile_regex("("), Err(PredIssue::Invalid(_))));
    match compile_regex(r"(\w{100}){100}") {
        Err(PredIssue::Unsupported(m)) => assert_eq!(m, "regex is too complex"),
        other => panic!("expected an unsupported (too complex) regex, got {other:?}"),
    }
}

// req: FR-28, T-07
#[test]
fn foreign_key_paths_go_child_to_parent_over_several_hops() {
    let s = schema();
    let idx = SchemaIndex::new(&s).unwrap();
    let (c, o, i) = (idx.table("public.customers").unwrap(), idx.table("public.orders").unwrap(), idx.table("public.items").unwrap());
    let expected = vec![idx.fk_on(i, "items_order").unwrap(), idx.fk_on(o, "orders_customer").unwrap()];
    assert_eq!(fk_path(&idx, i, c), Some(expected));
    assert_eq!(fk_path(&idx, i, i), Some(vec![]));
    assert_eq!(fk_path(&idx, c, i), None, "parents never reach their children");
}

// req: FR-28, T-07
#[test]
fn scope_is_inferred_from_the_first_table_reference() {
    let s = schema();
    let idx = SchemaIndex::new(&s).unwrap();
    let t = |n: &str| Some(idx.table(&format!("public.{n}")).unwrap());
    let infer = |p: serde_json::Value| scope_of(&idx, &scoped(json!({"id":"s","predicate":p}))).unwrap();

    assert_eq!(infer(cmp(lit(json!(1)), "lt", col("orders", "quantity"))), t("orders"));
    assert_eq!(infer(json!({"kind":"in","expr":{"kind":"len","arg":col("customers","name")},"values":[3]})), t("customers"));
    assert_eq!(
        infer(json!({"kind":"regex","expr":{"kind":"arith","op":"add","left":lit(json!(1)),"right":col("items","qty")},"pattern":"^1"})),
        t("items")
    );
    assert_eq!(infer(json!({"kind":"not_null","expr":agg("count", None)})), t("orders"), "an aggregate anchors at its parent");
    assert_eq!(infer(json!({"kind":"date_range","expr":col("orders","placed"),"min":"2024-01-01"})), t("orders"));
    let unique = json!({"kind":"unique","table":"public.items","columns":["label"]});
    let transition = json!({"kind":"transition","table":"public.items","column":"state","allowed":[["new","paid"]]});
    assert_eq!(infer(json!({"kind":"or","args":[unique.clone(),transition]})), None);
    assert_eq!(infer(json!({"kind":"and","args":[unique, cmp(col("customers","tier"),"eq",lit(json!("gold")))]})), t("customers"));
    assert_eq!(infer(cmp(lit(json!(1)), "eq", lit(json!(1)))), None);

    let explicit = scoped(json!({"id":"s","scope_table":"public.nope","predicate":cmp(lit(json!(1)),"eq",lit(json!(1)))}));
    match scope_of(&idx, &explicit) {
        Err(PredIssue::Schema(m)) => assert!(m.contains("public.nope")),
        other => panic!("expected a schema issue, got {other:?}"),
    }
}

// req: FR-28, T-07
#[test]
fn aggregate_dependence_is_detected_through_every_node() {
    let a = |v: serde_json::Value| has_aggregate(&pred(v));
    assert!(a(cmp(json!({"kind":"arith","op":"add","left":lit(json!(1)),"right":agg("sum",Some("qty"))}), "gt", lit(json!(0)))));
    assert!(!a(cmp(json!({"kind":"len","arg":col("items","label")}), "gt", lit(json!(0)))));
    assert!(a(cmp(lit(json!(0)), "lt", json!({"kind":"len","arg":agg("count",None)}))));
    assert!(a(json!({"kind":"in","expr":agg("count",None),"values":[1]})));
    assert!(!a(json!({"kind":"regex","expr":col("items","label"),"pattern":"a"})));
    assert!(a(json!({"kind":"is_null","expr":agg("max",Some("qty"))})));
    assert!(!a(json!({"kind":"date_range","expr":col("orders","placed"),"max":"2025-01-01"})));
    assert!(a(json!({"kind":"unique","table":"public.items","columns":["label"]})));
    assert!(a(json!({"kind":"transition","table":"public.items","column":"state","allowed":[["new","paid"]]})));
    assert!(a(
        json!({"kind":"and","args":[cmp(lit(json!(1)),"eq",lit(json!(1))),{"kind":"unique","table":"public.items","columns":["id"]}]})
    ));
    assert!(!a(json!({"kind":"or","args":[cmp(lit(json!(1)),"eq",lit(json!(1)))]})));
}

// req: FR-28, T-07
#[test]
fn static_analysis_rejects_malformed_and_unreachable_predicates() {
    let s = schema();
    let idx = SchemaIndex::new(&s).unwrap();
    let analyze = |scope: &str, p: serde_json::Value| analyze_scoped(&idx, &scoped(json!({"id":"a","scope_table":scope,"predicate":p})));

    match analyze("public.orders", cmp(agg("sum", None), "gt", lit(json!(0)))) {
        Err(PredIssue::Invalid(m)) => assert_eq!(m, "aggregate over public.items needs a column"),
        other => panic!("expected invalid, got {other:?}"),
    }
    let orders = idx.table("public.orders");
    assert_eq!(analyze("public.orders", cmp(agg("count", None), "gt", lit(json!(0)))), Ok(orders), "count needs no column");
    match analyze("public.customers", cmp(agg("count", None), "gt", lit(json!(0)))) {
        Err(PredIssue::Unsupported(m)) => {
            assert_eq!(m, "aggregate anchor public.orders is not reachable from scope table public.customers")
        }
        other => panic!("expected unsupported, got {other:?}"),
    }
    match analyze("public.orders", json!({"kind":"date_range","expr":col("orders","placed"),"min":"2024-01-01","max":"someday"})) {
        Err(PredIssue::Invalid(m)) => assert!(m.contains("date_range bound")),
        other => panic!("expected invalid, got {other:?}"),
    }
}

// req: FR-28, T-07
#[test]
fn columns_follow_foreign_keys_and_missing_parents_read_null() {
    // order 11 has no customer: the parent column reads NULL
    assert_eq!(truths(Some("orders"), json!({"kind":"is_null","expr":col("customers","tier")})), vec![F, T, F]);
    // two hops: items -> orders -> customers
    assert_eq!(truths(Some("items"), cmp(col("customers", "tier"), "eq", lit(json!("gold")))), vec![T, T, T, F, F]);
    assert_eq!(truths(Some("customers"), json!({"kind":"not_null","expr":col("customers","name")})), vec![T, F]);
}

// req: FR-28, T-07
#[test]
fn arithmetic_and_length_propagate_null_and_opaque() {
    let arith = |op: &str, l: serde_json::Value, r: serde_json::Value| json!({"kind":"arith","op":op,"left":l,"right":r});
    assert_eq!(truths(Some("orders"), cmp(arith("sub", col("orders", "quantity"), lit(json!(2))), "eq", lit(json!(5)))), vec![T, F, F]);
    // NULL total -> NULL product -> unknown comparison
    assert_eq!(truths(Some("orders"), cmp(arith("mul", col("orders", "total"), lit(json!(2))), "eq", lit(json!(5)))), vec![T, U, F]);
    // non-numeric text yields an opaque (non-null) value; a NULL operand yields NULL
    let text_plus_one = arith("add", col("orders", "status"), lit(json!(1)));
    assert_eq!(truths(Some("orders"), json!({"kind":"is_null","expr":text_plus_one.clone()})), vec![F, F, T]);
    assert_eq!(truths(Some("orders"), cmp(text_plus_one, "eq", lit(json!(1)))), vec![U, U, U]);

    let len = |c: &str| json!({"kind":"len","arg":col("orders",c)});
    assert_eq!(truths(Some("orders"), cmp(len("note"), "eq", lit(json!(10)))), vec![T, T, U]);
    assert_eq!(truths(Some("orders"), json!({"kind":"is_null","expr":len("note")})), vec![F, F, T]);
    // a date has no text view: its length is opaque, not NULL
    assert_eq!(truths(Some("orders"), cmp(len("placed"), "eq", lit(json!(10)))), vec![U, U, U]);
    assert_eq!(truths(Some("orders"), json!({"kind":"is_null","expr":len("placed")})), vec![F, T, F]);
}

// req: FR-28, T-07
#[test]
fn aggregates_count_sum_min_max() {
    let o = Some("orders");
    // count(column) skips NULLs, count(*) counts rows
    assert_eq!(truths(o, cmp(agg("count", Some("qty")), "eq", lit(json!(2)))), vec![T, F, T]);
    assert_eq!(truths(o, cmp(agg("count", None), "eq", lit(json!(3)))), vec![T, F, F]);
    // sum over no rows is 0; an opaque value makes the sum opaque
    assert_eq!(truths(o, cmp(agg("sum", Some("qty")), "eq", lit(json!(10.5)))), vec![T, F, U]);
    assert_eq!(truths(o, cmp(agg("sum", Some("qty")), "eq", lit(json!(0)))), vec![F, T, U]);
    // text values cannot be summed
    assert_eq!(truths(o, cmp(agg("sum", Some("label")), "eq", lit(json!(0)))), vec![U, T, U]);
    // min/max over no rows are NULL; incomparable values make them opaque
    assert_eq!(truths(o, cmp(agg("min", Some("qty")), "eq", lit(json!(4)))), vec![T, U, U]);
    assert_eq!(truths(o, cmp(agg("max", Some("qty")), "eq", lit(json!(6.5)))), vec![T, U, U]);
    assert_eq!(truths(o, cmp(agg("max", Some("qty")), "eq", lit(json!(4)))), vec![F, U, U]);
    assert_eq!(truths(o, json!({"kind":"is_null","expr":agg("min",Some("qty"))})), vec![F, T, F]);
    // text values compare as text
    assert_eq!(truths(o, cmp(agg("min", Some("label")), "eq", lit(json!("alpha")))), vec![T, U, F]);
}

// req: FR-28, T-07
#[test]
fn sum_overflow_is_opaque_not_wrapped() {
    let s = schema();
    let idx = SchemaIndex::new(&s).unwrap();
    let big = "9".repeat(38);
    let f: Fixture = serde_json::from_value(json!({"tables":{
        "public.orders":[{"id":1,"quantity":1}],
        "public.items":[{"id":1,"order_id":1,"qty":big},{"id":2,"order_id":1,"qty":big}]}}))
    .unwrap();
    let d = Deadline::unlimited();
    let l = load(&idx, &f, &d).unwrap();
    let ctx = EvalCtx::new(&idx, &l.data, &d);
    let o = idx.table("public.orders");
    let sum = agg("sum", Some("qty"));
    assert_eq!(ctx.scoped_truths(o, &pred(cmp(sum.clone(), "gt", lit(json!(0))))), vec![U]);
    assert_eq!(ctx.scoped_truths(o, &pred(json!({"kind":"is_null","expr":sum}))), vec![F]);
    assert_eq!(ctx.scoped_truths(o, &pred(cmp(agg("max", Some("qty")), "gt", lit(json!(0))))), vec![T]);
}

// req: FR-28, T-07
#[test]
fn in_lists_follow_sql_null_semantics() {
    let o = Some("orders");
    // a match wins; otherwise an incomparable list entry makes the result unknown
    assert_eq!(truths(o, json!({"kind":"in","expr":col("orders","quantity"),"values":[7,"x"]})), vec![T, U, U]);
    assert_eq!(truths(o, json!({"kind":"in","expr":col("orders","quantity"),"values":[3,5]})), vec![F, T, T]);
    assert_eq!(truths(o, json!({"kind":"in","expr":col("customers","tier"),"values":["gold"]})), vec![T, U, F]);
}

// req: FR-28, T-07
#[test]
fn regex_respects_max_length_and_bad_patterns_are_unknown() {
    let i = Some("items");
    let rx = |max: u32, pattern: &str| json!({"kind":"regex","expr":col("items","label"),"pattern":pattern,"max_length":max});
    assert_eq!(truths(i, rx(10, "^[a-z]+$")), vec![T, T, T, U, T]);
    assert_eq!(truths(i, rx(4, "^[a-z]+$")), vec![U, T, U, U, U], "longer values are unknown");
    assert_eq!(truths(i, rx(10, "(")), vec![U, U, U, U, U], "a pattern that does not compile never decides");
}

// req: FR-28, T-07
#[test]
fn unique_scoped_unscoped_and_nulls() {
    let state = json!({"kind":"unique","table":"public.items","columns":["state"]});
    // NULL states are distinct; "paid" occurs twice
    assert_eq!(truths(Some("items"), state.clone()), vec![T, F, T, T, F]);
    // a scope row of another table tests the whole table
    assert_eq!(truths(Some("orders"), state), vec![F, F, F]);
    assert_eq!(truths(None, json!({"kind":"unique","table":"public.items","columns":["label"]})), vec![T]);
    assert_eq!(truths(None, json!({"kind":"unique","table":"public.items","columns":["nope"]})), vec![U]);
}

// req: FR-28, T-07
#[test]
fn date_ranges_over_text_numbers_and_times() {
    let o = Some("orders");
    let dr = |c: &str, min: Option<&str>, max: Option<&str>| {
        let mut v = json!({"kind":"date_range","expr":col("orders",c)});
        if let Some(m) = min {
            v["min"] = json!(m);
        }
        if let Some(m) = max {
            v["max"] = json!(m);
        }
        v
    };
    // ISO text is parsed; other text and NULL are unknown
    assert_eq!(truths(o, dr("note", Some("2024-01-01"), None)), vec![T, U, U]);
    assert_eq!(truths(o, dr("note", Some("2024-07-01"), None)), vec![F, U, U]);
    // numbers are not dates
    assert_eq!(truths(o, dr("quantity", Some("2024-01-01"), None)), vec![U, U, U]);
    // a time of day is not comparable with a date bound
    assert_eq!(truths(o, dr("slot", Some("2024-01-01"), Some("2025-01-01"))), vec![U, U, U]);
    assert_eq!(truths(o, dr("placed", None, Some("2023-12-31"))), vec![F, U, T]);
    assert_eq!(truths(o, dr("placed", Some("2024-01-01"), Some("2024-12-31"))), vec![T, U, F]);
}

// req: FR-28, T-07
#[test]
fn transitions_scoped_and_whole_table() {
    let tr = |allowed: serde_json::Value| json!({"kind":"transition","table":"public.items","column":"state","allowed":allowed});
    let ok = tr(json!([["new", "paid"], ["paid", "shipped"]]));
    // item 103 has a NULL state, so item 104 has an unknown predecessor
    assert_eq!(truths(Some("items"), ok.clone()), vec![T, T, T, U, U]);
    assert_eq!(truths(None, ok), vec![U]);
    let strict = tr(json!([["paid", "shipped"]]));
    assert_eq!(truths(Some("items"), strict.clone()), vec![F, F, T, U, U]);
    assert_eq!(truths(None, strict.clone()), vec![F]);
    assert_eq!(truths(Some("customers"), strict), vec![F, F]);
    assert_eq!(truths(None, json!({"kind":"transition","table":"public.items","column":"nope","allowed":[]})), vec![U]);
}

// req: FR-28, T-07
#[test]
fn or_short_circuits_and_keeps_unknown() {
    let o = Some("orders");
    let p = json!({"kind":"or","args":[cmp(col("orders","quantity"),"eq",lit(json!(3))),{"kind":"is_null","expr":col("orders","status")}]});
    assert_eq!(truths(o, p), vec![F, T, T]);
    let p = json!({"kind":"or","args":[cmp(col("orders","total"),"gt",lit(json!(2))),cmp(col("orders","quantity"),"eq",lit(json!(100)))]});
    assert_eq!(truths(o, p), vec![T, U, F]);
}

fn many_orders(n: usize) -> Fixture {
    let orders: Vec<serde_json::Value> = (0..n).map(|i| json!({"id":i,"customer_id":1,"quantity":i % 7})).collect();
    serde_json::from_value(json!({"tables":{"public.customers":[{"id":1,"tier":"gold"}],"public.orders":orders}})).unwrap()
}

fn expired() -> Deadline {
    let d = Deadline::from_millis(1);
    std::thread::sleep(std::time::Duration::from_millis(5));
    d
}

// req: FR-28, T-07
#[test]
fn expired_deadline_is_reported_once_and_never_decides_true() {
    let s = schema();
    let idx = SchemaIndex::new(&s).unwrap();
    let f = many_orders(1500);
    let l = load(&idx, &f, &Deadline::unlimited()).unwrap();
    let d = expired();
    let ctx = EvalCtx::new(&idx, &l.data, &d);
    let o = idx.table("public.orders");
    let out = ctx.scoped_truths(o, &pred(cmp(col("customers", "tier"), "eq", lit(json!("gold")))));
    assert_eq!(out.len(), 1500);
    assert!(out.iter().all(|t| *t == U), "links could not be built in time: nothing is decided");
    let err = ctx.take_failure().unwrap_err();
    assert_eq!(err.code, EngineErrorCode::Budget);
    assert_eq!(err.details["time_budget_ms"], 1);
    assert_eq!(ctx.take_failure(), Ok(()), "the failure is taken once");
}

// req: FR-28, T-07
#[test]
fn expired_deadline_stops_unique_counting() {
    let s = schema();
    let idx = SchemaIndex::new(&s).unwrap();
    let f = many_orders(1500);
    let l = load(&idx, &f, &Deadline::unlimited()).unwrap();
    let d = expired();
    let ctx = EvalCtx::new(&idx, &l.data, &d);
    ctx.scoped_truths(None, &pred(json!({"kind":"unique","table":"public.orders","columns":["quantity"]})));
    assert_eq!(ctx.take_failure().unwrap_err().code, EngineErrorCode::Budget);
}
