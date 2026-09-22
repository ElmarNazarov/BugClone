//! JSONL request/response envelopes and per-operation inputs/results. Mirrors
//! `bugclone_domain.models.engine` field by field (JSON field `schema`, alias `db_schema`).

use serde::{Deserialize, Serialize};
use serde_json::{Map, Value};

use crate::dataset::{DatasetSchema, Fixture, RowRef, ScopedPredicate, TableTarget};
use crate::error::EngineErrorCode;
use crate::value::{FixtureValue, JsonInt};

pub const ENGINE_PROTOCOL: &str = "bugclone.engine.v1";

pub const OPERATIONS: [&str; 7] = [
    "engine.info",
    "graph.validate",
    "graph.scc",
    "graph.closure",
    "reduce.next_candidate",
    "candidate.generate",
    "candidate.score",
];

#[derive(Debug, Clone, PartialEq, Serialize, Deserialize)]
#[serde(deny_unknown_fields)]
pub struct EngineRequest {
    pub request_id: String,
    #[serde(default = "default_protocol")]
    pub protocol_version: String,
    pub operation: String,
    #[serde(default)]
    pub input: Map<String, Value>,
}

fn default_protocol() -> String {
    ENGINE_PROTOCOL.to_string()
}

#[derive(Debug, Clone, PartialEq, Serialize, Deserialize)]
#[serde(deny_unknown_fields)]
pub struct EngineError {
    pub code: EngineErrorCode,
    pub message: String,
    #[serde(default)]
    pub details: Map<String, Value>,
}

#[derive(Debug, Clone, PartialEq, Serialize, Deserialize)]
#[serde(deny_unknown_fields)]
pub struct EngineResponse {
    pub request_id: String,
    pub ok: bool,
    pub result: Option<Value>,
    pub error: Option<EngineError>,
    pub engine_version: String,
}

// ------------------------------------------------------------------------------ engine.info

#[derive(Debug, Clone, PartialEq, Serialize, Deserialize)]
#[serde(deny_unknown_fields)]
pub struct EngineInfoResult {
    pub engine_version: String,
    pub protocol_version: String,
    pub operations: Vec<String>,
    pub generator_version: String,
}

// ------------------------------------------------------------------------------ graph.*

/// Mirrors the `ConstraintViolationKind` literal.
#[derive(Debug, Clone, Copy, PartialEq, Eq, Hash, PartialOrd, Ord, Serialize, Deserialize)]
#[serde(rename_all = "snake_case")]
pub enum ViolationKind {
    FkOrphan,
    PkDuplicate,
    PkNull,
    UniqueViolation,
    NotNull,
    CheckFailed,
    TypeMismatch,
    UnknownTable,
    UnknownColumn,
    UnsupportedCycle,
    UnsupportedConstraint,
}

#[derive(Debug, Clone, PartialEq, Serialize, Deserialize)]
#[serde(deny_unknown_fields)]
pub struct ConstraintViolation {
    pub kind: ViolationKind,
    pub table: String,
    #[serde(default)]
    pub row_key: Option<Vec<FixtureValue>>,
    #[serde(default)]
    pub constraint: Option<String>,
    #[serde(default)]
    pub detail: String,
}

#[derive(Debug, Clone, PartialEq, Serialize, Deserialize)]
#[serde(deny_unknown_fields)]
pub struct GraphValidateInput {
    #[serde(rename = "schema", alias = "db_schema")]
    pub schema: DatasetSchema,
    pub fixture: Fixture,
}

#[derive(Debug, Clone, PartialEq, Default, Serialize, Deserialize)]
#[serde(deny_unknown_fields)]
pub struct GraphValidateResult {
    pub valid: bool,
    #[serde(default)]
    pub violations: Vec<ConstraintViolation>,
    #[serde(default)]
    pub load_order: Vec<Vec<String>>,
    #[serde(default)]
    pub deferred_groups: Vec<Vec<String>>,
    #[serde(default)]
    pub unsupported: Vec<String>,
}

#[derive(Debug, Clone, PartialEq, Eq, Serialize, Deserialize)]
#[serde(deny_unknown_fields)]
pub struct CycleInfo {
    pub tables: Vec<String>,
    pub deferrable: bool,
    pub loadable: bool,
}

#[derive(Debug, Clone, PartialEq, Serialize, Deserialize)]
#[serde(deny_unknown_fields)]
pub struct GraphSccInput {
    #[serde(rename = "schema", alias = "db_schema")]
    pub schema: DatasetSchema,
}

#[derive(Debug, Clone, PartialEq, Eq, Serialize, Deserialize)]
#[serde(deny_unknown_fields)]
pub struct GraphSccResult {
    pub components: Vec<Vec<String>>,
    pub order: Vec<usize>,
    #[serde(default)]
    pub cycles: Vec<CycleInfo>,
}

#[derive(Debug, Clone, PartialEq, Serialize, Deserialize)]
#[serde(deny_unknown_fields)]
pub struct GraphClosureInput {
    #[serde(rename = "schema", alias = "db_schema")]
    pub schema: DatasetSchema,
    pub fixture: Fixture,
    pub roots: Vec<RowRef>,
    #[serde(default)]
    pub include_children_via: Vec<String>,
}

#[derive(Debug, Clone, PartialEq, Serialize, Deserialize)]
#[serde(deny_unknown_fields)]
pub struct GraphClosureResult {
    pub rows: Vec<RowRef>,
    pub fixture: Fixture,
    pub row_count: u64,
}

// ------------------------------------------------------------------------------ reduce.next_candidate

#[derive(Debug, Clone, Copy, PartialEq, Eq, Hash, Serialize, Deserialize)]
#[serde(rename_all = "snake_case")]
pub enum ReduceOutcome {
    Matched,
    NotMatched,
    Invalid,
    Infra,
}

#[derive(Debug, Clone, PartialEq, Serialize, Deserialize)]
#[serde(deny_unknown_fields)]
pub struct ReduceLastResult {
    pub candidate_hash: String,
    pub outcome: ReduceOutcome,
}

#[derive(Debug, Clone, PartialEq, Serialize, Deserialize)]
#[serde(deny_unknown_fields)]
pub struct CandidateProposal {
    pub candidate_hash: String,
    pub fixture: Fixture,
    pub row_count: u64,
    pub bytes: u64,
    #[serde(default)]
    pub removed: Vec<RowRef>,
}

#[derive(Debug, Clone, PartialEq, Serialize, Deserialize)]
#[serde(deny_unknown_fields)]
pub struct BestCandidate {
    pub candidate_hash: String,
    pub fixture: Fixture,
    pub row_count: u64,
    pub bytes: u64,
}

#[derive(Debug, Clone, Copy, PartialEq, Eq, Default, Serialize, Deserialize)]
#[serde(deny_unknown_fields)]
pub struct ReduceCoverage {
    #[serde(default)]
    pub tested_removals: u64,
    #[serde(default)]
    pub total_removals: u64,
}

fn default_max_evaluations() -> u64 {
    100
}

#[derive(Debug, Clone, PartialEq, Serialize, Deserialize)]
#[serde(deny_unknown_fields)]
pub struct ReduceNextInput {
    #[serde(rename = "schema", alias = "db_schema")]
    pub schema: DatasetSchema,
    pub reference_fixture: Fixture,
    #[serde(default)]
    pub roots: Vec<RowRef>,
    #[serde(default)]
    pub state: Option<Map<String, Value>>,
    #[serde(default)]
    pub last_result: Option<ReduceLastResult>,
    #[serde(default)]
    pub seed: JsonInt,
    #[serde(default = "default_max_evaluations")]
    pub max_evaluations: u64,
}

#[derive(Debug, Clone, Copy, PartialEq, Eq, Serialize, Deserialize)]
#[serde(rename_all = "snake_case")]
pub enum ReduceStatus {
    Searching,
    OneMinimal,
    BudgetExhausted,
}

#[derive(Debug, Clone, PartialEq, Serialize, Deserialize)]
#[serde(deny_unknown_fields)]
pub struct ReduceNextResult {
    pub state: Map<String, Value>,
    pub candidate: Option<CandidateProposal>,
    pub done: bool,
    pub status: ReduceStatus,
    pub best: BestCandidate,
    pub coverage: ReduceCoverage,
    #[serde(default)]
    pub evaluations: u64,
    #[serde(default)]
    pub cache_hits: u64,
}

// ------------------------------------------------------------------------------ candidate.*

#[derive(Debug, Clone, Copy, PartialEq, Eq, Default, Serialize, Deserialize)]
#[serde(rename_all = "snake_case")]
pub enum GenerateStrategy {
    #[default]
    Targeted,
    Mutation,
    NegativeControl,
}

impl GenerateStrategy {
    pub fn as_str(self) -> &'static str {
        match self {
            GenerateStrategy::Targeted => "targeted",
            GenerateStrategy::Mutation => "mutation",
            GenerateStrategy::NegativeControl => "negative_control",
        }
    }
}

fn default_max_rows() -> u64 {
    1000
}

#[derive(Debug, Clone, PartialEq, Serialize, Deserialize)]
#[serde(deny_unknown_fields)]
pub struct CandidateGenerateInput {
    #[serde(rename = "schema", alias = "db_schema")]
    pub schema: DatasetSchema,
    #[serde(default)]
    pub predicates: Vec<ScopedPredicate>,
    #[serde(default)]
    pub targets: Vec<TableTarget>,
    #[serde(default)]
    pub seed: JsonInt,
    #[serde(default)]
    pub strategy: GenerateStrategy,
    #[serde(default)]
    pub base_fixture: Option<Fixture>,
    #[serde(default)]
    pub mutation_index: u64,
    #[serde(default)]
    pub sensitive_columns: Vec<String>,
    #[serde(default)]
    pub forbidden_values: Vec<String>,
    #[serde(default = "default_max_rows")]
    pub max_rows: u64,
}

#[derive(Debug, Clone, PartialEq, Serialize, Deserialize)]
#[serde(deny_unknown_fields)]
pub struct GenerationProvenance {
    pub seed: JsonInt,
    pub generator_version: String,
    pub strategy: String,
    #[serde(default)]
    pub mutation_index: u64,
}

#[derive(Debug, Clone, PartialEq, Serialize, Deserialize)]
#[serde(deny_unknown_fields)]
pub struct CandidateGenerateResult {
    pub fixture: Fixture,
    pub candidate_hash: String,
    pub row_count: u64,
    pub bytes: u64,
    #[serde(default)]
    pub satisfied: Vec<String>,
    #[serde(default)]
    pub unsatisfied: Vec<String>,
    #[serde(default)]
    pub violations: Vec<ConstraintViolation>,
    pub provenance: GenerationProvenance,
}

#[derive(Debug, Clone, PartialEq, Eq, Serialize, Deserialize)]
#[serde(deny_unknown_fields)]
pub struct ScoreItem {
    pub candidate_hash: String,
    pub matched: bool,
    pub constraints_ok: bool,
    pub safety_ok: bool,
    pub rows: u64,
    pub bytes: u64,
}

#[derive(Debug, Clone, PartialEq, Eq, Serialize, Deserialize)]
#[serde(deny_unknown_fields)]
pub struct CandidateScoreInput {
    pub candidates: Vec<ScoreItem>,
}

#[derive(Debug, Clone, PartialEq, Eq, Serialize, Deserialize)]
#[serde(deny_unknown_fields)]
pub struct CandidateScoreResult {
    pub ranking: Vec<String>,
    #[serde(default)]
    pub best: Option<String>,
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn schema_alias_accepted_and_serialized_as_schema() {
        let a: GraphSccInput = serde_json::from_str(r#"{"schema":{"tables":[]}}"#).unwrap();
        let b: GraphSccInput = serde_json::from_str(r#"{"db_schema":{"tables":[]}}"#).unwrap();
        assert_eq!(a, b);
        let v = serde_json::to_value(&a).unwrap();
        assert!(v.get("schema").is_some());
        assert!(v.get("db_schema").is_none());
    }

    #[test]
    fn optional_fields_serialize_as_null() {
        let r = EngineResponse {
            request_id: "r".into(),
            ok: true,
            result: Some(Value::Null),
            error: None,
            engine_version: "0".into(),
        };
        let v = serde_json::to_value(&r).unwrap();
        assert!(v.get("error").unwrap().is_null());
        let c = ConstraintViolation {
            kind: ViolationKind::FkOrphan,
            table: "t".into(),
            row_key: None,
            constraint: None,
            detail: String::new(),
        };
        let v = serde_json::to_value(&c).unwrap();
        assert_eq!(v["kind"], "fk_orphan");
        assert!(v["row_key"].is_null());
    }

    #[test]
    fn generate_defaults() {
        let g: CandidateGenerateInput = serde_json::from_str(r#"{"schema":{"tables":[]}}"#).unwrap();
        assert_eq!(g.strategy, GenerateStrategy::Targeted);
        assert_eq!(g.max_rows, 1000);
        assert_eq!(g.seed, JsonInt(0));
        let r: ReduceNextInput =
            serde_json::from_str(r#"{"schema":{"tables":[]},"reference_fixture":{}}"#).unwrap();
        assert_eq!(r.max_evaluations, 100);
    }
}
