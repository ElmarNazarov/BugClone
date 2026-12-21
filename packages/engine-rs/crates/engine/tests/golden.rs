// SPDX-License-Identifier: Apache-2.0
//! Golden JSONL fixtures shared with the Python bridge tests (`testdata/golden`).
//!
//! `requests.jsonl` and `hashes.json` are produced by `python -m bugclone_engine.golden --write`
//! (hashes computed with `bugclone_domain.canonical.content_hash`); `responses.jsonl` is the
//! recorded engine output. Any behaviour change shows up here as a byte-level diff.

use std::path::PathBuf;

use bugclone_engine::{handle_line, Limits};
use protocol::canonical::fixture_hash;
use protocol::Fixture;
use serde_json::Value;

fn golden(name: &str) -> String {
    let path = PathBuf::from(env!("CARGO_MANIFEST_DIR")).join("../../testdata/golden").join(name);
    std::fs::read_to_string(&path).unwrap_or_else(|e| panic!("cannot read {}: {e}", path.display()))
}

#[test]
fn responses_match_recorded_golden_lines() {
    let requests = golden("requests.jsonl");
    let responses = golden("responses.jsonl");
    let requests: Vec<&str> = requests.lines().collect();
    let responses: Vec<&str> = responses.lines().collect();
    assert_eq!(requests.len(), responses.len(), "one response per request");
    assert!(requests.len() >= 20, "golden set covers every operation and the error codes");
    let limits = Limits::default();
    for (req, expected) in requests.iter().zip(&responses) {
        let actual = serde_json::to_string(&handle_line(req, &limits)).unwrap();
        let id = serde_json::from_str::<Value>(req).unwrap()["request_id"].clone();
        assert_eq!(&actual, expected, "golden mismatch for request {id}");
    }
}

#[test]
fn golden_set_covers_every_operation_and_error_code() {
    let responses = golden("responses.jsonl");
    let requests = golden("requests.jsonl");
    let mut ops: Vec<String> =
        requests.lines().map(|l| serde_json::from_str::<Value>(l).unwrap()["operation"].as_str().unwrap().to_string()).collect();
    ops.sort();
    ops.dedup();
    for op in protocol::OPERATIONS {
        assert!(ops.iter().any(|o| o == op), "operation {op} missing from golden requests");
    }
    let mut codes: Vec<String> =
        responses.lines().filter_map(|l| serde_json::from_str::<Value>(l).unwrap()["error"]["code"].as_str().map(str::to_string)).collect();
    codes.sort();
    codes.dedup();
    assert_eq!(codes, ["BUDGET", "INVALID_INPUT", "SCHEMA_MISMATCH", "UNSUPPORTED_CONSTRAINT"]);
}

#[test]
fn fixture_hashes_equal_python_content_hash() {
    let cases: Vec<Value> = serde_json::from_str(&golden("hashes.json")).unwrap();
    assert!(cases.len() >= 3);
    for case in cases {
        let fixture: Fixture = serde_json::from_value(case["fixture"].clone()).unwrap();
        let (hash, bytes) = fixture_hash(&fixture);
        assert_eq!(hash, case["hash"].as_str().unwrap(), "hash of {}", case["name"]);
        assert_eq!(bytes, case["bytes"].as_u64().unwrap(), "canonical size of {}", case["name"]);
    }
}

#[test]
fn returned_candidate_hashes_are_self_consistent() {
    for line in golden("responses.jsonl").lines() {
        let resp: Value = serde_json::from_str(line).unwrap();
        let result = &resp["result"];
        let mut pairs = Vec::new();
        if result["candidate_hash"].is_string() {
            pairs.push((&result["candidate_hash"], &result["fixture"], &result["bytes"]));
        }
        for key in ["candidate", "best"] {
            if result[key]["candidate_hash"].is_string() {
                pairs.push((&result[key]["candidate_hash"], &result[key]["fixture"], &result[key]["bytes"]));
            }
        }
        for (hash, fixture, bytes) in pairs {
            let fixture: Fixture = serde_json::from_value(fixture.clone()).unwrap();
            let (h, b) = fixture_hash(&fixture);
            assert_eq!(h, hash.as_str().unwrap());
            assert_eq!(b, bytes.as_u64().unwrap());
        }
    }
}
