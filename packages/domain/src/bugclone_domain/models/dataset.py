# SPDX-License-Identifier: Apache-2.0
"""Dataset schema IR, fixtures and the typed constraint/predicate DSL (§7.3-7.5, FR-27-35).

The same IR is consumed by the Rust engine over JSONL. Rules that keep Python and Rust hashing
identical:
  * fixture values are JSON ``null | bool | int | string`` only; decimals, floats, dates and
    timestamps are encoded as strings (ISO 8601 for dates/times, plain decimal text for numerics);
  * candidate hashes are computed by the Rust engine only and treated as opaque elsewhere.
Arbitrary expression evaluation is forbidden: CHECK constraints are kept as opaque text unless
an adapter parsed them into the supported predicate subset.
"""

from __future__ import annotations

from enum import StrEnum
from typing import Annotated, Any, Literal

from pydantic import Field, field_validator

from bugclone_domain.canonical import content_hash
from bugclone_domain.enums import DataMode
from bugclone_domain.models.common import StrictModel, omit_equal
from bugclone_domain.version import DATASET_SCHEMA, FIXTURE_SCHEMA

ConstraintViolationKind = Literal[
    "fk_orphan",
    "pk_duplicate",
    "pk_null",
    "unique_violation",
    "not_null",
    "check_failed",
    "type_mismatch",
    "unknown_table",
    "unknown_column",
    "unsupported_cycle",
    "unsupported_constraint",
]


class ColumnKind(StrEnum):
    SMALLINT = "smallint"
    INTEGER = "integer"
    BIGINT = "bigint"
    NUMERIC = "numeric"
    REAL = "real"
    DOUBLE = "double"
    TEXT = "text"
    VARCHAR = "varchar"
    CHAR = "char"
    BOOLEAN = "boolean"
    DATE = "date"
    TIME = "time"
    TIMESTAMP = "timestamp"
    TIMESTAMPTZ = "timestamptz"
    INTERVAL = "interval"
    UUID = "uuid"
    JSON = "json"
    JSONB = "jsonb"
    BYTEA = "bytea"
    ENUM = "enum"
    OBJECT_ID = "object_id"
    OTHER = "other"


class ColumnType(StrictModel):
    kind: ColumnKind
    db_type: str = ""
    length: int | None = Field(default=None, ge=1)
    precision: int | None = Field(default=None, ge=1)
    scale: int | None = Field(default=None, ge=0)
    enum_values: list[str] | None = None


ColumnDefaultKind = Literal["none", "literal", "sequence", "identity", "expression", "generated"]


class ColumnDefaultMeta(StrictModel):
    """Typed form of ``Column.default_literal`` for database-computed defaults.

    ``Column.default`` says *which* kind of default a column has; for every kind except ``none`` and
    ``literal`` the adapter stores this metadata object (compact, unset keys omitted) in
    ``default_literal``. Conventions per engine:

    * PostgreSQL identity: ``identity`` (``always`` | ``by_default``) + ``sequence`` (``schema.seq``);
    * PostgreSQL serial / ``nextval``: ``sequence``;
    * MySQL ``AUTO_INCREMENT``: ``auto_increment=True``;
    * SQLite ``INTEGER PRIMARY KEY`` rowid alias: ``rowid_alias=True`` and ``autoincrement`` for the
      ``AUTOINCREMENT`` keyword;
    * expression and generated defaults: ``expression`` (opaque SQL text, never evaluated).
    """

    identity: Literal["always", "by_default"] | None = None
    sequence: str | None = Field(default=None, min_length=1, max_length=255)
    auto_increment: bool = False
    rowid_alias: bool = False
    autoincrement: bool = Field(default=False, description="SQLite AUTOINCREMENT keyword on a rowid alias")
    expression: str | None = Field(
        default=None, max_length=4000, description="Opaque SQL text, never evaluated by BugClone"
    )

    def to_literal(self) -> dict[str, Any]:
        """The compact dict stored in ``Column.default_literal``.

        Unset keys are omitted, except that a rowid alias always states ``autoincrement`` (the SQLite
        convention ``{"rowid_alias": true, "autoincrement": <bool>}``).
        """
        out: dict[str, Any] = self.model_dump(mode="json", exclude_defaults=True)
        if self.rowid_alias:
            out["autoincrement"] = self.autoincrement
        return out


class Column(StrictModel):
    name: str
    type: ColumnType
    nullable: bool = True
    default: ColumnDefaultKind = "none"
    default_literal: Any | None = Field(
        default=None,
        description=(
            "The literal value when default='literal'; for sequence, identity, expression and generated "
            "defaults a ColumnDefaultMeta object (see Column.default_meta())"
        ),
    )
    generated: bool = False
    sensitive: bool = False

    def default_meta(self) -> ColumnDefaultMeta | None:
        """Typed view of ``default_literal`` for database-computed defaults, ``None`` otherwise.

        Raises ``ValueError`` when the stored metadata does not have the ``ColumnDefaultMeta`` shape.
        """
        if self.default in ("none", "literal") or self.default_literal is None:
            return None
        if not isinstance(self.default_literal, dict):
            raise ValueError(f"column {self.name!r}: default metadata must be an object")
        return ColumnDefaultMeta.model_validate(self.default_literal)


ForeignKeyOrigin = Literal["declared", "inferred", "hint"]


class ForeignKey(StrictModel):
    """A reference between tables.

    ``origin`` (added in 0.9) records where the reference comes from: ``declared`` by the database
    catalog, ``inferred`` by an adapter heuristic (e.g. MongoDB ``*_id`` fields matched to a collection)
    or given as an explicit user ``hint``. Only declared references are enforced by the database;
    consumers computing row closures and load orders must follow inferred and hinted ones as well.
    """

    name: str
    columns: list[str] = Field(min_length=1)
    ref_table: str
    ref_columns: list[str] = Field(min_length=1)
    deferrable: bool = False
    initially_deferred: bool = False
    on_delete: str = "NO ACTION"
    origin: ForeignKeyOrigin = Field(default="declared", exclude_if=omit_equal("declared"))


class UniqueConstraint(StrictModel):
    name: str
    columns: list[str] = Field(min_length=1)


# ------------------------------------------------------------------------------- predicate DSL
class ColExpr(StrictModel):
    kind: Literal["col"] = "col"
    table: str
    column: str


class LitExpr(StrictModel):
    kind: Literal["lit"] = "lit"
    value: Any


class AggExpr(StrictModel):
    """Aggregate over child rows of ``table`` linked to the scope row via foreign key ``via_fk``."""

    kind: Literal["agg"] = "agg"
    fn: Literal["sum", "count", "min", "max"]
    table: str
    column: str | None = None
    via_fk: str


class ArithExpr(StrictModel):
    kind: Literal["arith"] = "arith"
    op: Literal["add", "sub", "mul"]
    left: Expr
    right: Expr


class LenExpr(StrictModel):
    kind: Literal["len"] = "len"
    arg: Expr


Expr = Annotated[ColExpr | LitExpr | AggExpr | ArithExpr | LenExpr, Field(discriminator="kind")]


class CmpPred(StrictModel):
    kind: Literal["cmp"] = "cmp"
    left: Expr
    op: Literal["eq", "ne", "lt", "le", "gt", "ge"]
    right: Expr


class InPred(StrictModel):
    kind: Literal["in"] = "in"
    expr: Expr
    values: list[Any] = Field(min_length=1, max_length=1000)


class RegexPred(StrictModel):
    kind: Literal["regex"] = "regex"
    expr: Expr
    pattern: str = Field(max_length=128)
    max_length: int = Field(default=256, ge=1, le=4096)


class NullPred(StrictModel):
    kind: Literal["is_null", "not_null"]
    expr: Expr


class UniquePred(StrictModel):
    kind: Literal["unique"] = "unique"
    table: str
    columns: list[str] = Field(min_length=1)


class DateRangePred(StrictModel):
    kind: Literal["date_range"] = "date_range"
    expr: Expr
    min: str | None = None
    max: str | None = None


class TransitionPred(StrictModel):
    kind: Literal["transition"] = "transition"
    table: str
    column: str
    allowed: list[tuple[str, str]]


class BoolPred(StrictModel):
    kind: Literal["and", "or", "not"]
    args: list[Predicate] = Field(min_length=1)


Predicate = Annotated[
    CmpPred | InPred | RegexPred | NullPred | UniquePred | DateRangePred | TransitionPred | BoolPred,
    Field(discriminator="kind"),
]


class ScopedPredicate(StrictModel):
    """A business/failure condition evaluated per row of ``scope_table``.

    ``quantifier='exists'``: at least one scope row satisfies it (failure trigger);
    ``'forall'``: every scope row satisfies it (domain rule). ``negate`` flips it, which is how
    negative-control fixtures are generated (the trigger must NOT hold anywhere).
    """

    id: str = Field(pattern=r"^[a-z0-9][a-z0-9_\-]{0,63}$")
    scope_table: str | None = None
    quantifier: Literal["exists", "forall"] = "exists"
    predicate: Predicate
    negate: bool = False
    description: str | None = None


class CheckConstraint(StrictModel):
    """A CHECK constraint or document validator.

    ``enforced`` (added in 0.9) is ``False`` when the database stores the rule without enforcing it
    (MySQL ``NOT ENFORCED``, MongoDB ``validationLevel: off``). Unenforced checks are kept for the
    record; consumers must not use them to reject or constrain fixtures.
    """

    name: str
    expression: str = Field(description="Opaque SQL text, never evaluated by the engine")
    predicate: Predicate | None = None
    supported: bool = False
    enforced: bool = Field(default=True, exclude_if=omit_equal(True))


class Table(StrictModel):
    name: str = Field(description="Schema-qualified, e.g. public.orders")
    columns: list[Column] = Field(min_length=1)
    primary_key: list[str] = Field(default_factory=list)
    uniques: list[UniqueConstraint] = Field(default_factory=list)
    foreign_keys: list[ForeignKey] = Field(default_factory=list)
    checks: list[CheckConstraint] = Field(default_factory=list)
    row_estimate: int | None = None
    unsupported: list[str] = Field(default_factory=list, description="e.g. 'trigger: audit_trg'")


class UnsupportedObject(StrictModel):
    object: str
    reason: str


class DatasetSchema(StrictModel):
    schema_version: Literal["bugclone.dataset-schema.v1"] = DATASET_SCHEMA
    engine: Literal["postgresql", "mysql", "sqlite", "mongodb"] = "postgresql"
    tables: list[Table]
    unsupported: list[UnsupportedObject] = Field(default_factory=list)

    def schema_hash(self) -> str:
        return content_hash(self)

    def table(self, name: str) -> Table:
        for t in self.tables:
            if t.name == name:
                return t
        raise KeyError(name)


FixtureValue = None | bool | int | str


class Fixture(StrictModel):
    schema_version: Literal["bugclone.fixture.v1"] = FIXTURE_SCHEMA
    tables: dict[str, list[dict[str, FixtureValue]]] = Field(default_factory=dict)

    @field_validator("tables")
    @classmethod
    def _json_scalars(cls, v: dict[str, list[dict[str, Any]]]) -> dict[str, list[dict[str, Any]]]:
        for table, rows in v.items():
            for row in rows:
                for col, val in row.items():
                    if isinstance(val, float):
                        raise ValueError(f"{table}.{col}: floats must be encoded as strings in fixtures")
        return v

    def row_count(self) -> int:
        return sum(len(rows) for rows in self.tables.values())


class RowRef(StrictModel):
    table: str
    key: list[FixtureValue]


class TableTarget(StrictModel):
    table: str
    min_rows: int = Field(default=1, ge=0, le=100_000)


class DatasetSpec(StrictModel):
    dataset_spec_id: str
    run_id: str
    schema_hash: str
    seed: int
    generation_mode: DataMode = DataMode.SYNTHETIC_ONLY
    generator_version: str
    predicates: list[ScopedPredicate] = Field(default_factory=list)
    targets: list[TableTarget] = Field(default_factory=list)
    sensitive_columns: list[str] = Field(default_factory=list, description="table.column entries")
    roots: list[RowRef] = Field(default_factory=list)


class MinimizationCoverage(StrictModel):
    tested_removals: int = 0
    total_removals: int = 0
    one_minimal: bool = False


class CandidateMetrics(StrictModel):
    candidate_hash: str
    parent_hash: str | None = None
    origin: Literal["reference", "reduction", "synthetic", "mutation", "negative_control"]
    row_count: int
    bytes: int
    constraint_state: Literal["ok", "violations", "unsupported"] = "ok"
    oracle_outcome: str | None = None
    accepted: bool = False
    cache_hit: bool = False


class DatasetReport(StrictModel):
    """FR-35: no hiding of unreached reduction or failed checks."""

    data_mode: DataMode = DataMode.SYNTHETIC_ONLY
    baseline_rows: int | None = None
    baseline_bytes: int | None = None
    final_rows: int | None = None
    final_bytes: int | None = None
    synthetic: bool = False
    iterations: int = 0
    cache_hits: int = 0
    coverage: MinimizationCoverage = Field(default_factory=MinimizationCoverage)
    status: Literal["one_minimal", "best_found", "budget_exhausted", "not_run", "unsupported"] = "not_run"
    seed: int | None = None
    generator_version: str | None = None
    reduction_ratio: float | None = None
    unsupported_constraints: list[str] = Field(default_factory=list)
    limitations: list[str] = Field(default_factory=list)
    candidates: list[CandidateMetrics] = Field(default_factory=list)


ArithExpr.model_rebuild()
LenExpr.model_rebuild()
BoolPred.model_rebuild()
CmpPred.model_rebuild()
