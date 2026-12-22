// SPDX-License-Identifier: Apache-2.0
//! Property tests for dependency-aware ddmin: the failure is kept, every candidate is closed
//! under foreign keys, the result is 1-minimal on synthetic oracles, runs are deterministic and
//! budgets are honoured (FR-29, T-08).

use std::collections::BTreeSet;

use constraints::data::{load, row_key, RowGraph};
use constraints::testkit::{random_fixture, random_schema, SchemaSpec, SplitMix};
use constraints::{validate_fixture, SchemaIndex};
use proptest::prelude::*;
use protocol::{
    Deadline, Fixture, FixtureValue, JsonInt, ReduceLastResult, ReduceNextInput, ReduceOutcome, ReduceStatus, RowRef, ViolationKind,
};
use reducer::{reduce_next, run_to_completion};

type Key = (String, Vec<FixtureValue>);

fn keys_of(idx: &SchemaIndex, f: &Fixture) -> BTreeSet<Key> {
    let d = Deadline::unlimited();
    let l = load(idx, f, &d).unwrap();
    let mut out = BTreeSet::new();
    for t in 0..idx.tables.len() {
        for r in 0..l.data.rows(t) {
            out.insert((idx.tables[t].name.clone(), row_key(idx, &l.data, t, r)));
        }
    }
    out
}

struct Case {
    input: ReduceNextInput,
    triggers: BTreeSet<Key>,
    expected_min: BTreeSet<Key>,
}

fn case(seed: u64, tables: usize, rows: usize, ntrig: usize, nroots: usize) -> Option<Case> {
    let schema = random_schema(seed, SchemaSpec { tables, ..SchemaSpec::default() });
    let fixture = random_fixture(&schema, seed ^ 0xabc, rows, None, 0);
    let idx = SchemaIndex::new(&schema).unwrap();
    let d = Deadline::unlimited();
    let l = load(&idx, &fixture, &d).unwrap();
    let graph = RowGraph::build(&idx, &l.data, &d).unwrap();
    if graph.total == 0 {
        return None;
    }
    let mut g = SplitMix(seed ^ 0x77);
    let pick = |g: &mut SplitMix| {
        let gid = g.below(graph.total as u64) as usize;
        let (t, r) = graph.locate(gid);
        (gid, (idx.tables[t].name.clone(), row_key(&idx, &l.data, t, r)))
    };
    let mut seeds = Vec::new();
    let mut triggers = BTreeSet::new();
    for _ in 0..ntrig {
        let (gid, k) = pick(&mut g);
        seeds.push(gid);
        triggers.insert(k);
    }
    let mut roots = Vec::new();
    for _ in 0..nroots {
        let (gid, (table, key)) = pick(&mut g);
        seeds.push(gid);
        roots.push(RowRef { table, key });
    }
    let mut mark = vec![false; graph.total];
    graph.up_closure(seeds, &mut mark);
    let mut expected_min = BTreeSet::new();
    for (gid, m) in mark.iter().enumerate() {
        if *m {
            let (t, r) = graph.locate(gid);
            expected_min.insert((idx.tables[t].name.clone(), row_key(&idx, &l.data, t, r)));
        }
    }
    let input = ReduceNextInput {
        schema,
        reference_fixture: fixture,
        roots,
        state: None,
        last_result: None,
        seed: JsonInt(i128::from(seed % 3)),
        max_evaluations: 100_000,
    };
    Some(Case { input, triggers, expected_min })
}

proptest! {
    #![proptest_config(ProptestConfig::with_cases(64))]

    #[test]
    fn monotone_trigger_reduces_to_closure(seed in any::<u64>(), tables in 1usize..5, rows in 1usize..9, ntrig in 1usize..3, nroots in 0usize..2) {
        let Some(c) = case(seed, tables, rows, ntrig, nroots) else { return Ok(()) };
        let idx = SchemaIndex::new(&c.input.schema).unwrap();
        let d = Deadline::unlimited();
        let mut seen = 0usize;
        let res = run_to_completion(&c.input, &d, |cand| {
            seen += 1;
            let v = validate_fixture(&idx, cand, &d).unwrap();
            assert!(v.violations.iter().all(|x| x.kind != ViolationKind::FkOrphan), "candidate not FK-closed");
            if c.triggers.is_subset(&keys_of(&idx, cand)) { ReduceOutcome::Matched } else { ReduceOutcome::NotMatched }
        }).unwrap();
        prop_assert_eq!(res.status, ReduceStatus::OneMinimal);
        prop_assert!(res.done);
        prop_assert_eq!(keys_of(&idx, &res.best.fixture), c.expected_min.clone());
        prop_assert_eq!(res.coverage.tested_removals, res.coverage.total_removals);
        prop_assert_eq!(res.evaluations as usize, seen);
    }

    #[test]
    fn non_monotone_oracle_result_is_one_minimal(seed in any::<u64>(), tables in 1usize..5, rows in 2usize..8) {
        let Some(c) = case(seed, tables, rows, 1, 0) else { return Ok(()) };
        let idx = SchemaIndex::new(&c.input.schema).unwrap();
        let d = Deadline::unlimited();
        // matched iff the trigger row is present and the row count is odd (non-monotone)
        let oracle = |f: &Fixture| c.triggers.is_subset(&keys_of(&idx, f)) && f.row_count() % 2 == 1;
        prop_assume!(oracle(&c.input.reference_fixture));
        let res = run_to_completion(&c.input, &d, |f| if oracle(f) { ReduceOutcome::Matched } else { ReduceOutcome::NotMatched }).unwrap();
        prop_assert_eq!(res.status, ReduceStatus::OneMinimal);
        prop_assert!(oracle(&res.best.fixture));
        // every dependency-aware single-row removal from the result loses the failure
        let l = load(&idx, &res.best.fixture, &d).unwrap();
        let graph = RowGraph::build(&idx, &l.data, &d).unwrap();
        let all = vec![true; graph.total];
        for gid in 0..graph.total {
            let (t, r) = graph.locate(gid);
            let k = (idx.tables[t].name.clone(), row_key(&idx, &l.data, t, r));
            if c.expected_min.contains(&k) && c.triggers.contains(&k) { continue; }
            let gone = graph.down_closure([gid], &all);
            let mut f = res.best.fixture.clone();
            for (ti, rows) in f.tables.iter_mut() {
                let t = idx.table(ti).unwrap();
                let mut i = 0usize;
                rows.retain(|_| { let keep = !gone[graph.gid(t, i)]; i += 1; keep });
            }
            f.tables.retain(|_, v| !v.is_empty());
            prop_assert!(!oracle(&f), "removal of a single row kept the failure: not 1-minimal");
        }
    }

    #[test]
    fn deterministic_sequence(seed in any::<u64>(), tables in 1usize..4, rows in 1usize..7) {
        let Some(c) = case(seed, tables, rows, 1, 0) else { return Ok(()) };
        let idx = SchemaIndex::new(&c.input.schema).unwrap();
        let d = Deadline::unlimited();
        let mut runs = Vec::new();
        for _ in 0..2 {
            let mut hashes = Vec::new();
            let res = run_to_completion(&c.input, &d, |f| {
                hashes.push(protocol::fixture_hash(f).0);
                if c.triggers.is_subset(&keys_of(&idx, f)) { ReduceOutcome::Matched } else { ReduceOutcome::NotMatched }
            }).unwrap();
            runs.push((hashes, res.best.candidate_hash.clone(), res.state.clone()));
        }
        prop_assert_eq!(&runs[0], &runs[1]);
    }

    #[test]
    fn budget_is_honoured_and_best_is_matched(seed in any::<u64>(), budget in 1u64..6) {
        let Some(mut c) = case(seed, 3, 6, 1, 0) else { return Ok(()) };
        c.input.max_evaluations = budget;
        let idx = SchemaIndex::new(&c.input.schema).unwrap();
        let d = Deadline::unlimited();
        let res = run_to_completion(&c.input, &d, |f| {
            if c.triggers.is_subset(&keys_of(&idx, f)) { ReduceOutcome::Matched } else { ReduceOutcome::NotMatched }
        }).unwrap();
        prop_assert!(res.evaluations <= budget);
        prop_assert!(c.triggers.is_subset(&keys_of(&idx, &res.best.fixture)));
        if res.status == ReduceStatus::BudgetExhausted {
            prop_assert_eq!(res.evaluations, budget);
        }
    }

    #[test]
    fn infra_outcomes_are_retried_not_counted_as_disappeared(seed in any::<u64>()) {
        let Some(c) = case(seed, 3, 6, 1, 0) else { return Ok(()) };
        let idx = SchemaIndex::new(&c.input.schema).unwrap();
        let d = Deadline::unlimited();
        let plain = run_to_completion(&c.input, &d, |f| {
            if c.triggers.is_subset(&keys_of(&idx, f)) { ReduceOutcome::Matched } else { ReduceOutcome::NotMatched }
        }).unwrap();
        let mut flip = false;
        let flaky = run_to_completion(&c.input, &d, |f| {
            flip = !flip;
            if flip { return ReduceOutcome::Infra; }
            if c.triggers.is_subset(&keys_of(&idx, f)) { ReduceOutcome::Matched } else { ReduceOutcome::NotMatched }
        }).unwrap();
        prop_assert_eq!(&plain.best.candidate_hash, &flaky.best.candidate_hash);
        prop_assert_eq!(flaky.evaluations, plain.evaluations * 2);
    }
}

#[test]
fn attributes_are_simplified_unless_needed() {
    let input: ReduceNextInput = serde_json::from_str(
        r#"{"schema":{"tables":[{"name":"t","primary_key":["id"],"columns":[
              {"name":"id","type":{"kind":"integer"},"nullable":false},
              {"name":"note","type":{"kind":"text"}},
              {"name":"qty","type":{"kind":"integer"},"nullable":false},
              {"name":"flag","type":{"kind":"boolean"},"nullable":false}],
            "checks":[{"name":"qty_nonneg","expression":"qty >= 0","supported":true,
              "predicate":{"kind":"cmp","left":{"kind":"col","table":"t","column":"qty"},"op":"ge","right":{"kind":"lit","value":0}}}]}]},
           "reference_fixture":{"tables":{"t":[
              {"id":1,"note":"keep me out","qty":42,"flag":true},
              {"id":2,"note":"trigger","qty":17,"flag":true},
              {"id":3,"note":"x","qty":5,"flag":false}]}}}"#,
    )
    .unwrap();
    let d = Deadline::unlimited();
    let res = run_to_completion(&input, &d, |f| {
        let rows = f.tables.get("t").cloned().unwrap_or_default();
        if rows.iter().any(|r| r.get("qty") == Some(&FixtureValue::Int(17))) {
            ReduceOutcome::Matched
        } else {
            ReduceOutcome::NotMatched
        }
    })
    .unwrap();
    assert_eq!(res.status, ReduceStatus::OneMinimal);
    let rows = &res.best.fixture.tables["t"];
    assert_eq!(rows.len(), 1);
    assert_eq!(rows[0]["qty"], FixtureValue::Int(17));
    // "" (2 canonical bytes) is smaller than null (4 bytes)
    assert_eq!(rows[0]["note"], FixtureValue::Str(String::new()));
    // false (5 bytes) is not smaller than true (4 bytes): kept
    assert_eq!(rows[0]["flag"], FixtureValue::Bool(true));
    assert_eq!(rows[0]["id"], FixtureValue::Int(2));
}

// req: FR-29, T-08
#[test]
fn row_pass_after_attribute_changes_tests_single_removals_only() {
    // Five rows are needed, one is not; every note can be simplified. The first row pass removes row 6,
    // the attribute pass simplifies the notes and a second row pass must re-check the five rows (the
    // 1-minimality certificate) with one removal each instead of a full ddmin from granularity 1.
    let input: ReduceNextInput = serde_json::from_str(
        r#"{"schema":{"tables":[{"name":"t","primary_key":["id"],"columns":[
              {"name":"id","type":{"kind":"integer"},"nullable":false},
              {"name":"note","type":{"kind":"text"},"nullable":false}]}]},
           "reference_fixture":{"tables":{"t":[
              {"id":1,"note":"n1"},{"id":2,"note":"n2"},{"id":3,"note":"n3"},
              {"id":4,"note":"n4"},{"id":5,"note":"n5"},{"id":6,"note":"n6"}]}}}"#,
    )
    .unwrap();
    let ids = |f: &Fixture| -> BTreeSet<i64> {
        f.tables
            .get("t")
            .into_iter()
            .flatten()
            .filter_map(|r| match r.get("id") {
                Some(FixtureValue::Int(i)) => Some(*i),
                _ => None,
            })
            .collect()
    };
    let needed: BTreeSet<i64> = (1..=5).collect();
    let d = Deadline::unlimited();
    let mut seen: Vec<(usize, bool)> = Vec::new();
    let res = run_to_completion(&input, &d, |f| {
        let matched = needed.is_subset(&ids(f));
        seen.push((f.row_count(), matched));
        if matched {
            ReduceOutcome::Matched
        } else {
            ReduceOutcome::NotMatched
        }
    })
    .unwrap();
    assert_eq!(res.status, ReduceStatus::OneMinimal);
    assert_eq!(ids(&res.best.fixture), needed);
    assert!(res.best.fixture.tables["t"].iter().all(|r| r["note"] == FixtureValue::Str(String::new())));
    // the last accepted candidate is the attribute simplification; the final row pass follows it
    let last_accept = seen.iter().rposition(|&(_, matched)| matched).expect("an accepted candidate");
    assert_eq!(seen[last_accept].0, 5, "the last acceptance keeps the five rows: {seen:?}");
    let later_rows = seen.len() - last_accept - 1;
    assert_eq!(later_rows, 5, "final row pass: one removal per row expected: {seen:?}");
    assert_eq!(res.coverage.tested_removals, res.coverage.total_removals);
}

#[test]
fn protocol_misuse_is_rejected() {
    let input: ReduceNextInput = serde_json::from_str(
        r#"{"schema":{"tables":[{"name":"t","primary_key":["id"],"columns":[{"name":"id","type":{"kind":"integer"}}]}]},
           "reference_fixture":{"tables":{"t":[{"id":1},{"id":2}]}}}"#,
    )
    .unwrap();
    let d = Deadline::unlimited();
    let first = reduce_next(&input, &d).unwrap();
    let cand = first.candidate.clone().unwrap();
    // wrong hash
    let mut bad = input.clone();
    bad.state = Some(first.state.clone());
    bad.last_result = Some(ReduceLastResult { candidate_hash: "sha256:00".into(), outcome: ReduceOutcome::Matched });
    assert_eq!(reduce_next(&bad, &d).unwrap_err().code, protocol::EngineErrorCode::InvalidInput);
    // missing last_result
    let mut missing = input.clone();
    missing.state = Some(first.state.clone());
    assert!(reduce_next(&missing, &d).is_err());
    // state from another reference
    let mut other = input.clone();
    other.state = Some(first.state.clone());
    other.last_result = Some(ReduceLastResult { candidate_hash: cand.candidate_hash.clone(), outcome: ReduceOutcome::Matched });
    other.reference_fixture.tables.get_mut("t").unwrap().pop();
    assert!(reduce_next(&other, &d).is_err());
    // corrupt state
    let mut corrupt = input.clone();
    let mut st = first.state.clone();
    st.insert("keep".into(), serde_json::json!([99]));
    corrupt.state = Some(st);
    corrupt.last_result = Some(ReduceLastResult { candidate_hash: cand.candidate_hash, outcome: ReduceOutcome::Matched });
    assert!(reduce_next(&corrupt, &d).is_err());
}
