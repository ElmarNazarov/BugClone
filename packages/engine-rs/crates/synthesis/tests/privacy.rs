// SPDX-License-Identifier: Apache-2.0
//! Privacy pass of base-derived candidates (FR-30): sensitive columns never keep copied values,
//! forbidden exact values never appear in the output, references stay intact after key
//! replacement, and failures name columns only, never values. Synthetic data only.

use std::collections::{BTreeMap, BTreeSet};

use protocol::{CandidateGenerateInput, CandidateGenerateResult, Deadline, EngineErrorCode, EngineFailure, Fixture, FixtureValue};
use serde_json::json;
use synthesis::generate;

/// customers <- orders, plus an empty table.
const CHAIN: &str = r#"{"tables":[
  {"name":"public.customers","primary_key":["id"],"columns":[
     {"name":"id","type":{"kind":"integer"},"nullable":false},
     {"name":"name","type":{"kind":"text"}}]},
  {"name":"public.orders","primary_key":["id"],"columns":[
     {"name":"id","type":{"kind":"integer"},"nullable":false},
     {"name":"customer_id","type":{"kind":"integer"},"nullable":false}],
   "foreign_keys":[{"name":"orders_customer","columns":["customer_id"],"ref_table":"public.customers","ref_columns":["id"]}]},
  {"name":"public.notes","primary_key":["id"],"columns":[
     {"name":"id","type":{"kind":"integer"},"nullable":false},
     {"name":"body","type":{"kind":"text"}}]}
]}"#;

/// Enum columns whose generators can only produce the given labels.
const MOODS: &str = r#"{"tables":[
  {"name":"public.flags","primary_key":["id"],"columns":[
     {"name":"id","type":{"kind":"integer"},"nullable":false},
     {"name":"mood","type":{"kind":"enum","enum_values":["calm","angry"]},"nullable":false},
     {"name":"tag","type":{"kind":"enum","enum_values":["only"]}}]},
  {"name":"public.locks","primary_key":["id"],"columns":[
     {"name":"id","type":{"kind":"integer"},"nullable":false},
     {"name":"lock","type":{"kind":"enum","enum_values":["only"]},"nullable":false}]}
]}"#;

fn run(schema: &str, base: serde_json::Value, sensitive: &[&str], forbidden: &[&str]) -> Result<CandidateGenerateResult, EngineFailure> {
    let inp: CandidateGenerateInput = serde_json::from_value(json!({
        "schema": serde_json::from_str::<serde_json::Value>(schema).unwrap(),
        "base_fixture": base,
        "strategy": "targeted",
        "seed": 1,
        "sensitive_columns": sensitive,
        "forbidden_values": forbidden,
    }))
    .unwrap();
    generate(&inp, &Deadline::unlimited())
}

fn rows<'f>(f: &'f Fixture, table: &str) -> &'f [BTreeMap<String, FixtureValue>] {
    f.tables.get(table).map(|r| r.as_slice()).unwrap_or(&[])
}

fn texts(f: &Fixture) -> Vec<String> {
    f.tables.values().flatten().flat_map(|r| r.values()).filter_map(FixtureValue::text).collect()
}

fn column(f: &Fixture, table: &str, col: &str) -> Vec<FixtureValue> {
    rows(f, table).iter().map(|r| r.get(col).cloned().unwrap_or(FixtureValue::Null)).collect()
}

fn assert_names_column_not_values(err: &EngineFailure, code: EngineErrorCode, column: &str, what: &str, values: &[&str]) {
    assert_eq!(err.code, code);
    assert_eq!(err.details["column"], column);
    assert!(err.message.contains(what), "message: {}", err.message);
    let rendered = format!("{} {}", err.message, serde_json::Value::Object(err.details.clone()));
    for v in values {
        assert!(!rendered.contains(v), "{v} leaked into the failure");
    }
}

// req: FR-30
#[test]
fn unknown_sensitive_column_is_a_schema_error_naming_it() {
    let base = json!({"tables":{"public.customers":[{"id":1}]}});
    for name in ["public.customers.nope", "public.ghosts.id", "nodot"] {
        let err = run(CHAIN, base.clone(), &[name], &[]).unwrap_err();
        assert_eq!(err.code, EngineErrorCode::SchemaMismatch);
        assert_eq!(err.details["column"], name);
        assert!(err.message.contains(name));
    }
}

// req: FR-30
#[test]
fn sensitive_keys_are_remapped_consistently_skipping_forbidden_candidates() {
    let base = json!({"tables":{
        "public.customers":[{"id":1,"name":"Synthetic Real Name"},{"id":2,"name":null}],
        "public.orders":[{"id":10,"customer_id":1},{"id":11,"customer_id":2},{"id":12,"customer_id":1}],
        "public.notes":[]}});
    // the next generated customer key would be 3: it is forbidden, so it is skipped
    let sensitive = ["public.customers.id", "public.customers.name", "public.orders.customer_id", "public.notes.body"];
    let r = run(CHAIN, base, &sensitive, &["3"]).unwrap();
    assert_eq!(r.violations, vec![]);
    let f = &r.fixture;
    assert!(!texts(f).iter().any(|t| t == "3" || t == "Synthetic Real Name"));

    let ids: BTreeSet<FixtureValue> = column(f, "public.customers", "id").into_iter().collect();
    assert_eq!(ids.len(), 2);
    for old in [1, 2, 3] {
        assert!(!ids.contains(&FixtureValue::Int(old)), "customer key {old} kept or forbidden");
    }
    // references follow their parents: orders 10 and 12 still share a customer, 11 has the other one
    let by_order: BTreeMap<FixtureValue, FixtureValue> =
        rows(f, "public.orders").iter().map(|o| (o["id"].clone(), o["customer_id"].clone())).collect();
    assert_eq!(by_order[&FixtureValue::Int(10)], by_order[&FixtureValue::Int(12)]);
    assert_ne!(by_order[&FixtureValue::Int(10)], by_order[&FixtureValue::Int(11)]);
    // the customer whose name was NULL keeps a NULL name; the other name is replaced
    let customers = rows(f, "public.customers");
    let nameless: Vec<&FixtureValue> =
        customers.iter().filter(|c| c.get("name").cloned().unwrap_or(FixtureValue::Null).is_null()).map(|c| &c["id"]).collect();
    assert_eq!(nameless, vec![&by_order[&FixtureValue::Int(11)]]);
    assert!(rows(f, "public.notes").is_empty());
}

// req: FR-30
#[test]
fn sensitive_unique_keys_keep_nulls() {
    let schema = r#"{"tables":[{"name":"public.accounts","primary_key":["id"],
      "uniques":[{"name":"accounts_handle_key","columns":["handle"]}],
      "columns":[{"name":"id","type":{"kind":"integer"},"nullable":false},
                 {"name":"handle","type":{"kind":"varchar","length":32}}]}]}"#;
    let base = json!({"tables":{"public.accounts":[{"id":1,"handle":"handle-real"},{"id":2,"handle":null}]}});
    let r = run(schema, base, &["public.accounts.handle"], &[]).unwrap();
    assert_eq!(r.violations, vec![]);
    let handles = column(&r.fixture, "public.accounts", "handle");
    let by_id: BTreeMap<FixtureValue, FixtureValue> = rows(&r.fixture, "public.accounts")
        .iter()
        .map(|a| (a["id"].clone(), a.get("handle").cloned().unwrap_or(FixtureValue::Null)))
        .collect();
    assert_eq!(handles.len(), 2);
    assert!(!by_id[&FixtureValue::Int(1)].is_null());
    assert_ne!(by_id[&FixtureValue::Int(1)], FixtureValue::Str("handle-real".into()));
    assert!(by_id[&FixtureValue::Int(2)].is_null());
}

// req: FR-30
#[test]
fn sensitive_parent_keys_cascade_through_composite_child_keys() {
    let schema = r#"{"tables":[
      {"name":"public.customers","primary_key":["id"],"columns":[{"name":"id","type":{"kind":"integer"},"nullable":false}]},
      {"name":"public.orders","primary_key":["customer_id","line"],"columns":[
         {"name":"customer_id","type":{"kind":"integer"},"nullable":false},
         {"name":"line","type":{"kind":"integer"},"nullable":false}],
       "foreign_keys":[{"name":"orders_customer","columns":["customer_id"],"ref_table":"public.customers","ref_columns":["id"]}]},
      {"name":"public.items","primary_key":["id"],"columns":[
         {"name":"id","type":{"kind":"integer"},"nullable":false},
         {"name":"cust","type":{"kind":"integer"},"nullable":false},
         {"name":"line","type":{"kind":"integer"},"nullable":false}],
       "foreign_keys":[{"name":"items_order","columns":["cust","line"],"ref_table":"public.orders","ref_columns":["customer_id","line"]}]}
    ]}"#;
    let base = json!({"tables":{
        "public.customers":[{"id":1},{"id":2}],
        "public.orders":[{"customer_id":1,"line":1},{"customer_id":1,"line":2},{"customer_id":2,"line":1}],
        "public.items":[{"id":100,"cust":1,"line":2},{"id":101,"cust":2,"line":1}]}});
    let r = run(schema, base, &["public.customers.id"], &[]).unwrap();
    assert_eq!(r.violations, vec![], "no orphan after the cascade");
    let f = &r.fixture;
    let ids: BTreeSet<FixtureValue> = column(f, "public.customers", "id").into_iter().collect();
    assert_eq!(ids.len(), 2);
    assert!(!ids.contains(&FixtureValue::Int(1)) && !ids.contains(&FixtureValue::Int(2)));
    let orders: BTreeSet<(FixtureValue, FixtureValue)> =
        rows(f, "public.orders").iter().map(|o| (o["customer_id"].clone(), o["line"].clone())).collect();
    assert_eq!(orders.len(), 3);
    assert!(orders.iter().all(|(c, _)| ids.contains(c)));
    let items: BTreeMap<FixtureValue, (FixtureValue, FixtureValue)> =
        rows(f, "public.items").iter().map(|i| (i["id"].clone(), (i["cust"].clone(), i["line"].clone()))).collect();
    for key in items.values() {
        assert!(orders.contains(key), "item references a missing order");
    }
    // the two items pointed at different customers before; they still do
    assert_ne!(items[&FixtureValue::Int(100)].0, items[&FixtureValue::Int(101)].0);
}

// req: FR-30
#[test]
fn exhausted_key_space_fails_naming_the_column_only() {
    // varchar(1) keys: every generated key truncates to the same character
    let schema = r#"{"tables":[{"name":"public.codes","primary_key":["code"],
      "columns":[{"name":"code","type":{"kind":"varchar","length":1},"nullable":false}]}]}"#;
    let base = json!({"tables":{"public.codes":[{"code":"q"},{"code":"z"}]}});
    let err = run(schema, base, &["public.codes.code"], &[]).unwrap_err();
    assert_names_column_not_values(&err, EngineErrorCode::InvalidInput, "public.codes.code", "a sensitive key", &["\"q\"", "\"z\""]);
}

// req: FR-30
#[test]
fn sensitive_values_avoid_forbidden_labels() {
    let flags: Vec<serde_json::Value> = (1..=16).map(|i| json!({"id":i,"mood":"angry","tag":"only"})).collect();
    let r = run(MOODS, json!({"tables":{"public.flags":flags}}), &["public.flags.mood", "public.flags.tag"], &["angry", "only"]).unwrap();
    assert_eq!(r.violations, vec![]);
    let moods = column(&r.fixture, "public.flags", "mood");
    assert_eq!(moods.len(), 16);
    assert!(moods.iter().all(|m| *m == FixtureValue::Str("calm".into())), "the only allowed label is used");
    // a nullable column without any allowed value becomes NULL
    assert!(column(&r.fixture, "public.flags", "tag").iter().all(FixtureValue::is_null));
    assert!(!texts(&r.fixture).iter().any(|t| t == "angry" || t == "only"));
}

// req: FR-30
#[test]
fn sensitive_not_null_value_without_allowed_replacement_fails() {
    let base = json!({"tables":{"public.locks":[{"id":1,"lock":"only"}]}});
    let err = run(MOODS, base, &["public.locks.lock"], &["only"]).unwrap_err();
    assert_names_column_not_values(&err, EngineErrorCode::InvalidInput, "public.locks.lock", "a sensitive value", &["\"only\""]);
}

// req: FR-30
#[test]
fn forbidden_values_are_replaced_or_nulled() {
    let flags: Vec<serde_json::Value> =
        (1..=16).map(|i| json!({"id":i,"mood":if i % 2 == 0 { "angry" } else { "calm" },"tag":"only"})).collect();
    let r = run(MOODS, json!({"tables":{"public.flags":flags}}), &[], &["angry", "only"]).unwrap();
    assert_eq!(r.violations, vec![]);
    assert!(column(&r.fixture, "public.flags", "mood").iter().all(|m| *m == FixtureValue::Str("calm".into())));
    assert!(column(&r.fixture, "public.flags", "tag").iter().all(FixtureValue::is_null));
}

// req: FR-30
#[test]
fn forbidden_not_null_value_without_allowed_replacement_fails() {
    let base = json!({"tables":{"public.locks":[{"id":1,"lock":"only"}]}});
    let err = run(MOODS, base, &[], &["only"]).unwrap_err();
    assert_names_column_not_values(&err, EngineErrorCode::InvalidInput, "public.locks.lock", "a forbidden value", &["\"only\""]);
}

// req: FR-30
#[test]
fn several_forbidden_keys_in_one_column_are_remapped_with_their_references() {
    let base = json!({"tables":{
        "public.customers":[{"id":1},{"id":2},{"id":5}],
        "public.orders":[{"id":10,"customer_id":1},{"id":11,"customer_id":2},{"id":12,"customer_id":5}]}});
    let r = run(CHAIN, base, &[], &["1", "2"]).unwrap();
    assert_eq!(r.violations, vec![]);
    let f = &r.fixture;
    assert!(!texts(f).iter().any(|t| t == "1" || t == "2"));
    let ids: BTreeSet<FixtureValue> = column(f, "public.customers", "id").into_iter().collect();
    assert_eq!(ids.len(), 3);
    assert!(ids.contains(&FixtureValue::Int(5)), "allowed keys are kept");
    let refs: BTreeSet<FixtureValue> = column(f, "public.orders", "customer_id").into_iter().collect();
    assert_eq!(refs, ids, "every customer is still referenced by its order");
}

// req: FR-30
#[test]
fn forbidden_value_left_in_an_orphan_reference_fails() {
    // the reference has no parent row whose key could be replaced
    let base = json!({"tables":{"public.customers":[{"id":1}],"public.orders":[{"id":10,"customer_id":99}]}});
    let err = run(CHAIN, base, &[], &["99"]).unwrap_err();
    assert_names_column_not_values(&err, EngineErrorCode::InvalidInput, "public.orders.customer_id", "a forbidden value", &["99"]);
}
