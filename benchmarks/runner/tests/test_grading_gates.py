# SPDX-License-Identifier: Apache-2.0
"""Grading against ground truth and release-gate soundness (never PASS without data)."""

from __future__ import annotations

import pytest

from bugclone_bench.gates import evaluate_gates, overall_status, summarize_cases
from bugclone_bench.grading import grade_case, grade_scenario, signature_matches
from bugclone_bench.loader import LoadedSuite
from bugclone_bench.metrics import reproduction_metrics
from bugclone_bench.micro.engine import ENV_BIN, ENV_IMAGE, summarize
from bugclone_bench.results import (
    CaseResult,
    DatasetObs,
    DiscoveryResult,
    FindingObs,
    GateStatus,
    MicroBenchResult,
    ResultStatus,
    SignatureObs,
)
from bugclone_bench.suite import (
    BenchCase,
    DiscoveryLabel,
    DiscoverySuite,
    Label,
    ReproductionSuite,
    SignatureTruth,
    Split,
)
from bugclone_domain.enums import FindingStatus, Verdict


def _case(suite: LoadedSuite, case_id: str) -> BenchCase:
    assert isinstance(suite.suite, ReproductionSuite)
    return next(c for c in suite.suite.expand() if c.id == case_id)


def _result(case: BenchCase, verdict: Verdict | None, status: ResultStatus = ResultStatus.COMPLETED, **f) -> CaseResult:
    return CaseResult(
        case_id=case.id,
        template_id=case.template_id,
        suite_id="bugclone-bench",
        app=case.app,
        category=case.category,
        label=case.label,
        split=case.split,
        flags=case.flags,
        expected_verdicts=list(case.truth.expected_verdicts),
        status=status,
        verdict=verdict,
        **f,
    )


@pytest.mark.req("FT-25", "T-12")
def test_signature_match_requires_declared_fields_and_subsets() -> None:
    truth = SignatureTruth(operation_id="ship_order", failed_check_ids=["a"], http_status=None)
    ok, _ = signature_matches(truth, SignatureObs(operation_id="ship_order", failed_check_ids=["a", "b"]))
    assert ok
    ok, problems = signature_matches(truth, SignatureObs(operation_id="get_order", failed_check_ids=["b"]))
    assert not ok and len(problems) == 2
    assert signature_matches(truth, None) == (False, ["no observed signature"])


@pytest.mark.req("FT-25", "T-08")
def test_grade_verified_positive_checks_signature_and_minimal_rows(repro_suite: LoadedSuite) -> None:
    case = _case(repro_suite, "order-overshipment--base")
    assert case.truth.signature is not None and case.truth.minimal_rows is not None
    sig = SignatureObs(
        operation_id=case.truth.signature.operation_id,
        failed_check_ids=list(case.truth.signature.failed_check_ids),
        stable_markers=list(case.truth.signature.stable_markers),
        http_status=case.truth.signature.http_status,
        error_code=case.truth.signature.error_code,
    )
    good = grade_case(
        case,
        _result(
            case,
            Verdict.VERIFIED_REPRODUCTION,
            signature=sig,
            dataset=DatasetObs(final_rows=case.truth.minimal_rows.min),
        ),
    )
    assert good.verdict_correct and good.signature_match and good.minimal_rows_ok and not good.false_verified
    bloated = grade_case(
        case, _result(case, Verdict.VERIFIED_REPRODUCTION, signature=sig, dataset=DatasetObs(final_rows=1000))
    )
    assert bloated.minimal_rows_ok is False
    missing = grade_case(case, _result(case, None, ResultStatus.ERROR))
    assert missing.verdict_correct is False


@pytest.mark.req("FT-25", "DT-18")
def test_grade_decoy_flags_false_verified_and_blocked_is_not_graded(repro_suite: LoadedSuite) -> None:
    decoy = _case(repro_suite, "order-trigger-removed--raised-quantity")
    assert decoy.is_strict_negative
    graded = grade_case(decoy, _result(decoy, Verdict.VERIFIED_REPRODUCTION))
    assert graded.false_verified and graded.verdict_correct is False
    assert any("FALSE VERIFIED" in n for n in graded.notes)
    ok = grade_case(decoy, _result(decoy, Verdict.NO_REPRODUCTION))
    assert ok.verdict_correct and not ok.false_verified
    blocked = grade_case(decoy, _result(decoy, None, ResultStatus.BLOCKED))
    assert blocked.verdict_correct is None and not blocked.false_verified
    timeout = grade_case(decoy, _result(decoy, None, ResultStatus.TIMEOUT))
    assert timeout.verdict_correct is None and not timeout.false_verified


@pytest.mark.req("BD-22", "DT-18")
def test_grade_scenario_matches_planted_defects_and_counts_strict_false_positives(
    discovery_suite: LoadedSuite,
) -> None:
    suite = discovery_suite.suite
    assert isinstance(suite, DiscoverySuite)
    defect = suite.defects[0]
    v = FindingStatus.VERIFIED_DEFECT
    base = DiscoveryResult(
        scenario_id="x",
        template_id="x",
        suite_id=suite.suite_id,
        app=defect.app,
        label=DiscoveryLabel.POSITIVE,
        split=Split.CORE,
        planted_defects=[defect.id],
        status=ResultStatus.COMPLETED,
        findings=[
            FindingObs(finding_id="1", status=v, invariant_id=defect.invariant_ids[0]),
            FindingObs(finding_id="2", status=v, invariant_id="something-else"),
            FindingObs(finding_id="3", status=FindingStatus.CANDIDATE, invariant_id=defect.invariant_ids[0]),
        ],
    )
    graded = grade_scenario(base, [defect], positive=True)
    assert graded.confirmed_defects == [defect.id]
    assert graded.unmatched_verified == 1 and graded.strict_false_positives == 0
    clean = grade_scenario(
        base.model_copy(update={"label": DiscoveryLabel.CLEAN, "planted_defects": []}), [], positive=False
    )
    assert clean.confirmed_defects == [] and clean.strict_false_positives == 2


def _gates(suite: LoadedSuite, results: list[CaseResult], micro: list[MicroBenchResult] | None = None):
    assert isinstance(suite.suite, ReproductionSuite)
    cases = suite.suite.expand()
    summary = summarize_cases(suite.suite_id, "1.0.0", True, "test", cases, len(cases))
    return {
        g.id: g
        for g in evaluate_gates(
            summaries=[summary],
            cases=cases,
            case_results=results,
            repro=reproduction_metrics(results),
            scenarios=[],
            scenario_results=[],
            discovery=None,
            micro=micro or [],
        )
    }


@pytest.mark.req("FT-25", "FP-29")
def test_gates_are_not_measured_without_data_and_never_pass_empty(repro_suite: LoadedSuite) -> None:
    gates = _gates(repro_suite, [])
    assert gates["core.corpus"].status == GateStatus.PASS
    for gate_id in ("core.vrr", "core.false_verified", "core.fresh_replay", "core.reduction", "core.canary_leakage"):
        assert gates[gate_id].status == GateStatus.NOT_MEASURED, gate_id
    assert overall_status(list(gates.values()), selection_complete=True) == "INCOMPLETE"


@pytest.mark.req("FT-25", "DT-18")
def test_single_false_verified_fails_the_release(repro_suite: LoadedSuite) -> None:
    assert isinstance(repro_suite.suite, ReproductionSuite)
    cases = repro_suite.suite.expand()
    results = []
    for case in cases:
        verdict = case.truth.expected_verdicts[0]
        if case.id == "invoice-fixed--synthetic":
            verdict = Verdict.VERIFIED_REPRODUCTION
        results.append(_result(case, verdict))
    gates = _gates(repro_suite, results)
    assert gates["core.false_verified"].status == GateStatus.FAIL
    assert overall_status(list(gates.values()), selection_complete=True) == "FAIL"


@pytest.mark.req("NFR-11", "FP-29")
def test_engine_gate_ignores_quick_and_container_measurements() -> None:
    def engine(quick: bool, runner: str, speedup: float) -> MicroBenchResult:
        return MicroBenchResult(
            name="engine",
            status="OK",
            quick=quick,
            metrics={
                "min_speedup_at_largest": speedup,
                "largest_rows": 100000.0,
                "min_speedup_roundtrip_at_largest": 1.5,
            },
            details={"runner": runner},
        )

    def gate(m: MicroBenchResult) -> GateStatus:
        gates = evaluate_gates(
            summaries=[],
            cases=[],
            case_results=[],
            repro=None,
            scenarios=[],
            scenario_results=[],
            discovery=None,
            micro=[m],
        )
        return next(g for g in gates if g.id == "nfr.engine").status

    assert gate(engine(True, "binary", 5.0)) == GateStatus.NOT_MEASURED
    assert gate(engine(False, "container", 0.5)) == GateStatus.NOT_MEASURED
    assert gate(engine(False, "binary", 2.5)) == GateStatus.PASS
    assert gate(engine(False, "binary", 1.2)) == GateStatus.FAIL


@pytest.mark.req("NFR-11", "FP-29")
def test_container_engine_speedup_never_passes_nfr11(monkeypatch: pytest.MonkeyPatch) -> None:
    """Regression for 1dab9f36d0dd: a non-quick container-mode run (each timed call pays a ``docker run`` start)
    was graded as an NFR-11 measurement and could PASS or FAIL the release gate."""
    row = {
        "rows": 100000,
        "operation": "graph.closure",
        "speedup": 3.0,
        "speedup_roundtrip": 1.25,
        "rust_process_s": 0.01,
        "rust_roundtrip_s": 0.024,
        "python_s": 0.03,
    }
    report = {"status": "OK", "results": [row], "summary": {"all_agree": True}}

    def engine_gate() -> tuple[GateStatus, str]:
        micro = summarize(report, quick=False)
        gates = evaluate_gates(
            summaries=[],
            cases=[],
            case_results=[],
            repro=None,
            scenarios=[],
            scenario_results=[],
            discovery=None,
            micro=[micro],
        )
        found = next(g for g in gates if g.id == "nfr.engine")
        return found.status, found.detail

    monkeypatch.setenv(ENV_IMAGE, "bugclone/engine:dev")
    monkeypatch.delenv(ENV_BIN, raising=False)
    status, detail = engine_gate()
    assert status == GateStatus.NOT_MEASURED
    assert "container mode" in detail and "1.25" in detail and "BUGCLONE_ENGINE_BIN" in detail

    monkeypatch.setenv(ENV_BIN, "bugclone-engine")
    status, _ = engine_gate()
    assert status == GateStatus.PASS


@pytest.mark.req("FT-25")
def test_labels_and_strict_negatives_are_consistent(repro_suite: LoadedSuite) -> None:
    assert isinstance(repro_suite.suite, ReproductionSuite)
    for case in repro_suite.suite.expand():
        if case.label == Label.POSITIVE:
            assert case.is_positive and not case.is_strict_negative
            assert Verdict.VERIFIED_REPRODUCTION in case.truth.expected_verdicts
        else:
            assert case.is_strict_negative, case.id
            assert Verdict.VERIFIED_REPRODUCTION not in case.truth.expected_verdicts, case.id
