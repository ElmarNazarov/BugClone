# SPDX-License-Identifier: Apache-2.0
"""Python <-> Rust engine JSONL protocol (§15.2).

Transport: the ``bugclone-engine`` binary reads one JSON request per line on stdin and writes one
JSON response per line on stdout (``serve`` mode), or handles a single request (``once`` mode).
No shell, no filesystem or DB access inside the engine. Search state is fully serializable, so a
crashed worker resumes from ``ReduceState`` + seed.
"""

from __future__ import annotations

from typing import Any, Literal

from pydantic import Field

from bugclone_domain.enums import EngineErrorCode
from bugclone_domain.models.common import StrictModel
from bugclone_domain.models.dataset import (
    ConstraintViolationKind,
    DatasetSchema,
    Fixture,
    FixtureValue,
    RowRef,
    ScopedPredicate,
    TableTarget,
)
from bugclone_domain.version import ENGINE_PROTOCOL

EngineOperation = Literal[
    "engine.info",
    "graph.validate",
    "graph.scc",
    "graph.closure",
    "reduce.next_candidate",
    "candidate.generate",
    "candidate.score",
]


class EngineRequest(StrictModel):
    request_id: str
    protocol_version: Literal["bugclone.engine.v1"] = ENGINE_PROTOCOL
    operation: EngineOperation
    input: dict[str, Any] = Field(default_factory=dict)


class EngineError(StrictModel):
    code: EngineErrorCode
    message: str
    details: dict[str, Any] = Field(default_factory=dict)


class EngineResponse(StrictModel):
    request_id: str
    ok: bool
    result: dict[str, Any] | None = None
    error: EngineError | None = None
    engine_version: str


# ------------------------------------------------------------------------------ engine.info
class EngineInfoResult(StrictModel):
    engine_version: str
    protocol_version: str
    operations: list[str]
    generator_version: str


# ------------------------------------------------------------------------------ graph.*
class ConstraintViolation(StrictModel):
    kind: ConstraintViolationKind
    table: str
    row_key: list[FixtureValue] | None = None
    constraint: str | None = None
    detail: str = ""


class GraphValidateInput(StrictModel):
    db_schema: DatasetSchema = Field(alias="schema")
    fixture: Fixture


class GraphValidateResult(StrictModel):
    valid: bool
    violations: list[ConstraintViolation] = Field(default_factory=list)
    load_order: list[list[str]] = Field(default_factory=list, description="SCC groups in dependency order")
    deferred_groups: list[list[str]] = Field(default_factory=list)
    unsupported: list[str] = Field(default_factory=list)


class CycleInfo(StrictModel):
    tables: list[str]
    deferrable: bool
    loadable: bool


class GraphSccInput(StrictModel):
    db_schema: DatasetSchema = Field(alias="schema")


class GraphSccResult(StrictModel):
    components: list[list[str]]
    order: list[int]
    cycles: list[CycleInfo] = Field(default_factory=list)


class GraphClosureInput(StrictModel):
    db_schema: DatasetSchema = Field(alias="schema")
    fixture: Fixture
    roots: list[RowRef]
    include_children_via: list[str] = Field(default_factory=list, description="FK names whose child rows to keep")


class GraphClosureResult(StrictModel):
    rows: list[RowRef]
    fixture: Fixture
    row_count: int


# ------------------------------------------------------------------------------ reduce.next_candidate
class ReduceLastResult(StrictModel):
    candidate_hash: str
    outcome: Literal["matched", "not_matched", "invalid", "infra"]


class CandidateProposal(StrictModel):
    candidate_hash: str
    fixture: Fixture
    row_count: int
    bytes: int
    removed: list[RowRef] = Field(default_factory=list)


class BestCandidate(StrictModel):
    candidate_hash: str
    fixture: Fixture
    row_count: int
    bytes: int


class ReduceCoverage(StrictModel):
    tested_removals: int = 0
    total_removals: int = 0


class ReduceNextInput(StrictModel):
    db_schema: DatasetSchema = Field(alias="schema")
    reference_fixture: Fixture
    roots: list[RowRef] = Field(default_factory=list, description="Rows that must always be retained")
    state: dict[str, Any] | None = Field(default=None, description="Opaque ReduceState from the previous call")
    last_result: ReduceLastResult | None = None
    seed: int = 0
    max_evaluations: int = Field(default=100, ge=1)


class ReduceNextResult(StrictModel):
    state: dict[str, Any]
    candidate: CandidateProposal | None = None
    done: bool
    status: Literal["searching", "one_minimal", "budget_exhausted"]
    best: BestCandidate
    coverage: ReduceCoverage
    evaluations: int = 0
    cache_hits: int = 0


# ------------------------------------------------------------------------------ candidate.*
class CandidateGenerateInput(StrictModel):
    db_schema: DatasetSchema = Field(alias="schema")
    predicates: list[ScopedPredicate] = Field(default_factory=list)
    targets: list[TableTarget] = Field(default_factory=list)
    seed: int = 0
    strategy: Literal["targeted", "mutation", "negative_control"] = "targeted"
    base_fixture: Fixture | None = None
    mutation_index: int = Field(default=0, ge=0)
    sensitive_columns: list[str] = Field(default_factory=list)
    forbidden_values: list[str] = Field(default_factory=list, description="Exact values that must not appear")
    max_rows: int = Field(default=1000, ge=1, le=1_000_000)


class GenerationProvenance(StrictModel):
    seed: int
    generator_version: str
    strategy: str
    mutation_index: int = 0


class CandidateGenerateResult(StrictModel):
    fixture: Fixture
    candidate_hash: str
    row_count: int
    bytes: int
    satisfied: list[str] = Field(default_factory=list)
    unsatisfied: list[str] = Field(default_factory=list)
    violations: list[ConstraintViolation] = Field(default_factory=list)
    provenance: GenerationProvenance


class ScoreItem(StrictModel):
    candidate_hash: str
    matched: bool
    constraints_ok: bool
    safety_ok: bool
    rows: int
    bytes: int


class CandidateScoreInput(StrictModel):
    candidates: list[ScoreItem]


class CandidateScoreResult(StrictModel):
    ranking: list[str]
    best: str | None = None
