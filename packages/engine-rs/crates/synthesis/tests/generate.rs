// SPDX-License-Identifier: Apache-2.0
//! Behaviour of `candidate.generate` (FR-30..32, T-09): targeted solving, negative controls,
//! mutation space, privacy pass, determinism and budgets.

use std::collections::BTreeSet;

use constraints::testkit::{random_schema, SchemaSpec};
use proptest::prelude::*;
use protocol::{CandidateGenerateInput, Deadline, EngineErrorCode, Fixture, FixtureValue, JsonInt, TableTarget};
use synthesis::generate;

const SHOP: &str = r#"{"tables":[
  {"name":"public.customers","primary_key":["id"],"uniques":[{"name":"customers_email_key","columns":["email"]}],"columns":[
     {"name":"id","type":{"kind":"integer"},"nullable":false},
     {"name":"email","type":{"kind":"varchar","length":64},"nullable":false,"sensitive":true},
     {"name":"name","type":{"kind":"text"}},
     {"name":"tier","type":{"kind":"enum","enum_values":["basic","gold","platinum"]}}]},
  {"name":"public.orders","primary_key":["id"],"columns":[
     {"name":"id","type":{"kind":"integer"},"nullable":false},
     {"name":"customer_id","type":{"kind":"integer"},"nullable":false},
     {"name":"quantity","type":{"kind":"integer"},"nullable":false},
     {"name":"status","type":{"kind":"enum","enum_values":["new","paid","shipped","cancelled"]}},
     {"name":"placed","type":{"kind":"date"}},
     {"name":"total","type":{"kind":"numeric","precision":10,"scale":2}}],
   "foreign_keys":[{"name":"orders_customer_fk","columns":["customer_id"],"ref_table":"public.customers","ref_columns":["id"]}],
   "checks":[{"name":"orders_quantity_positive","expression":"quantity > 0","supported":true,
     "predicate":{"kind":"cmp","left":{"kind":"col","table":"public.orders","column":"quantity"},"op":"gt","right":{"kind":"lit","value":0}}}]},
  {"name":"public.shipments","primary_key":["id"],"columns":[
     {"name":"id","type":{"kind":"integer"},"nullable":false},
     {"name":"order_id","type":{"kind":"integer"},"nullable":false},
     {"name":"qty","type":{"kind":"integer"},"nullable":false},
     {"name":"state","type":{"kind":"text"}}],
   "foreign_keys":[{"name":"shipments_order_fk","columns":["order_id"],"ref_table":"public.orders","ref_columns":["id"]}],
   "checks":[{"name":"shipments_qty_positive","expression":"qty > 0","supported":true,
     "predicate":{"kind":"cmp","left":{"kind":"col","table":"public.shipments","column":"qty"},"op":"gt","right":{"kind":"lit","value":0}}}]}
]}"#;

/// The bug: some order has shipped more than it ordered. Rule: every order has a placed date in 2024.
const PREDICATES: &str = r#"[
  {"id":"overship","scope_table":"public.orders","quantifier":"exists",
   "predicate":{"kind":"cmp","left":{"kind":"agg","fn":"sum","table":"public.shipments","column":"qty","via_fk":"shipments_order_fk"},
                "op":"gt","right":{"kind":"col","table":"public.orders","column":"quantity"}}},
  {"id":"placed_2024","scope_table":"public.orders","quantifier":"forall",
   "predicate":{"kind":"date_range","expr":{"kind":"col","table":"public.orders","column":"placed"},"min":"2024-01-01","max":"2024-12-31"}}
]"#;

fn input(strategy: &str, seed: i128, base: Option<&Fixture>) -> CandidateGenerateInput {
    let mut v = serde_json::json!({
        "schema": serde_json::from_str::<serde_json::Value>(SHOP).unwrap(),
        "predicates": serde_json::from_str::<serde_json::Value>(PREDICATES).unwrap(),
        "targets": [{"table":"public.orders","min_rows":3}],
        "seed": 0,
        "strategy": strategy,
    });
    if let Some(b) = base {
        v["base_fixture"] = serde_json::to_value(b).unwrap();
    }
    let mut inp: CandidateGenerateInput = serde_json::from_value(v).unwrap();
    inp.seed = JsonInt(seed);
    inp
}

fn run(inp: &CandidateGenerateInput) -> protocol::CandidateGenerateResult {
    generate(inp, &Deadline::unlimited()).unwrap()
}

// req: FR-30, G-04, T-09
#[test]
fn targeted_satisfies_predicates_and_constraints() {
    let r = run(&input("targeted", 42, None));
    assert_eq!(r.violations, vec![], "constraints must pass (T-09)");
    assert_eq!(r.satisfied, vec!["overship", "placed_2024"]);
    assert!(r.unsatisfied.is_empty());
    assert!(r.fixture.tables["public.orders"].len() >= 3);
    assert_eq!(r.provenance.generator_version, protocol::GENERATOR_VERSION);
    assert_eq!(r.provenance.strategy, "targeted");
    assert_eq!(r.row_count as usize, r.fixture.row_count());
    assert_eq!(protocol::fixture_hash(&r.fixture), (r.candidate_hash.clone(), r.bytes));
}

// req: FR-32, T-09
#[test]
fn same_seed_same_digest_different_seed_differs() {
    let a = run(&input("targeted", 7, None));
    let b = run(&input("targeted", 7, None));
    let c = run(&input("targeted", 8, None));
    assert_eq!(a, b);
    assert_ne!(a.candidate_hash, c.candidate_hash);
}

// req: G-04
#[test]
fn negative_control_keeps_rules_and_drops_trigger() {
    let r = run(&input("negative_control", 42, None));
    assert_eq!(r.violations, vec![]);
    assert_eq!(r.satisfied, vec!["placed_2024"]);
    assert_eq!(r.unsatisfied, vec!["overship"]);
}

#[test]
fn negative_control_from_failing_base_changes_little() {
    let positive = run(&input("targeted", 5, None));
    let r = run(&input("negative_control", 5, Some(&positive.fixture)));
    assert_eq!(r.violations, vec![]);
    assert_eq!(r.unsatisfied, vec!["overship"]);
    assert_eq!(r.satisfied, vec!["placed_2024"]);
    // the order rows keep their keys: the control is a near copy of the failing data
    let keys = |f: &Fixture| -> BTreeSet<FixtureValue> { f.tables["public.orders"].iter().map(|r| r["id"].clone()).collect() };
    assert_eq!(keys(&positive.fixture), keys(&r.fixture));
}

#[test]
fn negative_control_needs_a_witness_predicate() {
    let mut inp = input("negative_control", 1, None);
    inp.predicates.retain(|p| p.id == "placed_2024");
    let err = generate(&inp, &Deadline::unlimited()).unwrap_err();
    assert_eq!(err.code, EngineErrorCode::InvalidInput);
}

// req: FR-30
#[test]
fn sensitive_and_forbidden_values_never_copied() {
    let base: Fixture = serde_json::from_str(
        r#"{"tables":{
          "public.customers":[{"id":1,"email":"alice@corp.example","name":"Alice Real","tier":"gold"},
                              {"id":2,"email":"bob@corp.example","name":"Bob Real","tier":"basic"}],
          "public.orders":[{"id":10,"customer_id":1,"quantity":2,"status":"paid","placed":"2024-03-01","total":"10.50"},
                           {"id":11,"customer_id":2,"quantity":1,"status":"new","placed":"2024-04-01","total":"3.00"}],
          "public.shipments":[{"id":100,"order_id":10,"qty":3,"state":"Alice Real"}]}}"#,
    )
    .unwrap();
    let mut inp = input("targeted", 3, Some(&base));
    inp.sensitive_columns = vec!["public.customers.name".into(), "public.customers.id".into()];
    inp.forbidden_values = vec!["Alice Real".into(), "10.50".into()];
    let r = run(&inp);
    assert_eq!(r.violations, vec![]);
    let text = serde_json::to_string(&r.fixture).unwrap();
    for secret in ["alice@corp.example", "bob@corp.example", "Alice Real", "Bob Real", "10.50"] {
        assert!(!text.contains(secret), "{secret} leaked");
    }
    // customer keys were remapped consistently: every order still references a customer
    let ids: BTreeSet<FixtureValue> = r.fixture.tables["public.customers"].iter().map(|c| c["id"].clone()).collect();
    assert!(!ids.contains(&FixtureValue::Int(1)) && !ids.contains(&FixtureValue::Int(2)));
    for o in &r.fixture.tables["public.orders"] {
        assert!(ids.contains(&o["customer_id"]));
    }
}

#[test]
fn mutation_space_is_deterministic_and_bounded() {
    let base = run(&input("targeted", 11, None)).fixture;
    let mut seen = BTreeSet::new();
    for i in 0..40u64 {
        let mut inp = input("mutation", 11, Some(&base));
        inp.mutation_index = i;
        let a = run(&inp);
        let b = run(&inp);
        assert_eq!(a.candidate_hash, b.candidate_hash);
        assert_eq!(a.provenance.mutation_index, i);
        assert!(a.violations.iter().all(|v| v.kind != protocol::ViolationKind::FkOrphan));
        seen.insert(a.candidate_hash);
    }
    assert!(seen.len() > 30, "mutations should mostly differ: {}", seen.len());
    let mut inp = input("mutation", 11, Some(&base));
    inp.mutation_index = u64::MAX;
    assert_eq!(generate(&inp, &Deadline::unlimited()).unwrap_err().code, EngineErrorCode::Budget);
    let mut no_base = input("mutation", 11, None);
    no_base.base_fixture = None;
    assert_eq!(generate(&no_base, &Deadline::unlimited()).unwrap_err().code, EngineErrorCode::InvalidInput);
}

#[test]
fn max_rows_is_a_budget() {
    let mut inp = input("targeted", 1, None);
    inp.targets = vec![TableTarget { table: "public.shipments".into(), min_rows: 50 }];
    inp.max_rows = 20;
    assert_eq!(generate(&inp, &Deadline::unlimited()).unwrap_err().code, EngineErrorCode::Budget);
}

#[test]
fn unsupported_predicate_is_a_typed_error() {
    let mut inp = input("targeted", 1, None);
    inp.predicates[0].scope_table = Some("public.customers".into());
    inp.predicates[0].predicate = serde_json::from_str(
        r#"{"kind":"cmp","left":{"kind":"col","table":"public.shipments","column":"qty"},"op":"gt","right":{"kind":"lit","value":1}}"#,
    )
    .unwrap();
    let err = generate(&inp, &Deadline::unlimited()).unwrap_err();
    assert_eq!(err.code, EngineErrorCode::UnsupportedConstraint);
    assert_eq!(err.details["predicate_id"], "overship");
}

// req: FR-30
#[test]
fn predicate_kinds_are_solved() {
    let preds = r#"[
      {"id":"email_shape","scope_table":"public.customers","predicate":{"kind":"regex","expr":{"kind":"col","table":"public.customers","column":"email"},"pattern":"^vip[0-9]{2}@shop\\.test$"}},
      {"id":"tier_in","scope_table":"public.customers","predicate":{"kind":"in","expr":{"kind":"col","table":"public.customers","column":"tier"},"values":["platinum"]}},
      {"id":"null_name","scope_table":"public.customers","predicate":{"kind":"is_null","expr":{"kind":"col","table":"public.customers","column":"name"}}},
      {"id":"dup_state","scope_table":"public.shipments","predicate":{"kind":"not","args":[{"kind":"unique","table":"public.shipments","columns":["state"]}]}},
      {"id":"bad_transition","scope_table":"public.orders","predicate":{"kind":"not","args":[{"kind":"transition","table":"public.orders","column":"status","allowed":[["new","paid"],["paid","shipped"]]}]}},
      {"id":"many_shipments","scope_table":"public.orders","predicate":{"kind":"cmp","left":{"kind":"agg","fn":"count","table":"public.shipments","via_fk":"shipments_order_fk"},"op":"ge","right":{"kind":"lit","value":3}}},
      {"id":"long_state","scope_table":"public.shipments","predicate":{"kind":"cmp","left":{"kind":"len","arg":{"kind":"col","table":"public.shipments","column":"state"}},"op":"eq","right":{"kind":"lit","value":12}}},
      {"id":"total_math","scope_table":"public.orders","predicate":{"kind":"cmp","left":{"kind":"arith","op":"add","left":{"kind":"col","table":"public.orders","column":"total"},"right":{"kind":"lit","value":"0.25"}},"op":"eq","right":{"kind":"lit","value":"100.00"}}},
      {"id":"via_parent","scope_table":"public.orders","predicate":{"kind":"and","args":[
          {"kind":"cmp","left":{"kind":"col","table":"public.customers","column":"tier"},"op":"eq","right":{"kind":"lit","value":"gold"}},
          {"kind":"cmp","left":{"kind":"col","table":"public.orders","column":"quantity"},"op":"ge","right":{"kind":"lit","value":500}}]}}
    ]"#;
    let mut inp = input("targeted", 99, None);
    inp.predicates = serde_json::from_str(preds).unwrap();
    let r = run(&inp);
    assert_eq!(r.violations, vec![]);
    assert!(r.unsatisfied.is_empty(), "unsatisfied: {:?}", r.unsatisfied);
    assert_eq!(r.satisfied.len(), 9);
}

#[test]
fn deadline_is_enforced() {
    let mut inp = input("targeted", 1, None);
    inp.targets = vec![TableTarget { table: "public.shipments".into(), min_rows: 50_000 }];
    inp.max_rows = 200_000;
    let d = Deadline::from_millis(1);
    std::thread::sleep(std::time::Duration::from_millis(5));
    assert_eq!(generate(&inp, &d).unwrap_err().code, EngineErrorCode::Budget);
}

proptest! {
    #![proptest_config(ProptestConfig::with_cases(48))]

    /// T-09: on generated schemas (composite keys, self references, deferrable cycles) the
    /// targeted output satisfies every schema constraint and is reproducible.
    // req: T-07, T-09
    #[test]
    fn random_schemas_generate_valid_reproducible_fixtures(seed in any::<u64>(), tables in 1usize..6, rows in 1u32..8) {
        let schema = random_schema(seed, SchemaSpec { tables, ..SchemaSpec::default() });
        let targets: Vec<TableTarget> = schema.tables.iter().map(|t| TableTarget { table: t.name.clone(), min_rows: rows }).collect();
        let inp = CandidateGenerateInput {
            schema,
            predicates: vec![],
            targets,
            seed: JsonInt(i128::from(seed % 1000)),
            strategy: protocol::GenerateStrategy::Targeted,
            base_fixture: None,
            mutation_index: 0,
            sensitive_columns: vec![],
            forbidden_values: vec![],
            max_rows: 10_000,
        };
        let a = generate(&inp, &Deadline::unlimited()).unwrap();
        prop_assert!(a.violations.is_empty(), "{:?}", a.violations);
        let b = generate(&inp, &Deadline::unlimited()).unwrap();
        prop_assert_eq!(a.candidate_hash, b.candidate_hash);
    }
}
