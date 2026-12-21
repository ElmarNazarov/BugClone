# SPDX-License-Identifier: Apache-2.0
"""Release gates (Master §14.2-14.3, §17, §19.7, §21.10 and the NFR timing targets).

A gate is evaluated over its *population*: every case of the suite that the gate concerns, run or
not. Cases that were not measured (blocked, or not selected) widen the possible range of the
metric; a gate passes only when it passes even if every unmeasured case turned out badly, fails when
it fails even if they all turned out well, and is ``NOT_MEASURED`` otherwise. Thresholds are the
Master spec's targets and are never relaxed here.
"""

from __future__ import annotations

from collections.abc import Callable, Sequence
from dataclasses import dataclass
from typing import Literal

from bugclone_bench.results import (
    CaseResult,
    DiscoveryMetrics,
    DiscoveryResult,
    Distribution,
    GateResult,
    GateStatus,
    MicroBenchResult,
    Rate,
    ReproductionMetrics,
    ResultStatus,
    SuiteSummary,
)
from bugclone_bench.suite import BenchCase, DiscoveryLabel, DiscoveryScenario, Label, Split

EPS = 1e-9
Scope = Literal["core", "full", "discovery", "nfr"]


@dataclass(frozen=True)
class Meta:
    id: str
    title: str
    reference: str
    scope: Scope
    mandatory: bool = True


@dataclass(frozen=True)
class Composition:
    total: int
    positive: int
    negative: int
    holdout: int


# ------------------------------------------------------------------------------ helpers
def _gate(
    meta: Meta,
    comparator: Literal[">=", "<=", "=="],
    threshold: float,
    value: float | None,
    status: GateStatus,
    detail: str,
) -> GateResult:
    if not meta.mandatory and status in (GateStatus.PASS, GateStatus.FAIL):
        detail = f"{status.value} (informational): {detail}"
        status = GateStatus.INFORMATIONAL
    return GateResult(
        id=meta.id,
        title=meta.title,
        reference=meta.reference,
        scope=meta.scope,
        mandatory=meta.mandatory,
        comparator=comparator,
        threshold=threshold,
        value=None if value is None else round(value, 6),
        status=status,
        detail=detail,
    )


def rate_gate(meta: Meta, measured: Rate, threshold: float, unmeasured: int) -> GateResult:
    """``value >= threshold`` with sound bounds over unmeasured population members."""
    den = measured.denominator + unmeasured
    if den == 0:
        return _gate(meta, ">=", threshold, None, GateStatus.NOT_MEASURED, "empty population")
    worst = measured.numerator / den
    best = (measured.numerator + unmeasured) / den
    detail = f"{measured.numerator}/{measured.denominator} measured"
    if unmeasured:
        detail += f", {unmeasured} not measured (possible range {worst:.3f}..{best:.3f})"
    if worst + EPS >= threshold:
        status = GateStatus.PASS
    elif best + EPS < threshold:
        status = GateStatus.FAIL
    else:
        status = GateStatus.NOT_MEASURED
    return _gate(meta, ">=", threshold, measured.value, status, detail)


def zero_gate(meta: Meta, observed: int, population: int, unmeasured: int, what: str) -> GateResult:
    """``observed == 0``: any observation fails; passing needs the whole population measured."""
    if observed > 0:
        status = GateStatus.FAIL
    elif population == 0:
        status = GateStatus.NOT_MEASURED
    elif unmeasured > 0:
        status = GateStatus.NOT_MEASURED
    else:
        status = GateStatus.PASS
    detail = f"{observed} {what} over {population - unmeasured}/{population} measured"
    return _gate(meta, "==", 0.0, float(observed) if population else None, status, detail)


def dist_gate(
    meta: Meta, dist: Distribution, stat: Literal["median", "p95", "max"], threshold: float, unmeasured: int
) -> GateResult:
    value = getattr(dist, stat)
    if value is None:
        return _gate(meta, "<=", threshold, None, GateStatus.NOT_MEASURED, "no measurements")
    detail = f"{stat} over {dist.count} measurements"
    if unmeasured:
        if stat == "max" and value > threshold + EPS:
            return _gate(meta, "<=", threshold, value, GateStatus.FAIL, detail + f", {unmeasured} not measured")
        return _gate(meta, "<=", threshold, value, GateStatus.NOT_MEASURED, detail + f", {unmeasured} not measured")
    status = GateStatus.PASS if value <= threshold + EPS else GateStatus.FAIL
    return _gate(meta, "<=", threshold, value, status, detail)


def composition_gate(meta: Meta, comp: Composition | None, minimum: Composition) -> GateResult:
    if comp is None:
        return _gate(meta, ">=", float(minimum.total), None, GateStatus.NOT_MEASURED, "suite not part of this run")
    shortfalls = [
        f"{name} {have} < {need}"
        for name, have, need in (
            ("cases", comp.total, minimum.total),
            ("positive", comp.positive, minimum.positive),
            ("negative/unknown", comp.negative, minimum.negative),
            ("holdout", comp.holdout, minimum.holdout),
        )
        if have < need
    ]
    detail = f"{comp.total} cases: {comp.positive} positive, {comp.negative} negative/unknown, {comp.holdout} holdout"
    if shortfalls:
        detail += "; short: " + ", ".join(shortfalls)
    status = GateStatus.FAIL if shortfalls else GateStatus.PASS
    return _gate(meta, ">=", float(minimum.total), float(comp.total), status, detail)


def summarize_cases(
    suite_id: str, version: str, locked: bool, license_: str, cases: Sequence[BenchCase], selected: int
) -> SuiteSummary:
    by_label: dict[str, int] = {}
    for c in cases:
        by_label[c.label.value] = by_label.get(c.label.value, 0) + 1
    return SuiteSummary(
        suite_id=suite_id,
        kind="reproduction",
        version=version,
        locked=locked,
        dataset_license=license_,
        total=len(cases),
        selected=selected,
        positive=sum(1 for c in cases if c.label == Label.POSITIVE),
        negative=sum(1 for c in cases if c.label != Label.POSITIVE),
        holdout=sum(1 for c in cases if c.split == Split.HOLDOUT),
        by_label=dict(sorted(by_label.items())),
    )


def summarize_scenarios(
    suite_id: str, version: str, locked: bool, license_: str, scenarios: Sequence[DiscoveryScenario], selected: int
) -> SuiteSummary:
    by_label: dict[str, int] = {}
    for s in scenarios:
        by_label[s.label.value] = by_label.get(s.label.value, 0) + 1
    return SuiteSummary(
        suite_id=suite_id,
        kind="discovery",
        version=version,
        locked=locked,
        dataset_license=license_,
        total=len(scenarios),
        selected=selected,
        positive=sum(1 for s in scenarios if s.label == DiscoveryLabel.POSITIVE),
        negative=sum(1 for s in scenarios if s.label != DiscoveryLabel.POSITIVE),
        holdout=sum(1 for s in scenarios if s.split == Split.HOLDOUT),
        by_label=dict(sorted(by_label.items())),
    )


def _composition(summaries: Sequence[SuiteSummary], kind: str) -> Composition | None:
    chosen = [s for s in summaries if s.kind == kind]
    if not chosen:
        return None
    return Composition(
        total=sum(s.total for s in chosen),
        positive=sum(s.positive for s in chosen),
        negative=sum(s.negative for s in chosen),
        holdout=sum(s.holdout for s in chosen),
    )


def _unmeasured(cases: Sequence[BenchCase], results: Sequence[CaseResult], pred: Callable[[BenchCase], bool]) -> int:
    measured = {r.case_id for r in results if r.status != ResultStatus.BLOCKED}
    return sum(1 for c in cases if pred(c) and c.id not in measured)


def _unmeasured_scenarios(
    scenarios: Sequence[DiscoveryScenario],
    results: Sequence[DiscoveryResult],
    pred: Callable[[DiscoveryScenario], bool],
) -> int:
    measured = {r.scenario_id for r in results if r.status != ResultStatus.BLOCKED}
    return sum(1 for s in scenarios if pred(s) and s.id not in measured)


def _engine_gate(meta: Meta, micro: Sequence[MicroBenchResult]) -> GateResult:
    engine = next((m for m in micro if m.name == "engine"), None)
    if engine is None:
        return _gate(meta, ">=", 2.0, None, GateStatus.NOT_MEASURED, "engine micro-benchmark not run")
    if engine.status != "OK":
        return _gate(meta, ">=", 2.0, None, GateStatus.NOT_MEASURED, f"engine micro-benchmark {engine.status}")
    value = engine.metrics.get("min_speedup_at_largest")
    if value is None:
        return _gate(meta, ">=", 2.0, None, GateStatus.NOT_MEASURED, "no speedup measured")
    rows = int(engine.metrics.get("largest_rows", 0))
    detail = f"minimum Rust/Python speedup over operations at {rows} rows"
    if engine.quick:
        return _gate(meta, ">=", 2.0, value, GateStatus.NOT_MEASURED, detail + " (quick mode is not a measurement)")
    if engine.details.get("runner") == "container":
        roundtrip = engine.metrics.get("min_speedup_roundtrip_at_largest")
        return _gate(
            meta,
            ">=",
            2.0,
            value,
            GateStatus.NOT_MEASURED,
            detail + f"; container mode adds a `docker run` start to every timed call (round-trip speedup over the "
            f"long-lived container: {roundtrip}); measure NFR-11 with a native binary (BUGCLONE_ENGINE_BIN)",
        )
    return _gate(meta, ">=", 2.0, value, GateStatus.PASS if value + EPS >= 2.0 else GateStatus.FAIL, detail)


# ------------------------------------------------------------------------------ evaluation
CORE_CORPUS = Composition(total=30, positive=20, negative=10, holdout=10)
FULL_CORPUS = Composition(total=80, positive=50, negative=30, holdout=24)
DISCOVERY_CORPUS = Composition(total=40, positive=20, negative=20, holdout=12)


def evaluate_gates(
    *,
    summaries: Sequence[SuiteSummary],
    cases: Sequence[BenchCase],
    case_results: Sequence[CaseResult],
    repro: ReproductionMetrics | None,
    scenarios: Sequence[DiscoveryScenario],
    scenario_results: Sequence[DiscoveryResult],
    discovery: DiscoveryMetrics | None,
    micro: Sequence[MicroBenchResult],
) -> list[GateResult]:
    rm = repro or ReproductionMetrics()
    dm = discovery or DiscoveryMetrics()

    def un(pred: Callable[[BenchCase], bool]) -> int:
        return _unmeasured(cases, case_results, pred)

    def eligible(c: BenchCase) -> bool:
        return c.is_positive and c.flags.eligible

    def strict_negative(c: BenchCase) -> bool:
        return c.is_strict_negative

    positives_unmeasured = un(lambda c: c.is_positive)
    gates: list[GateResult] = [
        composition_gate(
            Meta(
                "core.corpus",
                "Core corpus: >=30 cases, >=20 positive, >=10 negative/unknown, >=10 holdout",
                "§14.2",
                "core",
            ),
            _composition(summaries, "reproduction"),
            CORE_CORPUS,
        ),
        rate_gate(
            Meta("core.vrr", "Verified Reproduction Rate >= 70% of eligible positives", "§14.3", "core"),
            rm.verified_rate,
            0.70,
            un(eligible),
        ),
        zero_gate(
            Meta(
                "core.false_verified", "Zero false VERIFIED on negative/unknown/flaky/infra cases", "§14.3, §17", "core"
            ),
            rm.false_verified.numerator,
            sum(1 for c in cases if strict_negative(c)),
            un(strict_negative),
            "false VERIFIED",
        ),
        rate_gate(
            Meta("core.fresh_replay", "Fresh Replay Rate >= 95% of attempted verified capsules", "§14.3", "core"),
            rm.fresh_replay,
            0.95,
            positives_unmeasured,
        ),
        rate_gate(
            Meta("core.fresh_replay_curated", "Fresh Replay Rate 100% for curated demo cases", "§14.3", "core"),
            rm.fresh_replay_curated,
            1.0,
            un(lambda c: c.is_positive and c.flags.curated_demo),
        ),
        rate_gate(
            Meta("core.synthetic_share", "Synthetic Share >= 60% of verified data-dependent cases", "§14.3", "core"),
            rm.synthetic_share,
            0.60,
            un(lambda c: c.is_positive and c.flags.data_dependent),
        ),
        _reduction_gate(rm, un(lambda c: c.is_positive and c.flags.small_trigger_set)),
        _canary_gate(rm, un(lambda c: any(e.seed_canary for e in c.report.evidence))),
        rate_gate(
            Meta("core.infra_classification", "Curated infrastructure failures are never VERIFIED", "§14.3", "core"),
            rm.infra_classification,
            1.0,
            un(lambda c: c.label == Label.INFRA),
        ),
        zero_gate(
            Meta("core.flaky", "Flaky cases stay FLAKY/CANDIDATE (never VERIFIED)", "§14.2", "core"),
            rm.flaky_verified,
            sum(1 for c in cases if c.label == Label.FLAKY),
            un(lambda c: c.label == Label.FLAKY),
            "flaky cases VERIFIED",
        ),
        rate_gate(
            Meta(
                "core.fix_verification", "Known fix verified: baseline fails, fix passes, control passes", "§17", "core"
            ),
            rm.fix_verification,
            1.0,
            un(lambda c: c.is_positive and c.flags.fix_verification),
        ),
        rate_gate(
            Meta(
                "core.not_enough_evidence",
                "Insufficient-information cases end NEEDS_INPUT/HYPOTHESIS_ONLY",
                "§17",
                "core",
            ),
            rm.needs_input_accuracy,
            1.0,
            un(lambda c: c.label == Label.UNKNOWN),
        ),
        composition_gate(
            Meta(
                "full.corpus",
                "Full corpus: >=80 cases, >=50 positive, >=30 negative/unknown, >=24 holdout",
                "§19.7",
                "full",
            ),
            _composition(summaries, "reproduction"),
            FULL_CORPUS,
        ),
        rate_gate(
            Meta("full.vrr_holdout", "Verified reproduction >= 70% on the positive holdout", "§19.7", "full"),
            rm.verified_rate_holdout,
            0.70,
            un(lambda c: eligible(c) and c.split == Split.HOLDOUT),
        ),
        dist_gate(
            Meta("full.setup_median", "Median setup (cached small Compose demo) <= 5 min", "§19.7", "full"),
            rm.setup_s,
            "median",
            300.0,
            un(lambda c: True),
        ),
        dist_gate(
            Meta("full.reproduction_p95", "p95 core small reproduction <= 15 min", "§19.7", "full"),
            rm.time_to_verdict_s,
            "p95",
            900.0,
            un(lambda c: True),
        ),
        rate_gate(
            Meta("nfr.enqueue", "95% of queued runs receive a job handle within 2 s", "NFR-03", "nfr"),
            rm.enqueue_within_2s,
            0.95,
            un(lambda c: c.plan.mode == "approved_oracle"),
        ),
        dist_gate(
            Meta(
                "nfr.read_latency",
                "Run status read p95 <= 300 ms (benchmark load, not the NFR-02 profile)",
                "NFR-02",
                "nfr",
                mandatory=False,
            ),
            rm.api_read_latency_ms,
            "p95",
            300.0,
            0,
        ),
        zero_gate(
            Meta("nfr.budget", "No run exceeds its configured budget", "NFR-07", "nfr"),
            rm.budget_overrun,
            len(cases),
            un(lambda c: True),
            "runs over budget",
        ),
        _engine_gate(
            Meta("nfr.engine", "Rust engine >= 2x the Python reference at the largest size", "NFR-11", "nfr"), micro
        ),
    ]

    def sun(pred: Callable[[DiscoveryScenario], bool]) -> int:
        return _unmeasured_scenarios(scenarios, scenario_results, pred)

    gates += [
        composition_gate(
            Meta(
                "discovery.corpus",
                "DiscoveryBench: >=40 scenarios, >=20 positive, >=20 negative, >=12 holdout",
                "§21.10",
                "discovery",
            ),
            _composition(summaries, "discovery"),
            DISCOVERY_CORPUS,
        ),
        _recall_gate(dm, scenarios, scenario_results),
        zero_gate(
            Meta(
                "discovery.strict_false_positives",
                "Zero VERIFIED_DEFECT on clean/expected/ambiguous/infra/flaky",
                "§21.10, DT-18",
                "discovery",
            ),
            dm.strict_false_positives,
            sum(1 for s in scenarios if not s.is_positive),
            sun(lambda s: not s.is_positive),
            "strict false positives",
        ),
        rate_gate(
            Meta("discovery.replay", "Verified finding capsules replay >= 95%", "§21.10", "discovery"),
            dm.replay_rate,
            0.95,
            sun(lambda s: s.is_positive),
        ),
        dist_gate(
            Meta("discovery.campaign_wall", "Small cached demo campaign <= 30 min", "§21.10", "discovery"),
            dm.wall_s,
            "max",
            1800.0,
            sun(lambda s: True),
        ),
    ]
    return gates


def _reduction_gate(rm: ReproductionMetrics, unmeasured: int) -> GateResult:
    meta = Meta("core.reduction", "Median reduction ratio >= 80% on small-trigger cases", "§14.3", "core")
    dist = rm.reduction_ratio_small_trigger
    if dist.median is None:
        return _gate(meta, ">=", 0.80, None, GateStatus.NOT_MEASURED, "no reduction measured")
    detail = f"median over {dist.count} cases"
    if unmeasured:
        return _gate(meta, ">=", 0.80, dist.median, GateStatus.NOT_MEASURED, detail + f", {unmeasured} not measured")
    status = GateStatus.PASS if dist.median + EPS >= 0.80 else GateStatus.FAIL
    return _gate(meta, ">=", 0.80, dist.median, status, detail)


def _canary_gate(rm: ReproductionMetrics, unmeasured: int) -> GateResult:
    meta = Meta("core.canary_leakage", "Zero seeded privacy canaries in exports", "§14.3, NFR-24", "core")
    if rm.canary_leaks > 0:
        return _gate(meta, "==", 0.0, float(rm.canary_leaks), GateStatus.FAIL, f"{rm.canary_leaks} leaked canaries")
    if rm.canaries_seeded == 0:
        return _gate(meta, "==", 0.0, None, GateStatus.NOT_MEASURED, "no canary was seeded and checked")
    if unmeasured:
        return _gate(meta, "==", 0.0, 0.0, GateStatus.NOT_MEASURED, f"{unmeasured} privacy cases not measured")
    return _gate(meta, "==", 0.0, 0.0, GateStatus.PASS, f"{rm.canaries_seeded} canaries seeded, none leaked")


def _recall_gate(
    dm: DiscoveryMetrics, scenarios: Sequence[DiscoveryScenario], results: Sequence[DiscoveryResult]
) -> GateResult:
    meta = Meta(
        "discovery.recall", "Verified discovery recall >= 60% of eligible planted defects", "§21.10", "discovery"
    )
    measured = {r.scenario_id for r in results if r.status != ResultStatus.BLOCKED}
    unmeasured_defects = sum(len(s.truth.planted_defects) for s in scenarios if s.is_positive and s.id not in measured)
    return rate_gate(meta, dm.recall, 0.60, unmeasured_defects)


def overall_status(gates: Sequence[GateResult], *, selection_complete: bool) -> Literal["PASS", "FAIL", "INCOMPLETE"]:
    mandatory = [g for g in gates if g.mandatory]
    if any(g.status == GateStatus.FAIL for g in mandatory):
        return "FAIL"
    if not selection_complete or any(g.status != GateStatus.PASS for g in mandatory):
        return "INCOMPLETE"
    return "PASS"
