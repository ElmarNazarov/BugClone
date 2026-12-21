# SPDX-License-Identifier: Apache-2.0
"""Everything a backend needs to run one case or scenario, prepared deterministically from the suite.

Nothing here talks to BugClone: oracles are loaded and bound, reference datasets are materialized,
evidence files are read (with deterministic synthetic canaries substituted) and invariants are
resolved. Backends only submit these inputs through the public API.
"""

from __future__ import annotations

import hashlib
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from bugclone_bench.loader import bind_oracle, load_invariant, load_oracle
from bugclone_bench.materialize import MaterializedDataset, load_generator, materialize
from bugclone_bench.paths import resolve_within
from bugclone_bench.suite import BenchCase, DefectSpec, DiscoveryScenario, DiscoverySuite
from bugclone_domain.enums import ArtifactRole
from bugclone_domain.models.discovery import InvariantSpec
from bugclone_domain.models.oracle import OracleSpec
from bugclone_privacy import CANARY_PREFIX

CANARY_PLACEHOLDER = "{{CANARY}}"


def canary_for(seed: int, case_id: str, index: int = 0) -> str:
    """Deterministic synthetic canary (``bcx_canary_<32 hex>``, the privacy package's format)."""
    digest = hashlib.sha256(f"bugclone-bench:{seed}:{case_id}:{index}".encode()).hexdigest()
    return CANARY_PREFIX + digest[:32]


def idempotency_key(run_label: str, seed: int, *parts: str) -> str:
    """Stable per (run, seed, case, step) so retried requests never create duplicates."""
    raw = ":".join(("bench", run_label, str(seed), *parts))
    return "bench-" + hashlib.sha256(raw.encode()).hexdigest()[:40]


@dataclass(frozen=True)
class EvidenceInput:
    filename: str
    role: ArtifactRole
    media_type: str | None
    data: bytes
    canary: str | None = None


@dataclass(frozen=True)
class CaseInput:
    case: BenchCase
    suite_id: str
    oracle: OracleSpec | None
    predicates: list[dict[str, Any]]
    root_tables: list[str]
    evidence: list[EvidenceInput]
    reference: MaterializedDataset | None
    run_label: str
    seed: int

    @property
    def canaries(self) -> list[str]:
        return [e.canary for e in self.evidence if e.canary]

    def key(self, *parts: str) -> str:
        return idempotency_key(self.run_label, self.seed, self.case.id, *parts)


@dataclass(frozen=True)
class ScenarioInput:
    scenario: DiscoveryScenario
    suite_id: str
    invariants: list[InvariantSpec]
    planted: list[DefectSpec]
    run_label: str
    seed: int
    defect_classes: dict[str, str] = field(default_factory=dict)

    def key(self, *parts: str) -> str:
        return idempotency_key(self.run_label, self.seed, self.scenario.id, *parts)


def trigger_hint(app: str) -> tuple[list[dict[str, Any]], list[str]]:
    """The demo's trigger predicates and their scope tables (relocation-agnostic by construction)."""
    predicates: list[dict[str, Any]] = list(load_generator(app).trigger_predicates())
    tables = sorted({str(p["scope_table"]) for p in predicates if p.get("scope_table")})
    return predicates, tables


def read_evidence(case: BenchCase, suite_dir: Path, seed: int) -> list[EvidenceInput]:
    items: list[EvidenceInput] = []
    for index, evidence in enumerate(case.report.evidence):
        path = resolve_within(suite_dir, evidence.path)
        data = path.read_bytes()
        canary: str | None = None
        if evidence.seed_canary:
            canary = canary_for(seed, case.id, index)
            text = data.decode("utf-8")
            if CANARY_PLACEHOLDER not in text:
                raise ValueError(f"{case.id}: evidence {evidence.path} has no {CANARY_PLACEHOLDER} placeholder")
            data = text.replace(CANARY_PLACEHOLDER, canary).encode("utf-8")
        items.append(
            EvidenceInput(
                filename=Path(evidence.path).name,
                role=evidence.role,
                media_type=evidence.media_type,
                data=data,
                canary=canary,
            )
        )
    return items


def build_case_input(case: BenchCase, *, suite_id: str, suite_dir: Path, run_label: str, seed: int) -> CaseInput:
    oracle: OracleSpec | None = None
    if case.plan.oracle:
        oracle = bind_oracle(load_oracle(case.plan.oracle), dict(case.plan.bind))
    predicates: list[dict[str, Any]] = []
    tables: list[str] = []
    if case.plan.trigger_hint and case.plan.mode == "approved_oracle":
        predicates, tables = trigger_hint(case.app)
    reference = materialize(case.app, case.dataset) if case.uses_reference_dataset else None
    return CaseInput(
        case=case,
        suite_id=suite_id,
        oracle=oracle,
        predicates=predicates,
        root_tables=tables,
        evidence=read_evidence(case, suite_dir, seed),
        reference=reference,
        run_label=run_label,
        seed=seed,
    )


def build_scenario_input(
    scenario: DiscoveryScenario, suite: DiscoverySuite, *, suite_dir: Path, run_label: str, seed: int
) -> ScenarioInput:
    planted = [suite.defect(d) for d in scenario.truth.planted_defects]
    return ScenarioInput(
        scenario=scenario,
        suite_id=suite.suite_id,
        invariants=[load_invariant(ref, suite_dir) for ref in scenario.invariants],
        planted=planted,
        run_label=run_label,
        seed=seed,
        defect_classes={d.id: d.defect_class for d in planted},
    )
