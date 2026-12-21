# SPDX-License-Identifier: Apache-2.0
"""Report rendering golden tests, committed JSON schema drift, and baseline comparison.

Regenerate the golden files after an intended rendering change with
``BUGCLONE_BENCH_UPDATE_GOLDEN=1 uv run python -m pytest benchmarks/runner/tests/test_report.py``.
"""

from __future__ import annotations

import json
import os
from pathlib import Path

import pytest

from bugclone_bench.baseline import (
    DEFAULT_THRESHOLDS,
    Baseline,
    Threshold,
    compare,
    extract_metrics,
    load_baseline,
    make_baseline,
)
from bugclone_bench.metrics import reproduction_metrics
from bugclone_bench.paths import baseline_path, schemas_dir
from bugclone_bench.report import _repro_metrics, render_markdown, report_json
from bugclone_bench.results import BenchReport, CaseResult, MicroBenchResult, ResultStatus
from bugclone_bench.runner import RunConfig, run_benchmark
from bugclone_bench.schema import BASELINE_SCHEMA_FILE, SCHEMA_FILE, baseline_schema_text, report_schema_text
from bugclone_bench.suite import CaseFlags, Category, Label, Split
from bugclone_domain.enums import Verdict

from .conftest import FIXED_START, FakeBackend, fixed_env

GOLDEN = Path(__file__).parent / "golden"
UPDATE = os.environ.get("BUGCLONE_BENCH_UPDATE_GOLDEN") == "1"
GOLDEN_CASES = [
    "order-overshipment--base",
    "order-trigger-removed--raised-quantity",
    "order-flaky-coinflip",
    "order-missing-service",
    "order-unknown-vague",
    "order-privacy-canary--log",
    "wh-allocation--model-based-s1",
    "wh-buyer-expected--s1",
    "wh-transient-fault--s1",
]


def golden_baseline() -> Baseline:
    return Baseline.model_validate(json.loads((GOLDEN / "baseline.json").read_text(encoding="utf-8")))


async def golden_report(tmp_path: Path) -> BenchReport:
    baseline_file = tmp_path / "baseline.json"
    baseline_file.write_text((GOLDEN / "baseline.json").read_text(encoding="utf-8"), encoding="utf-8")
    config = RunConfig(patterns=GOLDEN_CASES, seed=7, run_label="golden", baseline=baseline_file, probe_docker=False)
    report = await run_benchmark(
        config,
        FakeBackend(errors={"order-missing-service"}),
        clock=lambda: FIXED_START,
        env=fixed_env(),
    )
    micro = [
        MicroBenchResult(name="oracle", status="OK", metrics={"evaluations_per_s": 2000.0, "batch": 500.0}),
        MicroBenchResult(
            name="engine", status="BLOCKED", reason="engine unavailable", remediation="build the engine image"
        ),
    ]
    report = report.model_copy(update={"micro": micro})
    return report.model_copy(
        update={"regressions": compare(extract_metrics(report), golden_baseline(), path="baseline.json")}
    )


def check_golden(name: str, text: str) -> None:
    path = GOLDEN / name
    if UPDATE:
        path.write_text(text, encoding="utf-8", newline="\n")
    assert path.read_text(encoding="utf-8") == text, f"{name} differs; see the module docstring to regenerate"


@pytest.mark.req("FP-29", "G-08")
async def test_markdown_report_matches_golden(tmp_path: Path) -> None:
    report = await golden_report(tmp_path)
    markdown = render_markdown(report)
    check_golden("report.md", markdown)
    for heading in (
        "## Release gates",
        "## BugCloneBench",
        "## BugCloneDiscoveryBench",
        "## Comparison with the baseline",
    ):
        assert heading in markdown
    assert "SIMULATED" in markdown


@pytest.mark.req("FP-29", "G-08")
async def test_json_report_matches_golden_and_round_trips(tmp_path: Path) -> None:
    report = await golden_report(tmp_path)
    text = report_json(report)
    check_golden("report.json", text)
    assert BenchReport.model_validate_json(text) == report


@pytest.mark.req("FP-29", "G-08")
def test_false_verified_breakdown_is_not_a_metrics_table_row() -> None:
    """Regression for 11660b40f94f: the per-label false-VERIFIED bullets followed the last table row with no blank
    line, so Markdown renderers folded them into the metrics table."""
    results = [
        CaseResult(
            case_id=f"{label.value}-1",
            template_id="t",
            suite_id="s",
            app="demo-order-system",
            category=Category.BUSINESS_INVARIANT,
            label=label,
            split=Split.CORE,
            flags=CaseFlags(),
            expected_verdicts=[Verdict.NO_REPRODUCTION],
            status=ResultStatus.COMPLETED,
            verdict=Verdict.VERIFIED_REPRODUCTION if label == Label.NEGATIVE else Verdict.NO_REPRODUCTION,
        )
        for label in (Label.NEGATIVE, Label.INFRA)
    ]
    metrics = reproduction_metrics(results)
    assert metrics.false_verified_by_label
    lines = _repro_metrics(metrics)
    first_bullet = next(i for i, line in enumerate(lines) if line.startswith("- False VERIFIED on"))
    assert lines[first_bullet - 1] == ""
    assert lines[first_bullet - 2].startswith("| ")
    bullets = [line for line in lines if line.startswith("- False VERIFIED on")]
    assert "- False VERIFIED on `negative` cases: 100.0% (1/1)" in bullets
    assert all(lines[first_bullet + i] == bullet for i, bullet in enumerate(bullets))
    # Without a breakdown there is no stray blank line between the table and the summary paragraph.
    empty = _repro_metrics(reproduction_metrics([]))
    summary = next(i for i, line in enumerate(empty) if line.startswith("Flaky cases VERIFIED:"))
    assert empty[summary - 1] == "" and empty[summary - 2].startswith("| ")
    assert not any(line.startswith("- False VERIFIED on") for line in empty)


@pytest.mark.req("FP-29")
def test_committed_schemas_are_current() -> None:
    assert (schemas_dir() / SCHEMA_FILE).read_text(encoding="utf-8") == report_schema_text()
    assert (schemas_dir() / BASELINE_SCHEMA_FILE).read_text(encoding="utf-8") == baseline_schema_text()


@pytest.mark.req("FP-29", "FT-25")
def test_regression_comparison_statuses() -> None:
    baseline = Baseline(
        metrics={
            "reproduction.verified_rate": 0.80,
            "reproduction.false_verified": 0.0,
            "reproduction.time_to_verified_s.median": 100.0,
            "micro.oracle.evaluations_per_s": 1000.0,
            "discovery.recall": 0.7,
        },
        thresholds={"custom.metric": Threshold(direction="higher_is_better", tolerance=0.0)},
    )
    current = {
        "reproduction.verified_rate": 0.70,  # dropped more than 0.05
        "reproduction.false_verified": 0.0,
        "reproduction.time_to_verified_s.median": 120.0,  # +20% within the 25% relative tolerance
        "micro.oracle.evaluations_per_s": 2000.0,  # doubled
        "discovery.recall": None,
        "custom.metric": 1.0,
    }
    section = compare(current, baseline, path="b.json")
    status = {i.metric: i.status for i in section.items}
    assert status["reproduction.verified_rate"] == "REGRESSION"
    assert status["reproduction.false_verified"] == "OK"
    assert status["reproduction.time_to_verified_s.median"] == "OK"
    assert status["micro.oracle.evaluations_per_s"] == "IMPROVED"
    assert status["discovery.recall"] == "NOT_MEASURED"
    assert status["custom.metric"] == "NO_BASELINE"
    assert [i.metric for i in section.regressions] == ["reproduction.verified_rate"]
    assert compare({"reproduction.false_verified": 1.0}, baseline, path="b").regressions[0].metric == (
        "reproduction.false_verified"
    )


@pytest.mark.req("FP-29", "NFR-11")
def test_committed_baseline_is_measured_and_complete() -> None:
    baseline = load_baseline(baseline_path())
    assert set(DEFAULT_THRESHOLDS) <= set(baseline.metrics)
    for key in ("micro.oracle.evaluations_per_s", "micro.capsule.build_per_s", "micro.privacy.scan_mib_per_s"):
        value = baseline.metrics[key]
        assert value is not None and value > 0, key
    assert baseline.metrics["micro.engine.min_speedup_at_largest"] is not None
    stack = [k for k in baseline.metrics if k.startswith(("reproduction.", "discovery."))]
    assert stack and all(baseline.metrics[k] is None for k in stack), "stack metrics are measured in wave 3"
    assert baseline.notes


@pytest.mark.req("FP-29")
async def test_make_baseline_skips_quick_and_failed_micro(tmp_path: Path) -> None:
    report = await golden_report(tmp_path)
    quick = MicroBenchResult(name="privacy", status="OK", quick=True, metrics={"scan_mib_per_s": 9.0})
    report = report.model_copy(update={"micro": [*report.micro, quick]})
    baseline = make_baseline(report, source="golden.json")
    assert baseline.metrics["micro.oracle.evaluations_per_s"] == 2000.0
    assert baseline.metrics.get("micro.privacy.scan_mib_per_s") is None
    assert "micro.engine.min_speedup_at_largest" in baseline.metrics
    assert baseline.metrics["micro.engine.min_speedup_at_largest"] is None
