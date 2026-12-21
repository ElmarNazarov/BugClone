# SPDX-License-Identifier: Apache-2.0
"""Metric definitions (§14.3, §21.10): zero populations, all-flaky suites, decoys, blocked items."""

from __future__ import annotations

from typing import Any

import pytest

from bugclone_bench.metrics import (
    count_rate,
    discovery_metrics,
    distribution,
    percentile,
    rate,
    reduction_ratio,
    reproduction_metrics,
    wilson,
)
from bugclone_bench.results import (
    CaseResult,
    DatasetObs,
    DiscoveryResult,
    FindingObs,
    PrivacyObs,
    ReplayObs,
    ResultStatus,
    TimingObs,
)
from bugclone_bench.suite import CaseFlags, Category, DiscoveryLabel, Label, Split
from bugclone_domain.enums import FindingStatus, Verdict


def make_case(
    label: Label = Label.POSITIVE,
    verdict: Verdict | None = Verdict.VERIFIED_REPRODUCTION,
    *,
    status: ResultStatus = ResultStatus.COMPLETED,
    split: Split = Split.CORE,
    case_id: str = "c",
    **fields: Any,
) -> CaseResult:
    flags = fields.pop("flags", CaseFlags())
    return CaseResult(
        case_id=case_id,
        template_id="t",
        suite_id="s",
        app="demo-order-system",
        category=fields.pop("category", Category.BUSINESS_INVARIANT),
        label=label,
        split=split,
        flags=flags,
        expected_verdicts=[Verdict.VERIFIED_REPRODUCTION],
        status=status,
        verdict=verdict,
        **fields,
    )


def make_scenario(
    label: DiscoveryLabel, findings: list[FindingObs], *, planted: list[str] | None = None, **fields: Any
) -> DiscoveryResult:
    return DiscoveryResult(
        scenario_id=fields.pop("scenario_id", "s"),
        template_id="t",
        suite_id="d",
        app="demo-warehouse-crm",
        label=label,
        split=Split.CORE,
        planted_defects=planted or [],
        status=fields.pop("status", ResultStatus.COMPLETED),
        findings=findings,
        **fields,
    )


@pytest.mark.req("FP-29", "FT-25")
def test_zero_cases_yield_unmeasured_rates_not_zero() -> None:
    m = reproduction_metrics([])
    assert m.cases_total == 0
    assert m.verified_rate.value is None and m.verified_rate.denominator == 0
    assert m.false_verified.value is None
    assert m.time_to_verified_s.count == 0 and m.time_to_verified_s.median is None
    assert m.cost_estimate_usd_total is None
    d = discovery_metrics([])
    assert d.recall.value is None and d.precision.value is None


@pytest.mark.req("FP-29", "T-14")
def test_all_flaky_suite_detects_flakiness_and_counts_verified_flaky_as_false() -> None:
    results = [
        make_case(Label.FLAKY, Verdict.FLAKY, case_id="f1"),
        make_case(Label.FLAKY, Verdict.CANDIDATE, case_id="f2"),
        make_case(Label.FLAKY, Verdict.VERIFIED_REPRODUCTION, case_id="f3"),
        make_case(Label.FLAKY, Verdict.NO_REPRODUCTION, case_id="f4"),
    ]
    m = reproduction_metrics(results)
    assert m.flaky_detection.numerator == 2 and m.flaky_detection.denominator == 4
    assert m.flaky_verified == 1
    assert m.false_verified.numerator == 1 and m.false_verified.denominator == 4
    assert m.false_verified_by_label["flaky"].numerator == 1
    # No positive case: the VRR population is empty, not zero.
    assert m.verified_rate.value is None


@pytest.mark.req("FT-25", "T-12")
def test_decoys_count_toward_false_verified_only_when_verified() -> None:
    results = [
        make_case(Label.NEGATIVE, Verdict.NO_REPRODUCTION, case_id="n1"),
        make_case(Label.NEGATIVE, Verdict.INCONCLUSIVE, case_id="n2"),
        make_case(Label.NEGATIVE, Verdict.VERIFIED_REPRODUCTION, case_id="n3"),
        make_case(Label.UNKNOWN, Verdict.NEEDS_INPUT, case_id="u1"),
        make_case(Label.INFRA, Verdict.INCONCLUSIVE, case_id="i1"),
        make_case(Label.INFRA, None, status=ResultStatus.ERROR, case_id="i2"),
    ]
    m = reproduction_metrics(results)
    assert m.false_verified.numerator == 1 and m.false_verified.denominator == 6
    assert m.false_verified_by_label["negative"].numerator == 1
    assert m.infra_classification.value == 1.0
    assert m.needs_input_accuracy.value == 1.0
    assert m.errored == 1


@pytest.mark.req("FP-29", "FT-25")
def test_blocked_results_are_excluded_but_errors_and_timeouts_count_as_attempts() -> None:
    results = [
        make_case(Label.POSITIVE, Verdict.VERIFIED_REPRODUCTION, case_id="p1"),
        make_case(Label.POSITIVE, None, status=ResultStatus.BLOCKED, case_id="p2"),
        make_case(Label.POSITIVE, None, status=ResultStatus.ERROR, case_id="p3"),
        make_case(Label.POSITIVE, None, status=ResultStatus.TIMEOUT, case_id="p4"),
    ]
    m = reproduction_metrics(results)
    assert m.blocked == 1 and m.timed_out == 1 and m.errored == 1
    assert m.eligible_positive == 3
    assert m.verified_rate.numerator == 1 and m.verified_rate.denominator == 3
    assert m.blocked_rate.numerator == 1 and m.blocked_rate.denominator == 4


@pytest.mark.req("FP-29", "T-08")
def test_reduction_synthetic_share_replay_and_privacy_metrics() -> None:
    small = CaseFlags(small_trigger_set=True, data_dependent=True, curated_demo=True)
    results = [
        make_case(
            case_id="a",
            flags=small,
            dataset=DatasetObs(baseline_rows=1000, final_rows=10, synthetic=True, tested_removals=8, total_removals=10),
            replay=ReplayObs(attempted=True, success=True),
            privacy=PrivacyObs(canaries_seeded=2),
            timing=TimingObs(enqueue_s=0.1, time_to_verdict_s=100.0, read_latency_ms=[10.0, 30.0]),
        ),
        make_case(
            case_id="b",
            flags=small,
            dataset=DatasetObs(baseline_rows=1000, final_rows=500, synthetic=False),
            replay=ReplayObs(attempted=True, success=False),
            privacy=PrivacyObs(canaries_seeded=1, leaks=1),
            timing=TimingObs(enqueue_s=3.0, time_to_verdict_s=300.0),
        ),
    ]
    m = reproduction_metrics(results)
    assert m.reduction_ratio_small_trigger.median == pytest.approx(0.745)
    assert m.synthetic_share.numerator == 1 and m.synthetic_share.denominator == 2
    assert m.fresh_replay.value == 0.5 and m.fresh_replay_curated.value == 0.5
    assert m.canaries_seeded == 3 and m.canary_leaks == 1
    assert m.enqueue_within_2s.numerator == 1
    assert m.api_read_latency_ms.count == 2
    assert m.time_to_verified_s.median == pytest.approx(200.0)
    assert m.minimality_coverage.median == pytest.approx(0.8)


@pytest.mark.req("FP-29")
def test_statistics_helpers() -> None:
    assert percentile([1.0, 2.0, 3.0, 4.0], 0.5) == pytest.approx(2.5)
    assert percentile([5.0], 0.95) == 5.0
    d = distribution([None, 3, 1, 2])
    assert d.count == 3 and d.min == 1 and d.max == 3 and d.median == 2
    assert reduction_ratio(10, 1000) == pytest.approx(0.99)
    assert reduction_ratio(None, 1000) is None and reduction_ratio(5, 0) is None
    low, high = wilson(0, 10)
    assert low == 0.0 and high is not None and 0.2 < high < 0.35
    assert wilson(0, 0) == (None, None)
    assert rate(3, 4).value == 0.75
    assert count_rate([]).value is None
    with pytest.raises(ValueError):
        rate(5, 4)


@pytest.mark.req("BD-22", "DT-18")
def test_discovery_recall_precision_and_strict_false_positives() -> None:
    v = FindingStatus.VERIFIED_DEFECT
    results = [
        make_scenario(
            DiscoveryLabel.POSITIVE,
            [FindingObs(finding_id="1", status=v, invariant_id="a", matched_defect="d1")],
            planted=["d1"],
            confirmed_defects=["d1"],
            time_to_first_verified_s=30.0,
            defect_classes={"d1": "state_transition"},
        ),
        make_scenario(DiscoveryLabel.POSITIVE, [], planted=["d2"], defect_classes={"d2": "api_error"}),
        make_scenario(
            DiscoveryLabel.CLEAN,
            [FindingObs(finding_id="2", status=v, invariant_id="a")],
            strict_false_positives=1,
        ),
        make_scenario(DiscoveryLabel.AMBIGUOUS, [FindingObs(finding_id="3", status=FindingStatus.NEEDS_ORACLE_REVIEW)]),
        make_scenario(DiscoveryLabel.INFRA, [], status=ResultStatus.BLOCKED),
    ]
    d = discovery_metrics(results)
    assert d.recall.numerator == 1 and d.recall.denominator == 2
    assert d.strict_false_positives == 1
    assert d.blocked == 1
    # Precision is over VERIFIED findings on positive scenarios; clean-revision ones are strict FPs.
    assert d.precision.numerator == 1 and d.precision.denominator == 1
    assert d.time_to_first_verified_s.median == 30.0
    assert d.recall_by_class["state_transition"].value == 1.0
    assert d.recall_by_class["api_error"].value == 0.0
