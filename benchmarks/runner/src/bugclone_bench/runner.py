# SPDX-License-Identifier: Apache-2.0
"""Benchmark orchestration: select suite items, run them through a backend, grade, compute
metrics and gates, and assemble the report (optionally compared to a committed baseline)."""

from __future__ import annotations

import fnmatch
from collections.abc import Awaitable, Callable, Sequence
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path
from typing import Literal

import anyio

from bugclone_bench.backends.base import (
    Backend,
    BenchBlocked,
    blocked_case,
    blocked_scenario,
    result_for_case,
    scenario_result,
)
from bugclone_bench.baseline import compare, extract_metrics, load_baseline
from bugclone_bench.gates import evaluate_gates, overall_status, summarize_cases, summarize_scenarios
from bugclone_bench.grading import grade_case, grade_scenario, settle_refusal
from bugclone_bench.hostinfo import environment
from bugclone_bench.inputs import ScenarioInput, build_case_input, build_scenario_input
from bugclone_bench.loader import LoadedSuite, find_suite, load_all_suites
from bugclone_bench.materialize import DatasetBuildError
from bugclone_bench.metrics import discovery_metrics, reproduction_metrics
from bugclone_bench.micro import run_micro
from bugclone_bench.paths import repo_root
from bugclone_bench.results import (
    BenchReport,
    CaseResult,
    DiscoveryResult,
    DiscoverySection,
    EnvironmentInfo,
    MicroBenchResult,
    ReproductionSection,
    ResultStatus,
    Selection,
    SuiteSummary,
)
from bugclone_bench.suite import BenchCase, DiscoveryLabel, DiscoveryScenario, DiscoverySuite, ReproductionSuite
from bugclone_domain.errors import BackendUnavailableError

DEFAULT_SEED = 20261
SplitName = Literal["all", "core", "holdout"]


@dataclass
class RunConfig:
    suites: list[str] = field(default_factory=list)
    split: SplitName = "all"
    patterns: list[str] = field(default_factory=list)
    apps: list[str] = field(default_factory=list)
    limit: int | None = None
    seed: int = DEFAULT_SEED
    run_label: str | None = None
    concurrency: int = 1
    micro: list[str] = field(default_factory=list)
    micro_quick: bool = False
    engine_image: str | None = None
    baseline: Path | None = None
    api_url: str | None = None
    model_provider: str | None = None
    model: str | None = None
    cache_state: Literal["cold", "warm", "unknown"] = "unknown"
    probe_docker: bool = True
    #: Operator notes copied into the report's limitations (e.g. extra approval types granted).
    notes: list[str] = field(default_factory=list)

    def label(self, now: datetime) -> str:
        return self.run_label or f"bench-{now.strftime('%Y%m%dT%H%M%SZ')}-s{self.seed}"


@dataclass
class Plan:
    """The selected items of every suite (what will run)."""

    summaries: list[SuiteSummary]
    cases: list[tuple[LoadedSuite, BenchCase]]
    scenarios: list[tuple[LoadedSuite, DiscoveryScenario]]
    complete: bool


def _matches(item_id: str, app: str, split: str, config: RunConfig) -> bool:
    if config.split != "all" and split != config.split:
        return False
    if config.apps and app not in config.apps:
        return False
    return not config.patterns or any(fnmatch.fnmatchcase(item_id, p) for p in config.patterns)


def select(config: RunConfig, suites: Sequence[LoadedSuite] | None = None) -> Plan:
    loaded = (
        list(suites)
        if suites is not None
        else ([find_suite(name) for name in config.suites] if config.suites else load_all_suites())
    )
    summaries: list[SuiteSummary] = []
    cases: list[tuple[LoadedSuite, BenchCase]] = []
    scenarios: list[tuple[LoadedSuite, DiscoveryScenario]] = []
    for item in loaded:
        suite = item.suite
        if isinstance(suite, ReproductionSuite):
            expanded = suite.expand()
            chosen = [c for c in expanded if _matches(c.id, c.app, c.split.value, config)]
            if config.limit is not None:
                chosen = chosen[: config.limit]
            cases.extend((item, c) for c in chosen)
            summaries.append(
                summarize_cases(
                    suite.suite_id, suite.version, suite.locked, suite.dataset_license, expanded, len(chosen)
                )
            )
        elif isinstance(suite, DiscoverySuite):
            expanded_s = suite.expand()
            chosen_s = [s for s in expanded_s if _matches(s.id, s.app, s.split.value, config)]
            if config.limit is not None:
                chosen_s = chosen_s[: config.limit]
            scenarios.extend((item, s) for s in chosen_s)
            summaries.append(
                summarize_scenarios(
                    suite.suite_id, suite.version, suite.locked, suite.dataset_license, expanded_s, len(chosen_s)
                )
            )
    complete = config.split == "all" and not config.patterns and not config.apps and config.limit is None
    return Plan(summaries=summaries, cases=cases, scenarios=scenarios, complete=complete)


async def _bounded[T, R](items: Sequence[T], fn: Callable[[T], Awaitable[R]], concurrency: int) -> list[R]:
    """Run ``fn`` over ``items`` with at most ``concurrency`` in flight; results keep item order."""
    results: list[R | None] = [None] * len(items)
    limiter = anyio.CapacityLimiter(max(1, concurrency))

    async def one(index: int, item: T) -> None:
        async with limiter:
            results[index] = await fn(item)

    async with anyio.create_task_group() as tg:
        for index, item in enumerate(items):
            tg.start_soon(one, index, item)
    return [r for r in results if r is not None]


def _prep_error(exc: Exception) -> str:
    if isinstance(exc, DatasetBuildError):
        return f"dataset materialization failed: {exc}"
    return f"input preparation failed: {exc.__class__.__name__}"


async def run_cases(
    plan: Plan, backend: Backend | None, *, run_label: str, seed: int, concurrency: int, blocked: BenchBlocked | None
) -> list[CaseResult]:
    async def one(entry: tuple[LoadedSuite, BenchCase]) -> CaseResult:
        loaded, case = entry
        try:
            item = build_case_input(
                case, suite_id=loaded.suite_id, suite_dir=loaded.directory, run_label=run_label, seed=seed
            )
        except Exception as exc:  # preparation is benchmark-side: report it, never hide it
            result = result_for_case(case, loaded.suite_id, ResultStatus.ERROR, error=_prep_error(exc))
            return result.model_copy(update={"grade": grade_case(case, result)})
        if blocked is not None or backend is None:
            reason = blocked.reason if blocked else "no backend selected"
            remediation = blocked.remediation if blocked else "pass --api-url (running stack) or --in-process"
            result = blocked_case(item, reason, remediation)
        else:
            result = await backend.run_case(item)
        return result.model_copy(update={"grade": grade_case(case, result)})

    return await _bounded(plan.cases, one, concurrency)


async def run_scenarios(
    plan: Plan, backend: Backend | None, *, run_label: str, seed: int, concurrency: int, blocked: BenchBlocked | None
) -> list[DiscoveryResult]:
    async def one(entry: tuple[LoadedSuite, DiscoveryScenario]) -> DiscoveryResult:
        loaded, scenario = entry
        suite = loaded.suite
        assert isinstance(suite, DiscoverySuite)
        planted = [suite.defect(d) for d in scenario.truth.planted_defects]
        positive = scenario.label == DiscoveryLabel.POSITIVE
        try:
            item: ScenarioInput = build_scenario_input(
                scenario, suite, suite_dir=loaded.directory, run_label=run_label, seed=seed
            )
        except Exception as exc:  # preparation is benchmark-side: report it, never hide it
            stub = ScenarioInput(
                scenario=scenario,
                suite_id=suite.suite_id,
                invariants=[],
                planted=planted,
                run_label=run_label,
                seed=seed,
                defect_classes={d.id: d.defect_class for d in planted},
            )
            return scenario_result(stub, ResultStatus.ERROR, error=_prep_error(exc))
        if blocked is not None or backend is None:
            reason = blocked.reason if blocked else "no backend selected"
            remediation = blocked.remediation if blocked else "pass --api-url (running stack) or --in-process"
            result = blocked_scenario(item, reason, remediation)
        else:
            result = await backend.run_scenario(item)
        return grade_scenario(settle_refusal(scenario, result), planted, positive=positive)

    return await _bounded(plan.scenarios, one, concurrency)


def limitations_for(
    *,
    simulated: bool,
    case_results: Sequence[CaseResult],
    scenario_results: Sequence[DiscoveryResult],
    micro: Sequence[MicroBenchResult],
    complete: bool,
) -> list[str]:
    notes: list[str] = []
    if simulated:
        notes.append("SIMULATED: produced by a test backend; no number in this report is a measurement.")
    if not complete:
        notes.append("Partial selection (split/pattern/app/limit): the overall status cannot be PASS on a subset.")
    blocked_cases = [r for r in case_results if r.status == ResultStatus.BLOCKED]
    if blocked_cases:
        reasons = sorted({r.blocked_reason or "unknown" for r in blocked_cases})
        notes.append(f"{len(blocked_cases)} reproduction case(s) BLOCKED (excluded from rates): {'; '.join(reasons)}")
    blocked_scen = [r for r in scenario_results if r.status == ResultStatus.BLOCKED]
    if blocked_scen:
        reasons = sorted({r.blocked_reason or "unknown" for r in blocked_scen})
        notes.append(f"{len(blocked_scen)} discovery scenario(s) BLOCKED (excluded from rates): {'; '.join(reasons)}")
    if any(m.quick for m in micro):
        notes.append("Micro-benchmarks ran in quick mode (smoke test): their numbers are not measurements.")
    for m in micro:
        if m.status == "BLOCKED":
            notes.append(f"Micro-benchmark {m.name} BLOCKED: {m.reason}")
    notes.append(
        "Flaky cases use coin-flip oracles with 10 repetitions: a correct product falsely VERIFIES one with "
        "probability 2^-10 per case."
    )
    return notes


def assemble(
    *,
    config: RunConfig,
    plan: Plan,
    env: EnvironmentInfo,
    simulated: bool,
    started: datetime,
    finished: datetime,
    case_results: list[CaseResult],
    scenario_results: list[DiscoveryResult],
    micro: list[MicroBenchResult],
) -> BenchReport:
    """Pure assembly of a report from graded results (deterministic for the same inputs)."""
    repro = reproduction_metrics(case_results) if plan.cases else None
    disc = discovery_metrics(scenario_results) if plan.scenarios else None
    gates = evaluate_gates(
        summaries=plan.summaries,
        cases=[c for _, c in plan.cases],
        case_results=case_results,
        repro=repro,
        scenarios=[s for _, s in plan.scenarios],
        scenario_results=scenario_results,
        discovery=disc,
        micro=micro,
    )
    report = BenchReport(
        run_label=config.label(started),
        seed=config.seed,
        generated_at=finished,
        started_at=started,
        finished_at=finished,
        simulated=simulated,
        environment=env,
        selection=Selection(
            suites=[s.suite_id for s in plan.summaries],
            split=config.split,
            case_patterns=list(config.patterns),
            apps=list(config.apps),
            limit=config.limit,
            complete=plan.complete,
        ),
        suites=plan.summaries,
        reproduction=ReproductionSection(cases=case_results, metrics=repro) if repro is not None else None,
        discovery=DiscoverySection(scenarios=scenario_results, metrics=disc) if disc is not None else None,
        micro=micro,
        gates=gates,
        overall=overall_status(gates, selection_complete=plan.complete),
        limitations=limitations_for(
            simulated=simulated,
            case_results=case_results,
            scenario_results=scenario_results,
            micro=micro,
            complete=plan.complete,
        )
        + list(config.notes),
    )
    if config.baseline is not None and config.baseline.is_file():
        baseline = load_baseline(config.baseline)
        report = report.model_copy(
            update={"regressions": compare(extract_metrics(report), baseline, path=config.baseline.name)}
        )
    return report


async def run_benchmark(
    config: RunConfig,
    backend: Backend | None,
    *,
    suites: Sequence[LoadedSuite] | None = None,
    clock: Callable[[], datetime] = lambda: datetime.now(UTC),
    env: EnvironmentInfo | None = None,
) -> BenchReport:
    """Run the selected suites (and micro-benchmarks) and return the full report."""
    started = clock()
    run_label = config.label(started)
    plan = select(config, suites)
    # Host facts and the git commit are captured before anything runs: they describe the code that
    # ran, even when the checkout moves on during a long run.
    root: Path | None
    try:
        root = repo_root()
    except BackendUnavailableError:
        root = None
    environment_info = env or environment(
        backend=backend.name if backend is not None else "none",
        api_url=config.api_url,
        model_provider=config.model_provider,
        model=config.model,
        cache_state=config.cache_state,
        repo=root,
        probe_docker=config.probe_docker,
    )
    blocked: BenchBlocked | None = None
    opened = False
    if backend is not None and (plan.cases or plan.scenarios):
        try:
            await backend.open()
            opened = True
        except BenchBlocked as exc:
            blocked = exc
    try:
        case_results = await run_cases(
            plan, backend, run_label=run_label, seed=config.seed, concurrency=config.concurrency, blocked=blocked
        )
        scenario_results = await run_scenarios(
            plan, backend, run_label=run_label, seed=config.seed, concurrency=config.concurrency, blocked=blocked
        )
    finally:
        if opened and backend is not None:
            await backend.close()
    micro: list[MicroBenchResult] = []
    if config.micro:
        micro = await anyio.to_thread.run_sync(
            lambda: run_micro(config.micro, quick=config.micro_quick, engine_image=config.engine_image)
        )
    finished = clock()
    return assemble(
        config=config,
        plan=plan,
        env=environment_info,
        simulated=bool(backend is not None and backend.simulated),
        started=started,
        finished=finished,
        case_results=case_results,
        scenario_results=scenario_results,
        micro=micro,
    )
