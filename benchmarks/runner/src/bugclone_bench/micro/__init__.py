# SPDX-License-Identifier: Apache-2.0
"""Micro-benchmarks that run without the BugClone stack: engine (NFR-11), oracle evaluation,
capsule build/inspect and privacy scanning. ``quick`` mode is a smoke test, never a measurement."""

from __future__ import annotations

from collections.abc import Callable, Iterable

from bugclone_bench.results import MicroBenchResult

MICRO_NAMES: tuple[str, ...] = ("engine", "oracle", "capsule", "privacy")


def _engine(quick: bool, image: str | None) -> MicroBenchResult:
    from bugclone_bench.micro.engine import run_engine

    return run_engine(quick=quick, image=image)


def _oracle(quick: bool, image: str | None) -> MicroBenchResult:
    from bugclone_bench.micro.oracle import run_oracle

    return run_oracle(quick=quick)


def _capsule(quick: bool, image: str | None) -> MicroBenchResult:
    from bugclone_bench.micro.capsule import run_capsule

    return run_capsule(quick=quick)


def _privacy(quick: bool, image: str | None) -> MicroBenchResult:
    from bugclone_bench.micro.privacy import run_privacy

    return run_privacy(quick=quick)


RUNNERS: dict[str, Callable[[bool, str | None], MicroBenchResult]] = {
    "engine": _engine,
    "oracle": _oracle,
    "capsule": _capsule,
    "privacy": _privacy,
}


def run_micro(
    names: Iterable[str] = MICRO_NAMES, *, quick: bool = False, engine_image: str | None = None
) -> list[MicroBenchResult]:
    """Run the named micro-benchmarks (synchronously; the engine bench drives its own event loop)."""
    results: list[MicroBenchResult] = []
    for name in names:
        if name not in RUNNERS:
            raise ValueError(f"unknown micro-benchmark {name!r}; choose from {', '.join(MICRO_NAMES)}")
        try:
            results.append(RUNNERS[name](quick, engine_image))
        except Exception as exc:  # a crashing benchmark is reported, never hidden
            results.append(
                MicroBenchResult(name=name, status="ERROR", quick=quick, reason=f"{exc.__class__.__name__}: {exc}")
            )
    return results


__all__ = ["MICRO_NAMES", "run_micro"]
