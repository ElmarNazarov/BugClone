# SPDX-License-Identifier: Apache-2.0
"""End-to-end run of small suite selections through a simulated backend (no stack)."""

from __future__ import annotations

from pathlib import Path

import pytest

from bugclone_bench.backends.base import BenchBlocked, scenario_result
from bugclone_bench.inputs import CaseInput, ScenarioInput
from bugclone_bench.loader import LoadedSuite
from bugclone_bench.report import render_markdown, write_report
from bugclone_bench.results import BenchReport, GateStatus, ResultStatus
from bugclone_bench.runner import RunConfig, run_benchmark
from bugclone_bench.suite import ReproductionSuite
from bugclone_domain.enums import ErrorCode

from .conftest import FIXED_START, FakeBackend, fixed_env

SMALL = [
    "order-overshipment--base",
    "order-overshipment--scale-5",
    "order-trigger-removed--raised-quantity",
    "order-flaky-coinflip",
    "order-missing-service",
    "order-unknown-vague",
    "order-privacy-canary--log",
    "invoice-null-discount--base",
    "invoice-fixed--synthetic",
    "wh-allocation--model-based-s1",
    "wh-clean--s1",
    "wh-ai-proposed-rule--s1",
    "wh-transient-fault--s1",
]


def config(**overrides) -> RunConfig:
    base = {"patterns": list(SMALL), "seed": 42, "run_label": "e2e", "probe_docker": False, "concurrency": 3}
    base.update(overrides)
    return RunConfig(**base)


async def run(backend, **overrides) -> BenchReport:
    return await run_benchmark(config(**overrides), backend, clock=lambda: FIXED_START, env=fixed_env())


@pytest.mark.req("FP-29", "FT-25", "BD-22")
async def test_correct_simulated_product_has_no_false_verified(tmp_path: Path, repro_suite: LoadedSuite) -> None:
    backend = FakeBackend()
    report = await run(backend)
    assert backend.opened and backend.closed
    assert report.simulated and report.environment.backend == "fake"
    assert report.reproduction is not None and report.discovery is not None
    assert isinstance(repro_suite.suite, ReproductionSuite)
    in_suite_order = [c.id for c in repro_suite.suite.expand() if c.id in SMALL]
    assert [c.case_id for c in report.reproduction.cases] == in_suite_order, "results keep the suite order"
    m = report.reproduction.metrics
    assert m.cases_total == 9 and m.blocked == 0
    assert m.verified_rate.value == 1.0
    assert m.false_verified.numerator == 0 and m.false_verified.denominator == 5
    assert m.verdict_accuracy.value == 1.0 and m.signature_accuracy.value == 1.0
    assert m.minimal_rows_accuracy.value == 1.0
    assert m.canaries_seeded >= 1 and m.canary_leaks == 0
    assert all(c.grade.verdict_correct for c in report.reproduction.cases)
    d = report.discovery.metrics
    assert d.recall.value == 1.0 and d.strict_false_positives == 0
    gates = {g.id: g for g in report.gates}
    assert gates["core.false_verified"].status == GateStatus.PASS
    assert gates["discovery.strict_false_positives"].status == GateStatus.PASS
    assert report.overall == "INCOMPLETE", "a partial selection can never PASS"
    json_path, md_path = write_report(report, tmp_path, stem=report.run_label)
    assert BenchReport.model_validate_json(json_path.read_text(encoding="utf-8")) == report
    assert "SIMULATED" in md_path.read_text(encoding="utf-8")


@pytest.mark.req("FT-25", "DT-18", "T-12")
async def test_injected_false_verified_and_false_finding_fail_the_release() -> None:
    backend = FakeBackend(false_verified={"order-trigger-removed--raised-quantity"}, false_findings={"wh-clean--s1"})
    report = await run(backend)
    assert report.reproduction is not None and report.discovery is not None
    assert report.reproduction.metrics.false_verified.numerator == 1
    assert report.discovery.metrics.strict_false_positives == 1
    gates = {g.id: g for g in report.gates}
    assert gates["core.false_verified"].status == GateStatus.FAIL
    assert gates["discovery.strict_false_positives"].status == GateStatus.FAIL
    assert report.overall == "FAIL"
    decoy = next(c for c in report.reproduction.cases if c.case_id == "order-trigger-removed--raised-quantity")
    assert decoy.grade.false_verified
    assert "FALSE VERIFIED" in render_markdown(report)


@pytest.mark.req("FP-29", "NFR-24")
async def test_blocked_errors_and_leaks_are_reported_not_hidden() -> None:
    backend = FakeBackend(
        blocked={"order-overshipment--base"}, errors={"invoice-null-discount--base"}, leak={"order-privacy-canary--log"}
    )
    report = await run(backend)
    assert report.reproduction is not None
    statuses = {c.case_id: c.status for c in report.reproduction.cases}
    assert statuses["order-overshipment--base"] == ResultStatus.BLOCKED
    assert statuses["invoice-null-discount--base"] == ResultStatus.ERROR
    m = report.reproduction.metrics
    assert m.blocked == 1 and m.errored == 1 and m.canary_leaks >= 1
    gates = {g.id: g for g in report.gates}
    assert gates["core.canary_leakage"].status == GateStatus.FAIL
    assert any("BLOCKED" in note for note in report.limitations)


class RefusingBackend:
    name = "refusing"
    simulated = True

    def __init__(self) -> None:
        self.calls = 0

    async def open(self) -> None:
        raise BenchBlocked("stack not reachable", "start the stack")

    async def run_case(self, item: CaseInput):  # pragma: no cover - never called when open() refuses
        self.calls += 1
        raise AssertionError("must not run")

    async def run_scenario(self, item: ScenarioInput):  # pragma: no cover
        self.calls += 1
        raise AssertionError("must not run")

    async def close(self) -> None:  # pragma: no cover
        raise AssertionError("not opened")


@pytest.mark.req("FP-29")
async def test_backend_refusal_blocks_every_item_with_remediation() -> None:
    backend = RefusingBackend()
    report = await run(backend)
    assert backend.calls == 0
    assert report.reproduction is not None and report.discovery is not None
    items = [*report.reproduction.cases, *report.discovery.scenarios]
    assert items and all(i.status == ResultStatus.BLOCKED for i in items)
    assert all(i.remediation == "start the stack" for i in items)
    assert all(g.status != GateStatus.PASS or g.id.endswith("corpus") for g in report.gates)


@pytest.mark.req("FP-29", "T-09")
async def test_runs_are_deterministic_for_the_same_seed_and_clock() -> None:
    first = await run(FakeBackend())
    second = await run(FakeBackend())
    assert first.model_dump_json() == second.model_dump_json()


@pytest.mark.req("FP-29")
async def test_environment_is_captured_before_the_suites_run(monkeypatch: pytest.MonkeyPatch) -> None:
    """Host facts and the git commit describe the code that ran, not the tree when the report is
    written: a long run can outlive later commits in the same checkout."""
    from bugclone_bench import runner

    events: list[str] = []

    class Recording(FakeBackend):
        async def open(self) -> None:
            events.append("open")
            await super().open()

    def capture(**kwargs: object) -> object:
        events.append("environment")
        return fixed_env()

    monkeypatch.setattr(runner, "environment", capture)
    await run_benchmark(config(patterns=["order-overshipment--base"]), Recording(), clock=lambda: FIXED_START)
    assert events[:2] == ["environment", "open"]


class TypedRefusals(FakeBackend):
    """The product refuses every listed scenario with a typed VALIDATION_FAILED (or a 5xx)."""

    def __init__(self, refused: set[str], server_errors: set[str] | None = None) -> None:
        super().__init__()
        self.refused = refused
        self.server_errors = server_errors or set()

    async def run_scenario(self, item: ScenarioInput):
        scenario = item.scenario
        if scenario.id in self.server_errors:
            self.seen.append(scenario.id)
            return scenario_result(item, ResultStatus.ERROR, error="source rejected: INTERNAL (HTTP 500)")
        if scenario.id in self.refused:
            self.seen.append(scenario.id)
            return scenario_result(
                item,
                ResultStatus.ERROR,
                campaign_status="FAILED",
                stop_reason="VALIDATION_FAILED: the app manifest declares no OpenAPI document",
                error="campaign ended FAILED: VALIDATION_FAILED: the app manifest declares no OpenAPI document",
                refusal_code=ErrorCode.VALIDATION_FAILED,
            )
        return await super().run_scenario(item)


@pytest.mark.req("BD-22", "DT-18")
async def test_expected_typed_refusal_answers_an_infra_scenario_but_never_counts_as_recall() -> None:
    patterns = [
        "revenue-no-surface--s1",
        "revenue-no-surface--s2",
        "wh-unavailable-source",
        "wh-clean--s1",
        "wh-allocation--model-based-s1",
    ]
    backend = TypedRefusals(
        refused={"revenue-no-surface--s1", "wh-clean--s1", "wh-allocation--model-based-s1"},
        server_errors={"wh-unavailable-source", "revenue-no-surface--s2"},
    )
    report = await run(backend, patterns=patterns)
    assert report.discovery is not None
    by_id = {s.scenario_id: s for s in report.discovery.scenarios}
    answered = by_id["revenue-no-surface--s1"]
    assert answered.status == ResultStatus.COMPLETED and answered.error is None
    assert answered.refusal and "VALIDATION_FAILED" in answered.refusal
    for still_error in (
        "wh-clean--s1",
        "wh-allocation--model-based-s1",
        "wh-unavailable-source",
        "revenue-no-surface--s2",
    ):
        assert by_id[still_error].status == ResultStatus.ERROR, still_error
        assert by_id[still_error].refusal is None
    m = report.discovery.metrics
    assert m.errored == 4 and m.completed == 1
    assert m.recall.numerator == 0 and m.strict_false_positives == 0
    assert all(not s.confirmed_defects for s in report.discovery.scenarios)
    assert "expected refusal" in render_markdown(report)
