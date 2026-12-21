# SPDX-License-Identifier: Apache-2.0
"""Comparison of a report against the stored baseline (``benchmarks/results/baseline.json``).

The baseline holds flat metric values (``null`` when that metric was never measured) and the
regression tolerance of every metric. A metric regresses when it moves in the bad direction by more
than its tolerance (absolute, or relative to the baseline value when ``relative`` is set). Metrics
without a baseline value are reported as ``NO_BASELINE``, never as passing.
"""

from __future__ import annotations

import json
from datetime import datetime
from pathlib import Path
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field

from bugclone_bench.results import BenchReport, Distribution, Rate, RegressionItem, RegressionSection
from bugclone_bench.version import BENCH_BASELINE_SCHEMA

Direction = Literal["higher_is_better", "lower_is_better"]


class Threshold(BaseModel):
    model_config = ConfigDict(extra="forbid")

    direction: Direction
    tolerance: float = Field(ge=0)
    relative: bool = False


class Baseline(BaseModel):
    model_config = ConfigDict(extra="forbid")

    schema_version: Literal["bugclone.bench-baseline.v1"] = BENCH_BASELINE_SCHEMA
    generated_at: datetime | None = None
    source: str = ""
    environment: dict[str, Any] = Field(default_factory=dict)
    notes: list[str] = Field(default_factory=list)
    thresholds: dict[str, Threshold] = Field(default_factory=dict)
    metrics: dict[str, float | None] = Field(default_factory=dict)


def _t(direction: Direction, tolerance: float, relative: bool = False) -> Threshold:
    return Threshold(direction=direction, tolerance=tolerance, relative=relative)


HIGHER: Direction = "higher_is_better"
LOWER: Direction = "lower_is_better"

#: Default regression tolerances (absolute for rates and counts, relative for times and throughput).
DEFAULT_THRESHOLDS: dict[str, Threshold] = {
    "reproduction.verified_rate": _t(HIGHER, 0.05),
    "reproduction.reproduction_rate": _t(HIGHER, 0.05),
    "reproduction.false_verified": _t(LOWER, 0.0),
    "reproduction.flaky_verified": _t(LOWER, 0.0),
    "reproduction.verdict_accuracy": _t(HIGHER, 0.05),
    "reproduction.fresh_replay": _t(HIGHER, 0.02),
    "reproduction.synthetic_share": _t(HIGHER, 0.05),
    "reproduction.reduction_ratio_rows.median": _t(HIGHER, 0.05),
    "reproduction.time_to_verified_s.median": _t(LOWER, 0.25, relative=True),
    "reproduction.time_to_verified_s.p95": _t(LOWER, 0.25, relative=True),
    "reproduction.setup_s.median": _t(LOWER, 0.25, relative=True),
    "reproduction.candidates_per_case.median": _t(LOWER, 0.25, relative=True),
    "reproduction.oracle_runs_per_case.median": _t(LOWER, 0.25, relative=True),
    "reproduction.canary_leaks": _t(LOWER, 0.0),
    "reproduction.tokens.median": _t(LOWER, 0.25, relative=True),
    "discovery.recall": _t(HIGHER, 0.05),
    "discovery.precision": _t(HIGHER, 0.05),
    "discovery.strict_false_positives": _t(LOWER, 0.0),
    "discovery.time_to_first_verified_s.median": _t(LOWER, 0.25, relative=True),
    "micro.engine.min_speedup_at_largest": _t(HIGHER, 0.20, relative=True),
    "micro.oracle.evaluations_per_s": _t(HIGHER, 0.30, relative=True),
    "micro.capsule.build_per_s": _t(HIGHER, 0.30, relative=True),
    "micro.capsule.inspect_per_s": _t(HIGHER, 0.30, relative=True),
    "micro.privacy.scan_mib_per_s": _t(HIGHER, 0.30, relative=True),
    "micro.privacy.leak_gate_mib_per_s": _t(HIGHER, 0.30, relative=True),
}


def _rate(r: Rate) -> float | None:
    return r.value


def _dist(d: Distribution, stat: str) -> float | None:
    value = getattr(d, stat)
    return None if value is None else float(value)


def extract_metrics(report: BenchReport) -> dict[str, float | None]:
    """Flat metric values of a report (``None`` = not measured)."""
    out: dict[str, float | None] = {}
    if report.reproduction is not None:
        m = report.reproduction.metrics
        measured = m.cases_total - m.blocked
        out.update(
            {
                "reproduction.verified_rate": _rate(m.verified_rate),
                "reproduction.reproduction_rate": _rate(m.reproduction_rate),
                "reproduction.false_verified": float(m.false_verified.numerator) if measured else None,
                "reproduction.flaky_verified": float(m.flaky_verified) if measured else None,
                "reproduction.verdict_accuracy": _rate(m.verdict_accuracy),
                "reproduction.fresh_replay": _rate(m.fresh_replay),
                "reproduction.synthetic_share": _rate(m.synthetic_share),
                "reproduction.reduction_ratio_rows.median": _dist(m.reduction_ratio_rows, "median"),
                "reproduction.time_to_verified_s.median": _dist(m.time_to_verified_s, "median"),
                "reproduction.time_to_verified_s.p95": _dist(m.time_to_verified_s, "p95"),
                "reproduction.setup_s.median": _dist(m.setup_s, "median"),
                "reproduction.candidates_per_case.median": _dist(m.candidates_per_case, "median"),
                "reproduction.oracle_runs_per_case.median": _dist(m.oracle_runs_per_case, "median"),
                "reproduction.canary_leaks": float(m.canary_leaks) if m.canaries_seeded else None,
                "reproduction.tokens.median": _dist(m.tokens, "median"),
            }
        )
    if report.discovery is not None:
        d = report.discovery.metrics
        measured_d = d.scenarios_total - d.blocked
        out.update(
            {
                "discovery.recall": _rate(d.recall),
                "discovery.precision": _rate(d.precision),
                "discovery.strict_false_positives": float(d.strict_false_positives) if measured_d else None,
                "discovery.time_to_first_verified_s.median": _dist(d.time_to_first_verified_s, "median"),
            }
        )
    for micro in report.micro:
        if micro.status != "OK" or micro.quick:
            continue
        for key, value in micro.metrics.items():
            out[f"micro.{micro.name}.{key}"] = float(value)
    return out


def load_baseline(path: Path) -> Baseline:
    return Baseline.model_validate(json.loads(path.read_text(encoding="utf-8")))


def compare(current: dict[str, float | None], baseline: Baseline, *, path: str) -> RegressionSection:
    thresholds = {**DEFAULT_THRESHOLDS, **baseline.thresholds}
    items: list[RegressionItem] = []
    for metric in sorted(thresholds):
        th = thresholds[metric]
        base = baseline.metrics.get(metric)
        cur = current.get(metric)
        item = RegressionItem(
            metric=metric,
            direction=th.direction,
            baseline=base,
            current=cur,
            tolerance=th.tolerance,
            relative=th.relative,
            status="NO_BASELINE",
        )
        if cur is None:
            item.status = "NOT_MEASURED" if base is not None else "NO_BASELINE"
            items.append(item)
            continue
        if base is None:
            items.append(item)
            continue
        delta = cur - base
        item.delta = round(delta, 6)
        allowed = th.tolerance * abs(base) if th.relative else th.tolerance
        worse = -delta if th.direction == HIGHER else delta
        if worse > allowed + 1e-12:
            item.status = "REGRESSION"
        elif worse < -(allowed + 1e-12):
            item.status = "IMPROVED"
        else:
            item.status = "OK"
        items.append(item)
    return RegressionSection(baseline_path=path, baseline_generated_at=baseline.generated_at, items=items)


def make_baseline(report: BenchReport, *, source: str, notes: list[str] | None = None) -> Baseline:
    env = report.environment
    current = extract_metrics(report)
    keys = sorted(set(DEFAULT_THRESHOLDS) | set(current))
    return Baseline(
        generated_at=report.generated_at,
        source=source,
        environment={
            "os": env.os,
            "machine": env.machine,
            "cpu_count": env.cpu_count,
            "memory_bytes": env.memory_bytes,
            "python": env.python,
            "backend": env.backend,
            "cache_state": env.cache_state,
            "git_commit": env.git_commit,
        },
        notes=list(notes or []),
        thresholds={},
        metrics={k: (None if current.get(k) is None else round(float(current[k] or 0.0), 6)) for k in keys},
    )
