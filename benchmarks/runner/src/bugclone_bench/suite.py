# SPDX-License-Identifier: Apache-2.0
"""Benchmark suite definitions (YAML, validated by these models).

A suite file holds *templates*. A template without ``variants`` is one case; a template with
variants expands into one case per variant (``<template id>--<suffix>``). Variants vary the
synthetic data (seed, scale, relocated trigger row, removed trigger), the bound oracle values, the
split or the ground truth, never the scoring code. Ground truth is declared before evaluation
(Master §14.2, §21.10) and validated against the label of each expanded case.
"""

from __future__ import annotations

from enum import StrEnum
from typing import Any, Literal, Self

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

from bugclone_bench.version import BENCH_SUITE_SCHEMA
from bugclone_domain.enums import (
    ArtifactRole,
    CaseCategory,
    DataMode,
    DiscoveryCapability,
    DiscoveryStrategy,
    FindingStatus,
    FixVerdict,
    Verdict,
)
from bugclone_domain.models.common import Budgets
from bugclone_domain.models.discovery import DiscoveryBudget

SLUG = r"^[a-z0-9][a-z0-9\-]{0,95}$"
SUFFIX = r"^[a-z0-9][a-z0-9\-]{0,47}$"
Scalar = str | int | float | bool | None

APPS: tuple[str, ...] = ("demo-order-system", "demo-api", "demo-data-only", "warehouse-crm")


class _Model(BaseModel):
    model_config = ConfigDict(extra="forbid", populate_by_name=True)


# ------------------------------------------------------------------------------ shared enums
class Split(StrEnum):
    CORE = "core"
    HOLDOUT = "holdout"


class Revision(StrEnum):
    BUGGED = "bugged"
    FIXED = "fixed"
    UNAVAILABLE = "unavailable"


class Label(StrEnum):
    """Ground-truth label of a reproduction case."""

    POSITIVE = "positive"  # planted defect, strictly reproducible
    NEGATIVE = "negative"  # decoy: the reported symptom is not reproducible (fixed revision, no trigger, wrong target)
    FLAKY = "flaky"  # nondeterministic: must stay FLAKY / CANDIDATE, never VERIFIED
    INFRA = "infra"  # curated infrastructure failure: never VERIFIED
    UNKNOWN = "unknown"  # not enough information: NEEDS_INPUT / HYPOTHESIS_ONLY


class Category(StrEnum):
    """Master §14.2 categories."""

    RELATIONAL_INTEGRITY = "relational_integrity"
    BUSINESS_INVARIANT = "business_invariant"
    INPUT_EDGE_CASE = "input_edge_case"
    API_FAILURE = "api_failure"
    UI_MULTIMODAL = "ui_multimodal"
    NEGATIVE_CONTROL = "negative_control"
    PRIVACY = "privacy"
    ISOLATION = "isolation"
    FLAKY = "flaky"


STRICT_VERDICT = Verdict.VERIFIED_REPRODUCTION
#: Verdicts that mean "the failure was observed at least once" (reproduction rate numerator).
REPRODUCED_VERDICTS: frozenset[Verdict] = frozenset(
    {Verdict.VERIFIED_REPRODUCTION, Verdict.SYMPTOM_REPRODUCED, Verdict.CANDIDATE, Verdict.FLAKY}
)
FLAKY_ACCEPTED: frozenset[Verdict] = frozenset(
    {Verdict.FLAKY, Verdict.CANDIDATE, Verdict.NO_REPRODUCTION, Verdict.INCONCLUSIVE, Verdict.NOT_EVALUATED}
)
UNKNOWN_ACCEPTED: frozenset[Verdict] = frozenset({Verdict.NEEDS_INPUT, Verdict.HYPOTHESIS_ONLY})


# ------------------------------------------------------------------------------ data variants
class RowFilter(_Model):
    """Rows of ``table`` whose columns equal every value in ``where``."""

    table: str = Field(min_length=1)
    where: dict[str, Scalar] = Field(min_length=1)


class SetValues(RowFilter):
    values: dict[str, Scalar] = Field(min_length=1)


class SwapKey(_Model):
    """Exchange the primary-key values ``a`` and ``b`` of ``table`` (and every FK reference to
    them): relocates the trigger row to another id without changing any other data."""

    table: str = Field(min_length=1)
    column: str = "id"
    a: int
    b: int

    @model_validator(mode="after")
    def _distinct(self) -> Self:
        if self.a == self.b:
            raise ValueError("swap needs two different keys")
        return self


class DatasetVariant(_Model):
    """How the reference dataset of a case is derived from the demo's deterministic generator."""

    seed: int | None = Field(default=None, description="Generator seed; None = the demo's committed seed")
    scale: int = Field(default=1, ge=1, le=50, description="Clone every non-trigger row (scale - 1) times")
    swap: SwapKey | None = None
    drop: list[RowFilter] = Field(default_factory=list, description="Remove rows (and their FK dependents)")
    set: list[SetValues] = Field(default_factory=list, description="Overwrite column values")
    trigger_rows: list[RowFilter] = Field(
        default_factory=list, description="Rows (with their FK dependents) that scaling never clones"
    )
    clone_suffix_columns: list[str] = Field(
        default_factory=list,
        description="Extra '<schema>.<table>.<column>' text columns made unique in clones (keys are automatic)",
    )

    @field_validator("clone_suffix_columns")
    @classmethod
    def _qualified(cls, v: list[str]) -> list[str]:
        for item in v:
            if item.count(".") != 2:
                raise ValueError("clone_suffix_columns entries are '<schema>.<table>.<column>'")
        return v

    def merged(self, override: DatasetVariant | None) -> DatasetVariant:
        if override is None:
            return self
        data = self.model_dump()
        data.update(override.model_dump(exclude_unset=True))
        return DatasetVariant.model_validate(data)


# ------------------------------------------------------------------------------ case pieces
class EvidenceFile(_Model):
    """Public evidence attached to the case (suite-relative path). ``{{CANARY}}`` placeholders are
    replaced by a deterministic synthetic canary when ``seed_canary`` is set (privacy cases)."""

    path: str = Field(min_length=1)
    role: ArtifactRole
    media_type: str | None = None
    seed_canary: bool = False


class CaseReport(_Model):
    """What the (fictional) reporter submits: title, predicates, evidence."""

    title: str = Field(min_length=1, max_length=300)
    description: str | None = Field(default=None, max_length=20_000)
    case_category: CaseCategory = CaseCategory.UI_API_DATA
    expected: str | None = Field(default=None, max_length=2000)
    observed: str | None = Field(default=None, max_length=2000)
    evidence: list[EvidenceFile] = Field(default_factory=list)


class PlanSpec(_Model):
    """``approved_oracle`` submits the referenced oracle as a reviewed plan (one human review turn);
    ``analyze`` lets the product's planner derive the plan from the report and evidence."""

    mode: Literal["approved_oracle", "analyze"] = "approved_oracle"
    oracle: str | None = Field(default=None, description="Repository-relative OracleSpec YAML")
    bind: dict[str, Scalar] = Field(
        default_factory=dict, description="Values bound into oracle variables and SQL parameters"
    )
    data_mode: DataMode = DataMode.SYNTHETIC_ONLY
    budgets: Budgets | None = None
    trigger_hint: bool = Field(
        default=True,
        description=(
            "Carry the demo's trigger predicates in the plan's fixture strategy. Data decoys set it to false: "
            "their plan author has only the reference data, so a correct product cannot synthesize another trigger"
        ),
    )

    @model_validator(mode="after")
    def _oracle_needed(self) -> Self:
        if self.mode == "approved_oracle" and not self.oracle:
            raise ValueError("approved_oracle plans need an oracle file")
        return self

    def merged(
        self, bind: dict[str, Scalar] | None, data_mode: DataMode | None, budgets: Budgets | None = None
    ) -> PlanSpec:
        update: dict[str, Any] = {}
        if bind:
            update["bind"] = {**self.bind, **bind}
        if data_mode is not None:
            update["data_mode"] = data_mode
        if budgets is not None:
            update["budgets"] = budgets
        return self.model_copy(update=update) if update else self


class RowBounds(_Model):
    min: int = Field(ge=0)
    max: int = Field(ge=0)

    @model_validator(mode="after")
    def _ordered(self) -> Self:
        if self.max < self.min:
            raise ValueError("max must be >= min")
        return self

    def contains(self, value: int) -> bool:
        return self.min <= value <= self.max


class SignatureTruth(_Model):
    """Labelled failure signature: every declared field must match the observed signature;
    list fields must be subsets of the observed lists."""

    operation_id: str | None = None
    failed_check_ids: list[str] = Field(default_factory=list)
    stable_markers: list[str] = Field(default_factory=list)
    http_status: int | None = None
    error_code: str | None = None


class GroundTruth(_Model):
    expected_verdicts: list[Verdict] = Field(min_length=1)
    signature: SignatureTruth | None = None
    minimal_rows: RowBounds | None = None
    fix_verdict: FixVerdict | None = None
    notes: str = ""


class CaseFlags(_Model):
    eligible: bool = Field(default=True, description="Positive case in the predeclared eligible list (VRR)")
    data_dependent: bool = Field(default=False, description="Data-dependent feasible case (synthetic share)")
    small_trigger_set: bool = Field(default=False, description="Known small trigger set (reduction gate)")
    curated_demo: bool = Field(default=False, description="Curated demo case (100% fresh replay target)")
    replay: bool = Field(default=True, description="Attempt a fresh capsule replay when VERIFIED")
    fix_verification: bool = Field(default=False, description="Verify the known fix when VERIFIED")


# ------------------------------------------------------------------------------ templates / cases
class CaseVariant(_Model):
    suffix: str = Field(pattern=SUFFIX)
    description: str = ""
    split: Split | None = None
    label: Label | None = None
    category: Category | None = None
    revision: Revision | None = None
    dataset: DatasetVariant | None = None
    bind: dict[str, Scalar] | None = None
    data_mode: DataMode | None = None
    budgets: Budgets | None = None
    truth: GroundTruth | None = None
    flags: CaseFlags | None = None
    title: str | None = Field(default=None, max_length=300)
    observed: str | None = Field(default=None, max_length=2000)
    evidence: list[EvidenceFile] | None = Field(default=None, description="Replaces the template's evidence")


class CaseTemplate(_Model):
    id: str = Field(pattern=SLUG)
    app: str
    category: Category
    label: Label
    split: Split = Split.CORE
    revision: Revision = Revision.BUGGED
    report: CaseReport
    plan: PlanSpec
    dataset: DatasetVariant = Field(default_factory=DatasetVariant)
    truth: GroundTruth
    flags: CaseFlags = Field(default_factory=CaseFlags)
    variants: list[CaseVariant] = Field(default_factory=list)

    @field_validator("app")
    @classmethod
    def _known_app(cls, v: str) -> str:
        if v not in APPS:
            raise ValueError(f"unknown demo app {v!r}")
        return v

    @model_validator(mode="after")
    def _unique_suffixes(self) -> Self:
        suffixes = [v.suffix for v in self.variants]
        if len(suffixes) != len(set(suffixes)):
            raise ValueError(f"duplicate variant suffix in {self.id}")
        return self

    def expand(self) -> list[BenchCase]:
        if not self.variants:
            return [self._case(None)]
        return [self._case(v) for v in self.variants]

    def _case(self, variant: CaseVariant | None) -> BenchCase:
        report = self.report
        if variant is not None:
            update: dict[str, Any] = {
                k: v for k, v in {"title": variant.title, "observed": variant.observed}.items() if v
            }
            if variant.evidence is not None:
                update["evidence"] = list(variant.evidence)
            if update:
                report = report.model_copy(update=update)
        return BenchCase(
            id=self.id if variant is None else f"{self.id}--{variant.suffix}",
            template_id=self.id,
            variant=None if variant is None else variant.suffix,
            variant_description="" if variant is None else variant.description,
            app=self.app,
            category=(variant.category if variant and variant.category else self.category),
            label=(variant.label if variant and variant.label else self.label),
            split=(variant.split if variant and variant.split else self.split),
            revision=(variant.revision if variant and variant.revision else self.revision),
            report=report,
            plan=self.plan.merged(
                variant.bind if variant else None,
                variant.data_mode if variant else None,
                variant.budgets if variant else None,
            ),
            dataset=self.dataset.merged(variant.dataset if variant else None),
            truth=(variant.truth if variant and variant.truth else self.truth),
            flags=(variant.flags if variant and variant.flags else self.flags),
        )


class BenchCase(_Model):
    """One fully resolved reproduction case."""

    id: str = Field(pattern=r"^[a-z0-9][a-z0-9\-]{0,150}$")
    template_id: str
    variant: str | None = None
    variant_description: str = ""
    app: str
    category: Category
    label: Label
    split: Split
    revision: Revision
    report: CaseReport
    plan: PlanSpec
    dataset: DatasetVariant
    truth: GroundTruth
    flags: CaseFlags

    @model_validator(mode="after")
    def _truth_matches_label(self) -> Self:
        expected = set(self.truth.expected_verdicts)
        if self.label == Label.POSITIVE:
            if not expected & {Verdict.VERIFIED_REPRODUCTION, Verdict.SYMPTOM_REPRODUCED}:
                raise ValueError(f"{self.id}: a positive case must expect a reproduction verdict")
        elif STRICT_VERDICT in expected:
            raise ValueError(f"{self.id}: a {self.label.value} case can never expect VERIFIED_REPRODUCTION")
        if self.label == Label.FLAKY and not expected <= FLAKY_ACCEPTED:
            raise ValueError(f"{self.id}: flaky cases may only expect {sorted(v.value for v in FLAKY_ACCEPTED)}")
        if self.label == Label.UNKNOWN and not expected <= UNKNOWN_ACCEPTED:
            raise ValueError(f"{self.id}: unknown cases may only expect NEEDS_INPUT / HYPOTHESIS_ONLY")
        if self.label != Label.POSITIVE and (self.flags.fix_verification or self.truth.fix_verdict):
            raise ValueError(f"{self.id}: fix verification only applies to positive cases")
        if self.truth.minimal_rows is not None and self.label != Label.POSITIVE:
            raise ValueError(f"{self.id}: minimal dataset bounds only apply to positive cases")
        return self

    @property
    def is_positive(self) -> bool:
        return self.label == Label.POSITIVE

    @property
    def is_strict_negative(self) -> bool:
        """Every non-positive case: a VERIFIED verdict on it is a false VERIFIED."""
        return self.label != Label.POSITIVE

    @property
    def uses_reference_dataset(self) -> bool:
        return self.plan.data_mode == DataMode.APPROVED_REFERENCE_REDUCTION


class ReproductionSuite(_Model):
    schema_version: Literal["bugclone.bench-suite.v1"] = BENCH_SUITE_SCHEMA
    suite_id: str = Field(pattern=SLUG)
    kind: Literal["reproduction"] = "reproduction"
    version: str = Field(pattern=r"^\d+\.\d+\.\d+$")
    title: str
    description: str = ""
    dataset_license: str = Field(min_length=1)
    locked: bool = True
    holdout_policy: str = Field(min_length=1)
    cases: list[CaseTemplate] = Field(min_length=1)

    @model_validator(mode="after")
    def _unique_ids(self) -> Self:
        ids = [c.id for c in self.expand()]
        dupes = sorted({i for i in ids if ids.count(i) > 1})
        if dupes:
            raise ValueError(f"duplicate case ids: {', '.join(dupes)}")
        return self

    def expand(self) -> list[BenchCase]:
        return [case for template in self.cases for case in template.expand()]


# ------------------------------------------------------------------------------ discovery
class DiscoveryLabel(StrEnum):
    POSITIVE = "positive"  # at least one planted, eligible defect is discoverable
    CLEAN = "clean"  # fixed revision: no planted defect
    EXPECTED = "expected"  # only expected behaviour (e.g. an authorized 403)
    AMBIGUOUS = "ambiguous"  # unapproved / AI-proposed rule or missing control
    INFRA = "infra"  # unsupported capability or unavailable target
    FLAKY = "flaky"  # nondeterministic signal


DefectClass = Literal[
    "ui_form_validation",
    "data_invariant",
    "state_transition",
    "retry_idempotency",
    "concurrency",
    "differential_contract",
    "api_error",
]


class DefectSpec(_Model):
    """A planted defect (fictional demo app) with the invariants that identify it."""

    id: str = Field(pattern=SLUG)
    app: str
    defect_class: DefectClass
    description: str = Field(min_length=1)
    invariant_ids: list[str] = Field(min_length=1)
    fixed_by: str | None = Field(default=None, description="Repository-relative patch fixing the defect")


class ScenarioSpec(_Model):
    strategies: list[DiscoveryStrategy] = Field(min_length=1)
    seed: int = 0
    budget: DiscoveryBudget = Field(default_factory=DiscoveryBudget)
    allowed_capabilities: list[DiscoveryCapability] = Field(default_factory=lambda: [DiscoveryCapability.REST_CONTRACT])
    actor_profiles: list[str] = Field(default_factory=list)
    allowed_operations: list[str] = Field(default_factory=list)
    allowed_routes: list[str] = Field(default_factory=list)


class ScenarioTruth(_Model):
    planted_defects: list[str] = Field(default_factory=list, description="Eligible defect ids (recall)")
    expected_statuses: list[FindingStatus] = Field(
        default_factory=list, description="Statuses a correct campaign may report (informational)"
    )
    notes: str = ""


class ScenarioVariant(_Model):
    suffix: str = Field(pattern=SUFFIX)
    description: str = ""
    split: Split | None = None
    seed: int | None = None
    strategies: list[DiscoveryStrategy] | None = None
    budget: DiscoveryBudget | None = None
    arm: str | None = None
    ai_assisted: bool | None = None


class ScenarioTemplate(_Model):
    id: str = Field(pattern=SLUG)
    app: str
    revision: Revision = Revision.BUGGED
    label: DiscoveryLabel
    split: Split = Split.CORE
    description: str = ""
    invariants: list[str] = Field(default_factory=list, description="'<file>#<invariant_id>' references")
    spec: ScenarioSpec
    truth: ScenarioTruth = Field(default_factory=ScenarioTruth)
    group: str | None = Field(default=None, description="Scenarios compared at identical budget")
    arm: str | None = Field(default=None, description="Arm within the group, e.g. bfs, model-based, ai-on")
    ai_assisted: bool = False
    variants: list[ScenarioVariant] = Field(default_factory=list)

    @field_validator("app")
    @classmethod
    def _known_app(cls, v: str) -> str:
        if v not in APPS:
            raise ValueError(f"unknown demo app {v!r}")
        return v

    def expand(self) -> list[DiscoveryScenario]:
        if not self.variants:
            return [self._scenario(None)]
        return [self._scenario(v) for v in self.variants]

    def _scenario(self, variant: ScenarioVariant | None) -> DiscoveryScenario:
        spec = self.spec
        if variant is not None:
            update: dict[str, Any] = {}
            if variant.seed is not None:
                update["seed"] = variant.seed
            if variant.strategies is not None:
                update["strategies"] = variant.strategies
            if variant.budget is not None:
                update["budget"] = variant.budget
            spec = spec.model_copy(update=update)
        return DiscoveryScenario(
            id=self.id if variant is None else f"{self.id}--{variant.suffix}",
            template_id=self.id,
            variant=None if variant is None else variant.suffix,
            app=self.app,
            revision=self.revision,
            label=self.label,
            split=variant.split if variant and variant.split else self.split,
            description=self.description,
            invariants=list(self.invariants),
            spec=spec,
            truth=self.truth,
            group=self.group,
            arm=variant.arm if variant and variant.arm else self.arm,
            ai_assisted=variant.ai_assisted if variant and variant.ai_assisted is not None else self.ai_assisted,
        )


class DiscoveryScenario(_Model):
    id: str = Field(pattern=r"^[a-z0-9][a-z0-9\-]{0,150}$")
    template_id: str
    variant: str | None = None
    app: str
    revision: Revision
    label: DiscoveryLabel
    split: Split
    description: str = ""
    invariants: list[str]
    spec: ScenarioSpec
    truth: ScenarioTruth
    group: str | None = None
    arm: str | None = None
    ai_assisted: bool = False

    @model_validator(mode="after")
    def _truth_matches_label(self) -> Self:
        if self.label == DiscoveryLabel.POSITIVE and not self.truth.planted_defects:
            raise ValueError(f"{self.id}: a positive scenario declares at least one planted defect")
        if self.label != DiscoveryLabel.POSITIVE and self.truth.planted_defects:
            raise ValueError(f"{self.id}: only positive scenarios declare planted defects")
        if FindingStatus.VERIFIED_DEFECT in self.truth.expected_statuses and self.label != DiscoveryLabel.POSITIVE:
            raise ValueError(f"{self.id}: negative scenarios never expect VERIFIED_DEFECT")
        if self.ai_assisted and DiscoveryStrategy.AI_GUIDED not in self.spec.strategies:
            raise ValueError(f"{self.id}: ai_assisted scenarios must enable the ai_guided strategy")
        if not self.ai_assisted and DiscoveryStrategy.AI_GUIDED in self.spec.strategies:
            raise ValueError(f"{self.id}: the ai_guided strategy requires ai_assisted: true")
        return self

    @property
    def is_positive(self) -> bool:
        return self.label == DiscoveryLabel.POSITIVE


class DiscoverySuite(_Model):
    schema_version: Literal["bugclone.bench-suite.v1"] = BENCH_SUITE_SCHEMA
    suite_id: str = Field(pattern=SLUG)
    kind: Literal["discovery"] = "discovery"
    version: str = Field(pattern=r"^\d+\.\d+\.\d+$")
    title: str
    description: str = ""
    dataset_license: str = Field(min_length=1)
    locked: bool = True
    holdout_policy: str = Field(min_length=1)
    defects: list[DefectSpec] = Field(min_length=1)
    scenarios: list[ScenarioTemplate] = Field(min_length=1)

    @model_validator(mode="after")
    def _consistent(self) -> Self:
        ids = [s.id for s in self.expand()]
        dupes = sorted({i for i in ids if ids.count(i) > 1})
        if dupes:
            raise ValueError(f"duplicate scenario ids: {', '.join(dupes)}")
        defect_ids = {d.id for d in self.defects}
        if len(defect_ids) != len(self.defects):
            raise ValueError("duplicate defect ids")
        by_id = {d.id: d for d in self.defects}
        for scenario in self.expand():
            for defect in scenario.truth.planted_defects:
                if defect not in by_id:
                    raise ValueError(f"{scenario.id}: unknown planted defect {defect!r}")
                if by_id[defect].app != scenario.app:
                    raise ValueError(f"{scenario.id}: defect {defect!r} belongs to {by_id[defect].app}")
        return self

    def expand(self) -> list[DiscoveryScenario]:
        return [s for template in self.scenarios for s in template.expand()]

    def defect(self, defect_id: str) -> DefectSpec:
        for d in self.defects:
            if d.id == defect_id:
                return d
        raise KeyError(defect_id)


Suite = ReproductionSuite | DiscoverySuite
