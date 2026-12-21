# SPDX-License-Identifier: Apache-2.0
"""Engine micro-benchmark: Rust engine vs the pure-Python reference (NFR-11), through
``bugclone_engine.bench`` (container mode when ``BUGCLONE_ENGINE_IMAGE`` is set)."""

from __future__ import annotations

import os
from collections.abc import Iterator
from contextlib import contextmanager
from typing import Any

from bugclone_bench.results import MicroBenchResult

QUICK_SIZES = (2_000,)
FULL_SIZES = (10_000, 100_000)
ENV_IMAGE = "BUGCLONE_ENGINE_IMAGE"
ENV_BIN = "BUGCLONE_ENGINE_BIN"
REMEDIATION = (
    "build the engine image (`uv run python -m bugclone_engine.build --mode docker`) and set "
    "BUGCLONE_ENGINE_IMAGE=bugclone/engine:dev (or pass --engine-image), or set BUGCLONE_ENGINE_BIN"
)


@contextmanager
def _engine_image(image: str | None) -> Iterator[None]:
    if image is None:
        yield
        return
    previous = os.environ.get(ENV_IMAGE)
    os.environ[ENV_IMAGE] = image
    try:
        yield
    finally:
        if previous is None:
            os.environ.pop(ENV_IMAGE, None)
        else:
            os.environ[ENV_IMAGE] = previous


def runner_kind() -> str:
    """``container`` when the engine runs through ``docker run`` (each ``once`` call pays container start)."""
    return "container" if os.environ.get(ENV_IMAGE) and not os.environ.get(ENV_BIN) else "binary"


def summarize(report: dict[str, Any], *, quick: bool) -> MicroBenchResult:
    """Turn a ``bugclone_engine.bench.run`` report into a micro-benchmark result."""
    status = str(report.get("status", "ERROR"))
    if status == "BLOCKED":
        details = report.get("details") or {}
        return MicroBenchResult(
            name="engine",
            status="BLOCKED",
            quick=quick,
            reason=str(report.get("reason", "engine unavailable")),
            remediation=str(details.get("remediation") or REMEDIATION),
        )
    results: list[dict[str, Any]] = list(report.get("results") or [])
    if not results:
        return MicroBenchResult(
            name="engine", status="ERROR", quick=quick, reason="engine benchmark returned no results"
        )
    largest = max(int(r["rows"]) for r in results)
    at_largest = [r for r in results if int(r["rows"]) == largest]
    metrics: dict[str, float] = {
        "largest_rows": float(largest),
        "min_speedup_at_largest": float(min(float(r["speedup"]) for r in at_largest)),
        "min_speedup_roundtrip_at_largest": float(min(float(r["speedup_roundtrip"]) for r in at_largest)),
    }
    for r in results:
        key = f"{str(r['operation']).replace('.', '_')}_{int(r['rows'])}"
        metrics[f"speedup_{key}"] = float(r["speedup"])
        metrics[f"speedup_roundtrip_{key}"] = float(r["speedup_roundtrip"])
        metrics[f"rust_process_s_{key}"] = float(r["rust_process_s"])
        metrics[f"rust_roundtrip_s_{key}"] = float(r["rust_roundtrip_s"])
        metrics[f"python_s_{key}"] = float(r["python_s"])
    summary = report.get("summary") or {}
    return MicroBenchResult(
        name="engine",
        status="OK" if status == "OK" else "DISAGREEMENT",
        quick=quick,
        metrics=metrics,
        details={
            "engine_version": report.get("engine_version"),
            "meets_target_at_largest_size": bool(summary.get("meets_target_at_largest_size")),
            "all_agree": bool(summary.get("all_agree")),
            "method": report.get("method"),
            "runner": runner_kind(),
        },
        reason=None if status == "OK" else "Rust and Python results disagree",
    )


def run_engine(*, quick: bool, image: str | None = None, repeat: int | None = None) -> MicroBenchResult:
    from bugclone_engine import bench

    with _engine_image(image):
        report = bench.run(
            sizes=QUICK_SIZES if quick else FULL_SIZES,
            repeat=repeat if repeat is not None else (1 if quick else 3),
            timeout_s=600.0,
        )
        return summarize(report, quick=quick)
