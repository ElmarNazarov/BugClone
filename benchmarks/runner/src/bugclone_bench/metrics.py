# SPDX-License-Identifier: Apache-2.0
"""Metric math for BugCloneBench (Master §14.3, §19.7) and DiscoveryBench (§21.10).

Pure functions over result records. Conventions:

* ``BLOCKED`` results are *not measured*: they are excluded from every rate and counted
  separately (gates over a population with blocked members cannot pass).
* ``ERROR`` and ``TIMEOUT`` are attempts: a positive case that errored is "not verified"; a negative
  case that errored is "not falsely verified".
* Rates carry a Wilson 95% interval; distributions use linear-interpolation percentiles.
"""

from __future__ import annotations

import math
from collections.abc import Callable, Iterable, Sequence

from bugclone_bench.results import (
    ArmMetrics,
    CaseResult,
    DiscoveryMetrics,
    DiscoveryResult,
    Distribution,
    GroupMetrics,
    Rate,
    ReproductionMetrics,
    ResultStatus,
)
from bugclone_bench.suite import REPRODUCED_VERDICTS, DiscoveryLabel, Label, Split
from bugclone_domain.enums import FindingStatus, Verdict

Z95 = 1.959963984540054
ENQUEUE_TARGET_S = 2.0
NOT_ENOUGH_EVIDENCE = frozenset({Verdict.NEEDS_INPUT, Verdict.HYPOTHESIS_ONLY})


def wilson(numerator: int, denominator: int, z: float = Z95) -> tuple[float | None, float | None]:
    if denominator <= 0:
        return None, None
    p = numerator / denominator
    z2 = z * z
    centre = p + z2 / (2 * denominator)
    margin = z * math.sqrt(p * (1 - p) / denominator + z2 / (4 * denominator * denominator))
    scale = 1 + z2 / denominator
    return max(0.0, (centre - margin) / scale), min(1.0, (centre + margin) / scale)


def rate(numerator: int, denominator: int) -> Rate:
    if numerator < 0 or denominator < 0 or numerator > denominator:
        raise ValueError("rate needs 0 <= numerator <= denominator")
    low, high = wilson(numerator, denominator)
    value = numerator / denominator if denominator else None
    return Rate(
        numerator=numerator,
        denominator=denominator,
        value=None if value is None else round(value, 6),
        ci_low=None if low is None else round(low, 6),
        ci_high=None if high is None else round(high, 6),
    )


def count_rate(items: Iterable[bool]) -> Rate:
    values = list(items)
    return rate(sum(1 for v in values if v), len(values))


def percentile(sorted_values: Sequence[float], q: float) -> float:
    """Linear interpolation between closest ranks (numpy's default); ``q`` in [0, 1]."""
    if not sorted_values:
        raise ValueError("percentile of an empty sequence")
    if not 0.0 <= q <= 1.0:
        raise ValueError("q must be within [0, 1]")
    if len(sorted_values) == 1:
        return float(sorted_values[0])
    pos = q * (len(sorted_values) - 1)
    lo = math.floor(pos)
    hi = math.ceil(pos)
    frac = pos - lo
    return float(sorted_values[lo] + (sorted_values[hi] - sorted_values[lo]) * frac)


def distribution(values: Iterable[float | int | None]) -> Distribution:
    data = sorted(float(v) for v in values if v is not None and not (isinstance(v, float) and math.isnan(v)))
    if not data:
        return Distribution()

    def r(x: float) -> float:
        return round(x, 6)

    total = math.fsum(data)
    return Distribution(
        count=len(data),
        min=r(data[0]),
        p25=r(percentile(data, 0.25)),
        median=r(percentile(data, 0.5)),
        p75=r(percentile(data, 0.75)),
        p95=r(percentile(data, 0.95)),
        max=r(data[-1]),
        mean=r(total / len(data)),
        total=r(total),
    )


def reduction_ratio(retained: int | None, reference: int | None) -> float | None:
    """``1 - retained / reference`` (Master §14.3); undefined without a positive reference size."""
    if retained is None or reference is None or reference <= 0 or retained < 0:
        return None
    return 1.0 - retained / reference


# ------------------------------------------------------------------------------ reproduction
def _measured(results: Iterable[CaseResult]) -> list[CaseResult]:
    return [r for r in results if r.status != ResultStatus.BLOCKED]


def _group(results: list[CaseResult], key: Callable[[CaseResult], str]) -> dict[str, GroupMetrics]:
    groups: dict[str, list[CaseResult]] = {}
    for r in results:
        groups.setdefault(key(r), []).append(r)
    out: dict[str, GroupMetrics] = {}
    for name in sorted(groups):
        members = groups[name]
        measured = _measured(members)
        eligible = [r for r in measured if r.label == Label.POSITIVE and r.flags.eligible]
        out[name] = GroupMetrics(
            cases=len(members),
            positives=sum(1 for r in members if r.label == Label.POSITIVE),
            verified=count_rate(r.verdict == Verdict.VERIFIED_REPRODUCTION for r in eligible),
            false_verified=sum(1 for r in measured if r.grade.false_verified),
            blocked=len(members) - len(measured),
        )
    return out


def reproduction_metrics(results: Sequence[CaseResult]) -> ReproductionMetrics:
    measured = _measured(results)
    eligible = [r for r in measured if r.label == Label.POSITIVE and r.flags.eligible]
    eligible_holdout = [r for r in eligible if r.split == Split.HOLDOUT]
    negatives = [r for r in measured if r.label != Label.POSITIVE]
    flaky = [r for r in measured if r.label == Label.FLAKY]
    infra = [r for r in measured if r.label == Label.INFRA]
    unknown = [r for r in measured if r.label == Label.UNKNOWN]
    verified = [r for r in measured if r.verdict == Verdict.VERIFIED_REPRODUCTION]
    verified_pos = [r for r in verified if r.label == Label.POSITIVE]
    graded_verdict = [r for r in measured if r.grade.verdict_correct is not None]

    by_label: dict[str, list[bool]] = {}
    for r in negatives:
        by_label.setdefault(r.label.value, []).append(r.verdict == Verdict.VERIFIED_REPRODUCTION)

    with_reference = [r for r in measured if r.dataset.baseline_rows]
    small = [r for r in with_reference if r.flags.small_trigger_set and r.label == Label.POSITIVE]
    data_dependent_verified = [r for r in verified_pos if r.flags.data_dependent]
    replay_attempts = [r for r in measured if r.replay.attempted]
    curated_attempts = [r for r in replay_attempts if r.flags.curated_demo]
    fix_attempts = [r for r in measured if r.fix.attempted]
    enqueue = [r.timing.enqueue_s for r in measured if r.timing.enqueue_s is not None]
    latencies = [ms for r in measured for ms in r.timing.read_latency_ms]
    costs = [r.budget.cost_estimate_usd for r in measured if r.budget.cost_estimate_usd is not None]

    def coverage_ratio(r: CaseResult) -> float | None:
        if r.dataset.total_removals <= 0:
            return None
        return r.dataset.tested_removals / r.dataset.total_removals

    return ReproductionMetrics(
        cases_total=len(results),
        completed=sum(1 for r in results if r.status == ResultStatus.COMPLETED),
        blocked=len(results) - len(measured),
        errored=sum(1 for r in results if r.status == ResultStatus.ERROR),
        timed_out=sum(1 for r in results if r.status == ResultStatus.TIMEOUT),
        eligible_positive=len(eligible),
        reproduction_rate=count_rate(r.verdict in REPRODUCED_VERDICTS for r in eligible),
        verified_rate=count_rate(r.verdict == Verdict.VERIFIED_REPRODUCTION for r in eligible),
        verified_rate_holdout=count_rate(r.verdict == Verdict.VERIFIED_REPRODUCTION for r in eligible_holdout),
        false_verified=count_rate(r.verdict == Verdict.VERIFIED_REPRODUCTION for r in negatives),
        false_verified_by_label={k: count_rate(v) for k, v in sorted(by_label.items())},
        flaky_detection=count_rate(r.verdict in {Verdict.FLAKY, Verdict.CANDIDATE} for r in flaky),
        flaky_verified=sum(1 for r in flaky if r.verdict == Verdict.VERIFIED_REPRODUCTION),
        infra_classification=count_rate(r.verdict != Verdict.VERIFIED_REPRODUCTION for r in infra),
        needs_input_accuracy=count_rate(r.verdict in NOT_ENOUGH_EVIDENCE for r in unknown),
        verdict_accuracy=count_rate(bool(r.grade.verdict_correct) for r in graded_verdict),
        signature_accuracy=count_rate(
            bool(r.grade.signature_match) for r in verified_pos if r.grade.signature_match is not None
        ),
        minimal_rows_accuracy=count_rate(
            bool(r.grade.minimal_rows_ok) for r in verified_pos if r.grade.minimal_rows_ok is not None
        ),
        time_to_verified_s=distribution(r.timing.time_to_verdict_s for r in verified_pos),
        time_to_verdict_s=distribution(r.timing.time_to_verdict_s for r in measured),
        setup_s=distribution(r.timing.setup_s for r in measured),
        enqueue_s=distribution(enqueue),
        enqueue_within_2s=count_rate(v <= ENQUEUE_TARGET_S for v in enqueue),
        api_read_latency_ms=distribution(latencies),
        reduction_ratio_rows=distribution(
            reduction_ratio(r.dataset.final_rows, r.dataset.baseline_rows) for r in with_reference
        ),
        reduction_ratio_bytes=distribution(
            reduction_ratio(r.dataset.final_bytes, r.dataset.baseline_bytes) for r in with_reference
        ),
        reduction_ratio_small_trigger=distribution(
            reduction_ratio(r.dataset.final_rows, r.dataset.baseline_rows) for r in small
        ),
        minimality_coverage=distribution(coverage_ratio(r) for r in measured),
        candidates_per_case=distribution(r.candidates for r in measured),
        oracle_runs_per_case=distribution(r.oracle_runs for r in measured),
        synthetic_share=count_rate(r.dataset.synthetic for r in data_dependent_verified),
        fresh_replay=count_rate(bool(r.replay.success) for r in replay_attempts),
        fresh_replay_curated=count_rate(bool(r.replay.success) for r in curated_attempts),
        fix_verification=count_rate(bool(r.fix.success) for r in fix_attempts),
        canaries_seeded=sum(r.privacy.canaries_seeded for r in measured),
        canary_leaks=sum(r.privacy.leaks for r in measured),
        llm_calls=distribution(r.budget.llm_calls for r in measured),
        tokens=distribution(r.budget.tokens for r in measured),
        cost_estimate_usd_total=round(math.fsum(costs), 6) if costs else None,
        budget_exhausted=sum(1 for r in measured if r.budget.exhausted),
        budget_overrun=sum(1 for r in measured if r.budget.overrun),
        approvals_granted=sum(r.approvals_granted for r in measured),
        blocked_rate=count_rate(r.status == ResultStatus.BLOCKED for r in results),
        not_enough_evidence_rate=count_rate(r.verdict in NOT_ENOUGH_EVIDENCE for r in measured),
        per_category=_group(list(results), lambda r: r.category.value),
        per_app=_group(list(results), lambda r: r.app),
    )


# ------------------------------------------------------------------------------ discovery
def _arm_metrics(members: list[DiscoveryResult]) -> ArmMetrics:
    measured = [r for r in members if r.status != ResultStatus.BLOCKED]
    planted = sum(len(r.planted_defects) for r in measured)
    confirmed = sum(len(r.confirmed_defects) for r in measured)
    return ArmMetrics(
        scenarios=len(members),
        recall=rate(confirmed, planted),
        time_to_first_verified_s=distribution(r.time_to_first_verified_s for r in measured),
        actions=distribution(r.actions for r in measured),
        coverage_states=distribution(
            r.coverage["states"].numerator if "states" in r.coverage else None for r in measured
        ),
        coverage_transitions=distribution(
            r.coverage["transitions"].numerator if "transitions" in r.coverage else None for r in measured
        ),
    )


def discovery_metrics(results: Sequence[DiscoveryResult]) -> DiscoveryMetrics:
    measured = [r for r in results if r.status != ResultStatus.BLOCKED]
    positives = [r for r in measured if r.label == DiscoveryLabel.POSITIVE]
    holdout_pos = [r for r in positives if r.split == Split.HOLDOUT]
    negatives = [r for r in measured if r.label != DiscoveryLabel.POSITIVE]
    expected = [r for r in measured if r.label == DiscoveryLabel.EXPECTED]
    all_findings = [f for r in measured for f in r.findings]
    verified_on_pos = [f for r in positives for f in r.findings if f.status == FindingStatus.VERIFIED_DEFECT]
    candidate_like = {
        FindingStatus.CANDIDATE,
        FindingStatus.VERIFIED_DEFECT,
        FindingStatus.FLAKY,
        FindingStatus.INCONCLUSIVE,
    }

    def recall_of(rows: list[DiscoveryResult]) -> Rate:
        return rate(sum(len(r.confirmed_defects) for r in rows), sum(len(r.planted_defects) for r in rows))

    by_class_num: dict[str, int] = {}
    by_class_den: dict[str, int] = {}
    for r in positives:
        for defect in r.planted_defects:
            cls = r.defect_classes.get(defect, "unclassified")
            by_class_den[cls] = by_class_den.get(cls, 0) + 1
            if defect in r.confirmed_defects:
                by_class_num[cls] = by_class_num.get(cls, 0) + 1

    arms: dict[str, dict[str, list[DiscoveryResult]]] = {}
    for r in results:
        if r.group and r.arm:
            arms.setdefault(r.group, {}).setdefault(r.arm, []).append(r)

    def expected_ok(r: DiscoveryResult) -> bool:
        statuses = {f.status for f in r.findings}
        return FindingStatus.EXPECTED_BEHAVIOR in statuses and FindingStatus.VERIFIED_DEFECT not in statuses

    return DiscoveryMetrics(
        scenarios_total=len(results),
        completed=sum(1 for r in results if r.status == ResultStatus.COMPLETED),
        blocked=len(results) - len(measured),
        errored=sum(1 for r in results if r.status == ResultStatus.ERROR),
        timed_out=sum(1 for r in results if r.status == ResultStatus.TIMEOUT),
        eligible_defects=sum(len(r.planted_defects) for r in positives),
        recall=recall_of(positives),
        recall_holdout=recall_of(holdout_pos),
        precision=rate(
            sum(1 for f in verified_on_pos if f.matched_defect is not None),
            len(verified_on_pos),
        ),
        strict_false_positives=sum(r.strict_false_positives for r in negatives),
        negative_scenarios_with_false_positive=count_rate(r.strict_false_positives > 0 for r in negatives),
        unmatched_verified=sum(r.unmatched_verified for r in positives),
        duplicate_rate=count_rate(f.status == FindingStatus.DUPLICATE for f in all_findings),
        candidate_to_confirmation=rate(
            sum(1 for f in all_findings if f.status == FindingStatus.VERIFIED_DEFECT),
            sum(1 for f in all_findings if f.status in candidate_like),
        ),
        expected_behavior_accuracy=count_rate(expected_ok(r) for r in expected),
        time_to_first_verified_s=distribution(r.time_to_first_verified_s for r in positives),
        wall_s=distribution(r.wall_s for r in measured),
        actions=distribution(r.actions for r in measured),
        episodes=distribution(r.episodes for r in measured),
        model_calls=distribution(r.model_calls for r in measured),
        replay_rate=rate(sum(r.replay_success for r in measured), sum(r.replay_attempted for r in measured)),
        recall_by_class={c: rate(by_class_num.get(c, 0), by_class_den[c]) for c in sorted(by_class_den)},
        arms={g: {a: _arm_metrics(m) for a, m in sorted(by_arm.items())} for g, by_arm in sorted(arms.items())},
        approvals_granted=sum(r.approvals_granted for r in measured),
    )
