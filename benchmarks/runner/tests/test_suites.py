# SPDX-License-Identifier: Apache-2.0
"""Every committed suite validates, meets its corpus size, and its datasets carry (or lack) the trigger
exactly as the ground truth says. Trigger presence is checked with an independent test-side evaluator
of the demo generators' trigger predicates."""

from __future__ import annotations

import re
from collections import defaultdict
from functools import cache
from typing import Any

import pytest

from bugclone_bench.gates import CORE_CORPUS, DISCOVERY_CORPUS, FULL_CORPUS
from bugclone_bench.inputs import CANARY_PLACEHOLDER
from bugclone_bench.loader import LoadedSuite, check_suite, load_all_suites, load_invariant, load_oracle
from bugclone_bench.materialize import MaterializedDataset, materialize
from bugclone_bench.paths import resolve_repo_path, resolve_within
from bugclone_bench.suite import (
    BenchCase,
    DatasetVariant,
    DiscoveryLabel,
    DiscoverySuite,
    Label,
    ReproductionSuite,
    Split,
)
from bugclone_domain.enums import DataMode, DiscoveryCapability, FindingKind, FindingStatus
from bugclone_domain.models.oracle import OracleSpec
from bugclone_privacy import scan_text

ABSENT = {
    "order-trigger-removed",
    "order-wrong-state",
    "invoice-trigger-removed",
    "revenue-trigger-removed",
    "warehouse-allocation-trigger-removed",
}
MISATTRIBUTED = {"order-misattributed", "invoice-misattributed"}
SECRET_KINDS = {
    FindingKind.API_KEY,
    FindingKind.PASSWORD,
    FindingKind.TOKEN,
    FindingKind.PRIVATE_KEY,
    FindingKind.CONNECTION_STRING,
    FindingKind.COOKIE,
    FindingKind.AUTH_HEADER,
    FindingKind.CARD_NUMBER,
    FindingKind.CANARY,
}


def trigger_id(template_id: str) -> str:
    if template_id.startswith(("warehouse-duplicate", "warehouse-event")):
        return "pending-shipment-event-trigger"
    if template_id.startswith("warehouse"):
        return "allocation-overcommit-trigger"
    if template_id.startswith("invoice"):
        return "null-discount-trigger"
    if template_id.startswith("revenue"):
        return "split-payment-trigger"
    return "overshipment-trigger"


class Evaluator:
    """Minimal evaluator of the trigger-predicate AST used by the demo generators."""

    def __init__(self, dataset: MaterializedDataset) -> None:
        self.tables = dataset.tables
        self.fks: dict[str, dict[str, Any]] = {}
        for table in dataset.schema["tables"]:
            for fk in table.get("foreign_keys", []):
                self.fks[fk["name"]] = {**fk, "table": table["name"]}
        self._children: dict[str, dict[tuple[Any, ...], list[dict[str, Any]]]] = {}

    def children(self, fk_name: str, parent: dict[str, Any]) -> list[dict[str, Any]]:
        fk = self.fks[fk_name]
        if fk_name not in self._children:
            index: dict[tuple[Any, ...], list[dict[str, Any]]] = defaultdict(list)
            for row in self.tables.get(fk["table"], []):
                index[tuple(row[c] for c in fk["columns"])].append(row)
            self._children[fk_name] = index
        return self._children[fk_name].get(tuple(parent[c] for c in fk["ref_columns"]), [])

    def value(self, expr: dict[str, Any], row: dict[str, Any]) -> Any:
        kind = expr["kind"]
        if kind == "col":
            return row[expr["column"]]
        if kind == "lit":
            return expr["value"]
        if kind == "arith":
            left, right = self.value(expr["left"], row), self.value(expr["right"], row)
            if left is None or right is None:
                return None
            return left - right if expr["op"] == "sub" else left + right
        if kind == "agg":
            rows = self.children(expr["via_fk"], row)
            if expr["fn"] == "count":
                return len(rows)
            values = [r[expr["column"]] for r in rows if r[expr["column"]] is not None]
            return sum(values) if values else None
        raise AssertionError(f"unsupported expression {kind}")

    def holds(self, pred: dict[str, Any], row: dict[str, Any]) -> bool:
        kind = pred["kind"]
        if kind == "and":
            return all(self.holds(p, row) for p in pred["args"])
        if kind == "or":
            return any(self.holds(p, row) for p in pred["args"])
        if kind == "not":
            return not self.holds(pred["arg"], row)
        if kind == "is_null":
            return self.value(pred["expr"], row) is None
        if kind == "cmp":
            left, right = self.value(pred["left"], row), self.value(pred["right"], row)
            if left is None or right is None:
                return False
            return {
                "eq": left == right,
                "ne": left != right,
                "lt": left < right,
                "le": left <= right,
                "gt": left > right,
                "ge": left >= right,
            }[pred["op"]]
        raise AssertionError(f"unsupported predicate {kind}")

    def matches(self, trigger: dict[str, Any]) -> list[dict[str, Any]]:
        rows = self.tables.get(trigger["scope_table"], [])
        out = [r for r in rows if self.holds(trigger["predicate"], r) != bool(trigger.get("negate"))]
        return out


@cache
def _dataset(app: str, variant_json: str) -> MaterializedDataset:
    return materialize(app, DatasetVariant.model_validate_json(variant_json))


def dataset_of(case: BenchCase) -> MaterializedDataset:
    return _dataset(case.app, case.dataset.model_dump_json())


def repro_cases() -> list[BenchCase]:
    out: list[BenchCase] = []
    for loaded in load_all_suites():
        if isinstance(loaded.suite, ReproductionSuite):
            out.extend(loaded.suite.expand())
    return out


REFERENCE_CASES = [c for c in repro_cases() if c.uses_reference_dataset]


@pytest.mark.req("FP-29", "BD-22")
def test_every_committed_suite_validates() -> None:
    suites = load_all_suites()
    assert {s.suite_id for s in suites} == {"bugclone-bench", "discovery-bench"}
    for loaded in suites:
        check = check_suite(loaded)
        assert check.ok, f"{loaded.suite_id}: {check.issues}"


@pytest.mark.req("FP-29", "FT-25")
def test_reproduction_corpus_meets_core_and_full_sizes(repro_suite: LoadedSuite) -> None:
    assert isinstance(repro_suite.suite, ReproductionSuite)
    cases = repro_suite.suite.expand()
    ids = [c.id for c in cases]
    assert len(ids) == len(set(ids)), "case ids are unique"
    positive = [c for c in cases if c.label == Label.POSITIVE]
    negative = [c for c in cases if c.label != Label.POSITIVE]
    holdout = [c for c in cases if c.split == Split.HOLDOUT]
    for corpus in (CORE_CORPUS, FULL_CORPUS):
        assert len(cases) >= corpus.total and len(positive) >= corpus.positive
        assert len(negative) >= corpus.negative and len(holdout) >= corpus.holdout
    labels = {c.label for c in cases}
    assert labels == {Label.POSITIVE, Label.NEGATIVE, Label.FLAKY, Label.INFRA, Label.UNKNOWN}
    assert {c.app for c in cases} == {"demo-order-system", "demo-api", "demo-data-only", "warehouse-crm"}
    # Positive holdout for the §19.7 VRR gate, synthetic-only and reference-reduction positives.
    assert sum(1 for c in positive if c.split == Split.HOLDOUT) >= 20
    assert any(c.plan.data_mode == DataMode.SYNTHETIC_ONLY for c in positive)
    assert any(c.plan.data_mode == DataMode.APPROVED_REFERENCE_REDUCTION for c in positive)


@pytest.mark.req("BD-22", "DT-18")
def test_discovery_corpus_meets_size_and_ground_truth_rules(discovery_suite: LoadedSuite) -> None:
    suite = discovery_suite.suite
    assert isinstance(suite, DiscoverySuite)
    scenarios = suite.expand()
    positive = [s for s in scenarios if s.label == DiscoveryLabel.POSITIVE]
    negative = [s for s in scenarios if s.label != DiscoveryLabel.POSITIVE]
    holdout = [s for s in scenarios if s.split == Split.HOLDOUT]
    assert len(scenarios) >= DISCOVERY_CORPUS.total and len(positive) >= DISCOVERY_CORPUS.positive
    assert len(negative) >= DISCOVERY_CORPUS.negative and len(holdout) >= DISCOVERY_CORPUS.holdout
    assert {s.label for s in scenarios} >= {
        DiscoveryLabel.POSITIVE,
        DiscoveryLabel.CLEAN,
        DiscoveryLabel.AMBIGUOUS,
        DiscoveryLabel.INFRA,
        DiscoveryLabel.EXPECTED,
        DiscoveryLabel.FLAKY,
    }
    for s in scenarios:
        for ref in s.invariants:
            load_invariant(ref, discovery_suite.directory)
        if s.label == DiscoveryLabel.POSITIVE:
            assert s.truth.planted_defects, s.id
        else:
            assert not s.truth.planted_defects, s.id


@pytest.mark.req("T-09", "FP-29")
@pytest.mark.parametrize("case", REFERENCE_CASES, ids=lambda c: c.id)
def test_reference_dataset_contains_the_trigger_exactly_as_labelled(case: BenchCase) -> None:
    dataset = dataset_of(case)
    trigger = next(t for t in dataset.trigger if t["id"] == trigger_id(case.template_id))
    matched = Evaluator(dataset).matches(trigger)
    if case.template_id in ABSENT:
        assert not matched, f"{case.id}: trigger must be absent from a trigger-removed decoy"
        return
    assert matched, f"{case.id}: reference dataset lacks the trigger"
    key = "invoice_id" if case.template_id.startswith("invoice") else "order_id"
    bound = case.plan.bind.get(key)
    if bound is None:
        return
    ids = {row.get("invoice_id" if key == "invoice_id" else "id") for row in matched}
    if case.template_id in MISATTRIBUTED:
        assert bound not in ids, f"{case.id}: misattributed decoy must point away from the trigger"
    elif case.label == Label.POSITIVE:
        assert bound in ids, f"{case.id}: the oracle must be bound to a triggering row"


@pytest.mark.req("T-09")
def test_materialization_is_deterministic_and_seed_sensitive() -> None:
    base = materialize("demo-order-system", DatasetVariant())
    again = materialize("demo-order-system", DatasetVariant())
    other = materialize("demo-order-system", DatasetVariant(seed=11))
    assert base.digest == again.digest and base.fixture_bytes() == again.fixture_bytes()
    assert other.digest != base.digest
    scaled = materialize("demo-order-system", DatasetVariant(scale=3))
    assert scaled.rows > 2 * base.rows


@pytest.mark.req("NFR-24", "FR-05")
def test_evidence_is_synthetic_and_canaries_only_in_seeded_files(repro_suite: LoadedSuite) -> None:
    assert isinstance(repro_suite.suite, ReproductionSuite)
    seen: set[str] = set()
    for case in repro_suite.suite.expand():
        for evidence in case.report.evidence:
            if evidence.path in seen:
                continue
            seen.add(evidence.path)
            text = resolve_within(repro_suite.directory, evidence.path).read_text(encoding="utf-8")
            if evidence.seed_canary:
                assert CANARY_PLACEHOLDER in text, evidence.path
            else:
                assert CANARY_PLACEHOLDER not in text, evidence.path
                result = scan_text(text)
                secrets = [f for f in result.findings if f.kind in SECRET_KINDS]
                assert not secrets, f"{evidence.path}: {[f.kind for f in secrets]}"
    assert seen


ORACLE_DIR = "benchmarks/suites/bugclone-bench/oracles"
COPY_OF = re.compile(r"^# BugCloneBench copy of (examples/[a-z0-9-]+/oracle\.yaml)")


def bench_oracle_copies() -> list[tuple[str, str]]:
    """``(bench oracle, demo oracle)`` pairs declared by the "copy of examples/..." header line."""
    pairs: list[tuple[str, str]] = []
    for path in sorted(resolve_repo_path(ORACLE_DIR).glob("*.yaml")):
        first = path.read_text(encoding="utf-8").splitlines()[0]
        match = COPY_OF.match(first)
        if match:
            pairs.append((f"{ORACLE_DIR}/{path.name}", match.group(1)))
    return pairs


def _checks(spec: OracleSpec) -> list[tuple[str, str]]:
    return [(check.id, check.kind) for check in spec.expected]


@pytest.mark.req("FR-25", "FP-29", "T-13")
@pytest.mark.parametrize(("bench", "demo"), bench_oracle_copies(), ids=lambda value: value.rsplit("/", 2)[-2])
def test_bench_oracle_copies_mirror_the_demo_oracles(bench: str, demo: str) -> None:
    """A bench copy only parameterizes ids: the same checks and the same reference failure as the
    approved demo oracle, so a bugged run ends MATCHED_FAILURE exactly where the demo does (an
    unresolvable extra check made every bugged invoice run INCONCLUSIVE before suite 2.0.0)."""
    copy, original = load_oracle(bench), load_oracle(demo)
    assert _checks(copy) == _checks(original)
    assert [(c.id, c.kind) for c in copy.preconditions] == [(c.id, c.kind) for c in original.preconditions]
    assert copy.reference_failure.model_dump(mode="json") == original.reference_failure.model_dump(mode="json")
    assert set(copy.variables) == set(original.variables)


@pytest.mark.req("FR-25", "FP-29")
def test_reference_failures_name_only_declared_checks_and_truths_name_only_reference_checks(
    repro_suite: LoadedSuite,
) -> None:
    """Every failed check of a reference failure is a declared expected check, and the ground truth of
    a positive case never expects a failed check the oracle cannot report."""
    assert bench_oracle_copies(), "the bench keeps parameterized copies of the demo oracles"
    assert isinstance(repro_suite.suite, ReproductionSuite)
    for path in sorted(resolve_repo_path(ORACLE_DIR).glob("*.yaml")):
        spec = load_oracle(f"{ORACLE_DIR}/{path.name}")
        declared = {check.id for check in spec.expected}
        assert set(spec.reference_failure.failed_check_ids) <= declared, path.name
    for case in repro_suite.suite.expand():
        if case.label != Label.POSITIVE or case.plan.oracle is None or case.truth.signature is None:
            continue
        reference = load_oracle(case.plan.oracle).reference_failure
        assert set(case.truth.signature.failed_check_ids) <= set(reference.failed_check_ids), case.id


#: Capabilities the discovery engine certifies, and those it refuses as unsupported (docs/discovery.md).
CERTIFIED_CAPABILITIES = {
    DiscoveryCapability.REST_CONTRACT,
    DiscoveryCapability.STORE_OBSERVATION,
    DiscoveryCapability.EVENT_SCENARIOS,
}
UNCERTIFIED_CAPABILITIES = {DiscoveryCapability.UI_ACTIONS, DiscoveryCapability.DEVICE_ACTIONS}


@pytest.mark.req("BD-23", "DT-17", "BD-22")
def test_discovery_bench_demonstrates_every_profile_and_expects_unsupported_ones_to_be_refused(
    discovery_suite: LoadedSuite,
) -> None:
    """BD-23/DT-17: every certified discovery profile has a positive scenario (a planted defect to find)
    and a negative one (a clean revision with the same capability enabled); every uncertified capability
    has a scenario whose only correct answer is an explicit unsupported result, never a defect."""
    suite = discovery_suite.suite
    assert isinstance(suite, DiscoverySuite)
    scenarios = suite.expand()
    for capability in CERTIFIED_CAPABILITIES:
        using = [s for s in scenarios if capability in s.spec.allowed_capabilities]
        assert any(s.label == DiscoveryLabel.POSITIVE for s in using), f"{capability.value}: no positive demonstration"
        assert any(s.label == DiscoveryLabel.CLEAN for s in using), f"{capability.value}: no negative demonstration"
    for capability in UNCERTIFIED_CAPABILITIES:
        refused = [s for s in scenarios if s.spec.allowed_capabilities == [capability]]
        assert refused, f"{capability.value}: no unsupported demonstration"
        for scenario in refused:
            assert scenario.label == DiscoveryLabel.INFRA, scenario.id
            assert scenario.truth.expected_statuses == [FindingStatus.INFRA_ERROR], scenario.id
            assert not scenario.truth.planted_defects, scenario.id


@pytest.mark.req("DT-07", "BD-22")
def test_ambiguous_scenarios_expect_oracle_review_never_a_strict_defect(discovery_suite: LoadedSuite) -> None:
    """DT-07 (Master §21.9): a campaign with only an unapproved AI-proposed rule keeps its findings at
    NEEDS_ORACLE_REVIEW; such a rule can never support VERIFIED_DEFECT."""
    suite = discovery_suite.suite
    assert isinstance(suite, DiscoverySuite)
    ambiguous = [s for s in suite.expand() if s.label == DiscoveryLabel.AMBIGUOUS]
    assert ambiguous
    for scenario in ambiguous:
        assert FindingStatus.NEEDS_ORACLE_REVIEW in scenario.truth.expected_statuses, scenario.id
        assert FindingStatus.VERIFIED_DEFECT not in scenario.truth.expected_statuses, scenario.id
        rules = [load_invariant(ref, discovery_suite.directory) for ref in scenario.invariants]
        assert rules and all(not rule.supports_strict_verification() for rule in rules), scenario.id
