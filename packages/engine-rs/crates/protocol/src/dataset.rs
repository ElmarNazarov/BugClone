// SPDX-License-Identifier: Apache-2.0
//! Dataset schema IR, fixtures and the predicate DSL. Mirrors `bugclone_domain.models.dataset`
//! field by field (unknown fields are rejected like the Python `StrictModel`).

use std::collections::BTreeMap;

use serde::{Deserialize, Serialize};
use serde_json::Value;

use crate::value::FixtureValue;

pub const DATASET_SCHEMA: &str = "bugclone.dataset-schema.v1";
pub const FIXTURE_SCHEMA: &str = "bugclone.fixture.v1";

#[derive(Debug, Clone, Copy, PartialEq, Eq, Default, Serialize, Deserialize)]
pub enum DatasetSchemaVersion {
    #[default]
    #[serde(rename = "bugclone.dataset-schema.v1")]
    V1,
}

#[derive(Debug, Clone, Copy, PartialEq, Eq, Default, Serialize, Deserialize, Hash)]
pub enum FixtureSchemaVersion {
    #[default]
    #[serde(rename = "bugclone.fixture.v1")]
    V1,
}

#[derive(Debug, Clone, Copy, PartialEq, Eq, Default, Serialize, Deserialize)]
#[serde(rename_all = "lowercase")]
pub enum StoreEngine {
    #[default]
    Postgresql,
    Mysql,
    Sqlite,
    Mongodb,
}

/// Mirrors `bugclone_domain.models.dataset.ColumnKind`.
#[derive(Debug, Clone, Copy, PartialEq, Eq, Hash, Serialize, Deserialize)]
#[serde(rename_all = "snake_case")]
pub enum ColumnKind {
    Smallint,
    Integer,
    Bigint,
    Numeric,
    Real,
    Double,
    Text,
    Varchar,
    Char,
    Boolean,
    Date,
    Time,
    Timestamp,
    Timestamptz,
    Interval,
    Uuid,
    Json,
    Jsonb,
    Bytea,
    Enum,
    ObjectId,
    Other,
}

impl ColumnKind {
    pub fn is_integer(self) -> bool {
        matches!(self, ColumnKind::Smallint | ColumnKind::Integer | ColumnKind::Bigint)
    }

    pub fn is_decimal(self) -> bool {
        matches!(self, ColumnKind::Numeric | ColumnKind::Real | ColumnKind::Double)
    }

    pub fn is_numeric(self) -> bool {
        self.is_integer() || self.is_decimal()
    }

    pub fn is_text(self) -> bool {
        matches!(self, ColumnKind::Text | ColumnKind::Varchar | ColumnKind::Char)
    }

    pub fn is_temporal(self) -> bool {
        matches!(self, ColumnKind::Date | ColumnKind::Time | ColumnKind::Timestamp | ColumnKind::Timestamptz)
    }

    pub fn as_str(self) -> &'static str {
        match self {
            ColumnKind::Smallint => "smallint",
            ColumnKind::Integer => "integer",
            ColumnKind::Bigint => "bigint",
            ColumnKind::Numeric => "numeric",
            ColumnKind::Real => "real",
            ColumnKind::Double => "double",
            ColumnKind::Text => "text",
            ColumnKind::Varchar => "varchar",
            ColumnKind::Char => "char",
            ColumnKind::Boolean => "boolean",
            ColumnKind::Date => "date",
            ColumnKind::Time => "time",
            ColumnKind::Timestamp => "timestamp",
            ColumnKind::Timestamptz => "timestamptz",
            ColumnKind::Interval => "interval",
            ColumnKind::Uuid => "uuid",
            ColumnKind::Json => "json",
            ColumnKind::Jsonb => "jsonb",
            ColumnKind::Bytea => "bytea",
            ColumnKind::Enum => "enum",
            ColumnKind::ObjectId => "object_id",
            ColumnKind::Other => "other",
        }
    }
}

#[derive(Debug, Clone, PartialEq, Serialize, Deserialize)]
#[serde(deny_unknown_fields)]
pub struct ColumnType {
    pub kind: ColumnKind,
    #[serde(default)]
    pub db_type: String,
    #[serde(default)]
    pub length: Option<u32>,
    #[serde(default)]
    pub precision: Option<u32>,
    #[serde(default)]
    pub scale: Option<u32>,
    #[serde(default)]
    pub enum_values: Option<Vec<String>>,
}

impl ColumnType {
    pub fn of(kind: ColumnKind) -> Self {
        ColumnType { kind, db_type: String::new(), length: None, precision: None, scale: None, enum_values: None }
    }
}

#[derive(Debug, Clone, Copy, PartialEq, Eq, Default, Serialize, Deserialize)]
#[serde(rename_all = "lowercase")]
pub enum ColumnDefault {
    #[default]
    None,
    Literal,
    Sequence,
    Identity,
    Expression,
    Generated,
}

fn default_true() -> bool {
    true
}

#[derive(Debug, Clone, PartialEq, Serialize, Deserialize)]
#[serde(deny_unknown_fields)]
pub struct Column {
    pub name: String,
    #[serde(rename = "type")]
    pub ty: ColumnType,
    #[serde(default = "default_true")]
    pub nullable: bool,
    #[serde(default)]
    pub default: ColumnDefault,
    #[serde(default)]
    pub default_literal: Option<Value>,
    #[serde(default)]
    pub generated: bool,
    #[serde(default)]
    pub sensitive: bool,
}

impl Column {
    pub fn new(name: &str, kind: ColumnKind, nullable: bool) -> Self {
        Column {
            name: name.to_string(),
            ty: ColumnType::of(kind),
            nullable,
            default: ColumnDefault::None,
            default_literal: None,
            generated: false,
            sensitive: false,
        }
    }

    /// Generated columns are computed by the database and never written by fixtures.
    pub fn is_generated(&self) -> bool {
        self.generated || self.default == ColumnDefault::Generated
    }
}

fn default_on_delete() -> String {
    "NO ACTION".to_string()
}

#[derive(Debug, Clone, PartialEq, Serialize, Deserialize)]
#[serde(deny_unknown_fields)]
pub struct ForeignKey {
    pub name: String,
    pub columns: Vec<String>,
    pub ref_table: String,
    pub ref_columns: Vec<String>,
    #[serde(default)]
    pub deferrable: bool,
    #[serde(default)]
    pub initially_deferred: bool,
    #[serde(default = "default_on_delete")]
    pub on_delete: String,
}

#[derive(Debug, Clone, PartialEq, Serialize, Deserialize)]
#[serde(deny_unknown_fields)]
pub struct UniqueConstraint {
    pub name: String,
    pub columns: Vec<String>,
}

// ------------------------------------------------------------------------------ predicate DSL

#[derive(Debug, Clone, PartialEq, Serialize, Deserialize)]
#[serde(deny_unknown_fields)]
pub struct ColExpr {
    pub table: String,
    pub column: String,
}

#[derive(Debug, Clone, PartialEq, Serialize, Deserialize)]
#[serde(deny_unknown_fields)]
pub struct LitExpr {
    pub value: Value,
}

#[derive(Debug, Clone, Copy, PartialEq, Eq, Serialize, Deserialize)]
#[serde(rename_all = "lowercase")]
pub enum AggFn {
    Sum,
    Count,
    Min,
    Max,
}

#[derive(Debug, Clone, PartialEq, Serialize, Deserialize)]
#[serde(deny_unknown_fields)]
pub struct AggExpr {
    #[serde(rename = "fn")]
    pub func: AggFn,
    pub table: String,
    #[serde(default)]
    pub column: Option<String>,
    pub via_fk: String,
}

#[derive(Debug, Clone, Copy, PartialEq, Eq, Serialize, Deserialize)]
#[serde(rename_all = "lowercase")]
pub enum ArithOp {
    Add,
    Sub,
    Mul,
}

#[derive(Debug, Clone, PartialEq, Serialize, Deserialize)]
#[serde(deny_unknown_fields)]
pub struct ArithExpr {
    pub op: ArithOp,
    pub left: Box<Expr>,
    pub right: Box<Expr>,
}

#[derive(Debug, Clone, PartialEq, Serialize, Deserialize)]
#[serde(deny_unknown_fields)]
pub struct LenExpr {
    pub arg: Box<Expr>,
}

/// `Expr = ColExpr | LitExpr | AggExpr | ArithExpr | LenExpr` discriminated by `kind`.
#[derive(Debug, Clone, PartialEq, Serialize, Deserialize)]
#[serde(tag = "kind")]
pub enum Expr {
    #[serde(rename = "col")]
    Col(ColExpr),
    #[serde(rename = "lit")]
    Lit(LitExpr),
    #[serde(rename = "agg")]
    Agg(AggExpr),
    #[serde(rename = "arith")]
    Arith(ArithExpr),
    #[serde(rename = "len")]
    Len(LenExpr),
}

#[derive(Debug, Clone, Copy, PartialEq, Eq, Hash, Serialize, Deserialize)]
#[serde(rename_all = "lowercase")]
pub enum CmpOp {
    Eq,
    Ne,
    Lt,
    Le,
    Gt,
    Ge,
}

impl CmpOp {
    /// Logical negation: `not (a op b)` == `a op' b` for totally ordered, non-null operands.
    pub fn negate(self) -> CmpOp {
        match self {
            CmpOp::Eq => CmpOp::Ne,
            CmpOp::Ne => CmpOp::Eq,
            CmpOp::Lt => CmpOp::Ge,
            CmpOp::Le => CmpOp::Gt,
            CmpOp::Gt => CmpOp::Le,
            CmpOp::Ge => CmpOp::Lt,
        }
    }

    /// Operand swap: `a op b` == `b op' a`.
    pub fn flip(self) -> CmpOp {
        match self {
            CmpOp::Eq => CmpOp::Eq,
            CmpOp::Ne => CmpOp::Ne,
            CmpOp::Lt => CmpOp::Gt,
            CmpOp::Le => CmpOp::Ge,
            CmpOp::Gt => CmpOp::Lt,
            CmpOp::Ge => CmpOp::Le,
        }
    }
}

#[derive(Debug, Clone, PartialEq, Serialize, Deserialize)]
#[serde(deny_unknown_fields)]
pub struct CmpPred {
    pub left: Expr,
    pub op: CmpOp,
    pub right: Expr,
}

#[derive(Debug, Clone, PartialEq, Serialize, Deserialize)]
#[serde(deny_unknown_fields)]
pub struct InPred {
    pub expr: Expr,
    pub values: Vec<Value>,
}

fn default_regex_max_length() -> u32 {
    256
}

#[derive(Debug, Clone, PartialEq, Serialize, Deserialize)]
#[serde(deny_unknown_fields)]
pub struct RegexPred {
    pub expr: Expr,
    pub pattern: String,
    #[serde(default = "default_regex_max_length")]
    pub max_length: u32,
}

#[derive(Debug, Clone, PartialEq, Serialize, Deserialize)]
#[serde(deny_unknown_fields)]
pub struct NullPred {
    pub expr: Expr,
}

#[derive(Debug, Clone, PartialEq, Serialize, Deserialize)]
#[serde(deny_unknown_fields)]
pub struct UniquePred {
    pub table: String,
    pub columns: Vec<String>,
}

#[derive(Debug, Clone, PartialEq, Serialize, Deserialize)]
#[serde(deny_unknown_fields)]
pub struct DateRangePred {
    pub expr: Expr,
    #[serde(default)]
    pub min: Option<String>,
    #[serde(default)]
    pub max: Option<String>,
}

#[derive(Debug, Clone, PartialEq, Serialize, Deserialize)]
#[serde(deny_unknown_fields)]
pub struct TransitionPred {
    pub table: String,
    pub column: String,
    pub allowed: Vec<(String, String)>,
}

#[derive(Debug, Clone, PartialEq, Serialize, Deserialize)]
#[serde(deny_unknown_fields)]
pub struct BoolPred {
    pub args: Vec<Predicate>,
}

/// `Predicate` discriminated by `kind`. `is_null`/`not_null` share `NullPred`, and
/// `and`/`or`/`not` share `BoolPred` exactly like the Python models.
#[derive(Debug, Clone, PartialEq, Serialize, Deserialize)]
#[serde(tag = "kind")]
pub enum Predicate {
    #[serde(rename = "cmp")]
    Cmp(CmpPred),
    #[serde(rename = "in")]
    In(InPred),
    #[serde(rename = "regex")]
    Regex(RegexPred),
    #[serde(rename = "is_null")]
    IsNull(NullPred),
    #[serde(rename = "not_null")]
    NotNull(NullPred),
    #[serde(rename = "unique")]
    Unique(UniquePred),
    #[serde(rename = "date_range")]
    DateRange(DateRangePred),
    #[serde(rename = "transition")]
    Transition(TransitionPred),
    #[serde(rename = "and")]
    And(BoolPred),
    #[serde(rename = "or")]
    Or(BoolPred),
    #[serde(rename = "not")]
    Not(BoolPred),
}

#[derive(Debug, Clone, Copy, PartialEq, Eq, Default, Serialize, Deserialize)]
#[serde(rename_all = "lowercase")]
pub enum Quantifier {
    #[default]
    Exists,
    Forall,
}

#[derive(Debug, Clone, PartialEq, Serialize, Deserialize)]
#[serde(deny_unknown_fields)]
pub struct ScopedPredicate {
    pub id: String,
    #[serde(default)]
    pub scope_table: Option<String>,
    #[serde(default)]
    pub quantifier: Quantifier,
    pub predicate: Predicate,
    #[serde(default)]
    pub negate: bool,
    #[serde(default)]
    pub description: Option<String>,
}

#[derive(Debug, Clone, PartialEq, Serialize, Deserialize)]
#[serde(deny_unknown_fields)]
pub struct CheckConstraint {
    pub name: String,
    pub expression: String,
    #[serde(default)]
    pub predicate: Option<Predicate>,
    #[serde(default)]
    pub supported: bool,
}

#[derive(Debug, Clone, PartialEq, Serialize, Deserialize)]
#[serde(deny_unknown_fields)]
pub struct Table {
    pub name: String,
    pub columns: Vec<Column>,
    #[serde(default)]
    pub primary_key: Vec<String>,
    #[serde(default)]
    pub uniques: Vec<UniqueConstraint>,
    #[serde(default)]
    pub foreign_keys: Vec<ForeignKey>,
    #[serde(default)]
    pub checks: Vec<CheckConstraint>,
    #[serde(default)]
    pub row_estimate: Option<i64>,
    #[serde(default)]
    pub unsupported: Vec<String>,
}

impl Table {
    pub fn column(&self, name: &str) -> Option<&Column> {
        self.columns.iter().find(|c| c.name == name)
    }
}

#[derive(Debug, Clone, PartialEq, Serialize, Deserialize)]
#[serde(deny_unknown_fields)]
pub struct UnsupportedObject {
    pub object: String,
    pub reason: String,
}

#[derive(Debug, Clone, PartialEq, Serialize, Deserialize)]
#[serde(deny_unknown_fields)]
pub struct DatasetSchema {
    #[serde(default)]
    pub schema_version: DatasetSchemaVersion,
    #[serde(default)]
    pub engine: StoreEngine,
    pub tables: Vec<Table>,
    #[serde(default)]
    pub unsupported: Vec<UnsupportedObject>,
}

/// One fixture row: column name -> value. Absent columns are left to database defaults.
pub type Row = BTreeMap<String, FixtureValue>;

#[derive(Debug, Clone, PartialEq, Default, Serialize, Deserialize)]
#[serde(deny_unknown_fields)]
pub struct Fixture {
    #[serde(default)]
    pub schema_version: FixtureSchemaVersion,
    #[serde(default)]
    pub tables: BTreeMap<String, Vec<Row>>,
}

impl Fixture {
    pub fn row_count(&self) -> usize {
        self.tables.values().map(Vec::len).sum()
    }
}

#[derive(Debug, Clone, PartialEq, Eq, Hash, Serialize, Deserialize)]
#[serde(deny_unknown_fields)]
pub struct RowRef {
    pub table: String,
    pub key: Vec<FixtureValue>,
}

fn default_min_rows() -> u32 {
    1
}

#[derive(Debug, Clone, PartialEq, Serialize, Deserialize)]
#[serde(deny_unknown_fields)]
pub struct TableTarget {
    pub table: String,
    #[serde(default = "default_min_rows")]
    pub min_rows: u32,
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn predicate_tags_roundtrip() {
        let src = r#"{"kind":"and","args":[
            {"kind":"cmp","left":{"kind":"agg","fn":"sum","table":"public.s","column":"qty","via_fk":"fk"},
             "op":"gt","right":{"kind":"col","table":"public.o","column":"q"}},
            {"kind":"is_null","expr":{"kind":"lit","value":null}},
            {"kind":"not_null","expr":{"kind":"len","arg":{"kind":"lit","value":"ab"}}},
            {"kind":"transition","table":"t","column":"c","allowed":[["a","b"]]},
            {"kind":"regex","expr":{"kind":"lit","value":"x"},"pattern":"^x$"}
        ]}"#;
        let p: Predicate = serde_json::from_str(src).unwrap();
        let back = serde_json::to_value(&p).unwrap();
        let again: Predicate = serde_json::from_value(back.clone()).unwrap();
        assert_eq!(p, again);
        assert_eq!(back["args"][1]["kind"], "is_null");
        assert_eq!(back["args"][4]["max_length"], 256);
    }

    #[test]
    fn unknown_fields_rejected() {
        let bad = r#"{"kind":"col","table":"t","column":"c","extra":1}"#;
        assert!(serde_json::from_str::<Expr>(bad).is_err());
        let bad_schema = r#"{"tables":[],"what":1}"#;
        assert!(serde_json::from_str::<DatasetSchema>(bad_schema).is_err());
    }

    #[test]
    fn schema_defaults() {
        let s: DatasetSchema =
            serde_json::from_str(r#"{"tables":[{"name":"public.t","columns":[{"name":"id","type":{"kind":"integer"}}]}]}"#).unwrap();
        assert_eq!(s.schema_version, DatasetSchemaVersion::V1);
        assert!(s.tables[0].columns[0].nullable);
        let v = serde_json::to_value(&s).unwrap();
        assert_eq!(v["schema_version"], DATASET_SCHEMA);
        assert_eq!(v["tables"][0]["columns"][0]["type"]["db_type"], "");
        assert!(serde_json::from_str::<DatasetSchema>(r#"{"schema_version":"v2","tables":[]}"#).is_err());
    }

    #[test]
    fn fixture_version_checked() {
        let f: Fixture = serde_json::from_str(r#"{"tables":{"t":[{"a":1}]}}"#).unwrap();
        assert_eq!(f.row_count(), 1);
        assert!(serde_json::from_str::<Fixture>(r#"{"schema_version":"x","tables":{}}"#).is_err());
        assert!(serde_json::from_str::<Fixture>(r#"{"tables":{"t":[{"a":1.5}]}}"#).is_err());
    }
}
