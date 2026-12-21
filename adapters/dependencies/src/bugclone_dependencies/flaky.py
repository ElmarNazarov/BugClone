# SPDX-License-Identifier: Apache-2.0
"""Flaky / concurrency laboratory (FP-15, FT-11).

Runs ``N`` controlled attempts with fixed, reproducible variations (seed, timing jitter, order
permutation, bounded worker concurrency), and reports counts with a Wilson score interval. The
statistics are deliberately separate from the strict verdict: this module never declares
``VERIFIED_REPRODUCTION`` itself. A strict verdict can only come from an injected verifier (the
platform passes ``bugclone_oracle.aggregate_verification`` with fresh-sandbox results and a negative
control); without one the strict verdict is at most ``CANDIDATE``.
"""

from __future__ import annotations

import asyncio
import math
import random
import time
from collections import Counter
from collections.abc import Awaitable, Callable
from statistics import NormalDist
from typing import Any, Literal

from pydantic import Field, model_validator

from bugclone_domain.canonical import content_hash
from bugclone_domain.enums import OracleOutcome, Verdict
from bugclone_domain.models.common import StrictModel
from bugclone_domain.models.oracle import OracleResult
from bugclone_domain.models.platform import AttemptSummary, ExperimentResult

INVALID_SAMPLE_OUTCOMES = frozenset(
    {OracleOutcome.INFRA_ERROR, OracleOutcome.TIMEOUT, OracleOutcome.CANCELLED, OracleOutcome.POLICY_DENIED}
)


def wilson_interval(successes: int, n: int, confidence: float = 0.95) -> tuple[float, float]:
    """Wilson score interval for a binomial proportion (well-behaved for small ``n`` and p near 0/1)."""
    if n <= 0:
        return (0.0, 1.0)
    if not 0 <= successes <= n:
        raise ValueError("successes must be within [0, n]")
    if not 0 < confidence < 1:
        raise ValueError("confidence must be in (0, 1)")
    z = NormalDist().inv_cdf(1 - (1 - confidence) / 2)
    p = successes / n
    denom = 1 + z * z / n
    centre = (p + z * z / (2 * n)) / denom
    half = (z / denom) * math.sqrt(p * (1 - p) / n + z * z / (4 * n * n))
    lo = 0.0 if successes == 0 else max(0.0, centre - half)  # exact bounds at p = 0 / p = 1
    hi = 1.0 if successes == n else min(1.0, centre + half)
    return (lo, hi)


class FlakyLabConfig(StrictModel):
    attempts: int = Field(default=5, ge=1, le=100)
    base_seed: int = 0
    seeds: list[int] = Field(default_factory=list, description="Explicit per-attempt seeds (override base_seed)")
    max_jitter_ms: int = Field(default=0, ge=0, le=60_000)
    apply_jitter: bool = Field(default=True, description="Sleep the jitter before the attempt (timing variation)")
    vary_order: bool = False
    order_items: list[str] = Field(default_factory=list)
    concurrency: int = Field(default=1, ge=1, le=16, description="Worker limit for parallel attempts")
    confidence: float = Field(default=0.95, gt=0.5, lt=1.0)
    stop_after_infra_errors: int | None = Field(default=None, ge=1)

    @model_validator(mode="after")
    def _seeds(self) -> FlakyLabConfig:
        if self.seeds and len(self.seeds) != self.attempts:
            raise ValueError("when seeds are given there must be exactly one per attempt")
        if self.vary_order and len(self.order_items) < 2:
            raise ValueError("vary_order needs at least two order_items")
        return self


class AttemptContext(StrictModel):
    attempt: int
    seed: int
    jitter_ms: int = 0
    order: list[str] = Field(default_factory=list)


class AttemptOutcome(StrictModel):
    outcome: OracleOutcome
    duration_ms: int | None = None
    evidence_refs: list[str] = Field(default_factory=list)
    notes: list[str] = Field(default_factory=list)
    oracle_result: OracleResult | None = None
    parameters: dict[str, Any] = Field(default_factory=dict)


AttemptFn = Callable[[AttemptContext], Awaitable[AttemptOutcome]]
StrictVerdictFn = Callable[[list[AttemptOutcome]], Verdict | str]
ExperimentKind = Literal[
    "flaky_repeat", "fault_injection", "cross_browser", "event_order", "fix_compare", "differential"
]


def plan_attempts(config: FlakyLabConfig) -> list[AttemptContext]:
    """Deterministic attempt parameters: same config → same seeds, jitters and orders."""
    master = random.Random(config.base_seed)  # noqa: S311 - reproducible experiment parameters
    contexts: list[AttemptContext] = []
    for i in range(config.attempts):
        seed = config.seeds[i] if config.seeds else master.randrange(0, 2**31 - 1)
        rng = random.Random(seed)  # noqa: S311
        jitter = rng.randint(0, config.max_jitter_ms) if config.max_jitter_ms else 0
        order = list(config.order_items)
        if config.vary_order:
            rng.shuffle(order)
        contexts.append(AttemptContext(attempt=i + 1, seed=seed, jitter_ms=jitter, order=order))
    return contexts


def default_strict_verdict(outcomes: list[AttemptOutcome]) -> Verdict:
    """Conservative strict verdict without a negative control / reference: never VERIFIED."""
    valid = [o for o in outcomes if o.outcome not in INVALID_SAMPLE_OUTCOMES]
    matched = sum(1 for o in valid if o.outcome == OracleOutcome.MATCHED_FAILURE)
    if not valid:
        return Verdict.INCONCLUSIVE
    if matched == 0:
        return Verdict.NO_REPRODUCTION
    if matched < len(valid):
        return Verdict.FLAKY
    return Verdict.CANDIDATE


def statistical_verdict(matched: int, samples: int) -> str:
    if samples == 0:
        return "NO_VALID_SAMPLES"
    if matched == 0:
        return "NOT_OBSERVED"
    if matched == samples:
        return "CONSISTENT_FAILURE"
    return "INTERMITTENT_FAILURE"


async def run_flaky_experiment(
    *,
    experiment_id: str,
    case_id: str,
    attempt_fn: AttemptFn,
    config: FlakyLabConfig,
    profile_fingerprint: str,
    run_ids: list[str] | None = None,
    kind: ExperimentKind = "flaky_repeat",
    strict_verdict_fn: StrictVerdictFn | None = None,
    sleep: Callable[[float], Awaitable[None]] = asyncio.sleep,
) -> ExperimentResult:
    contexts = plan_attempts(config)
    sem = asyncio.Semaphore(config.concurrency)
    results: dict[int, AttemptOutcome] = {}
    durations: dict[int, int] = {}
    infra_errors = 0
    stop = asyncio.Event()
    started = time.monotonic()

    async def one(ctx: AttemptContext) -> None:
        nonlocal infra_errors
        async with sem:
            if stop.is_set():
                results[ctx.attempt] = AttemptOutcome(outcome=OracleOutcome.CANCELLED, notes=["stopped early"])
                return
            if config.apply_jitter and ctx.jitter_ms:
                await sleep(ctx.jitter_ms / 1000)
            t0 = time.monotonic()
            try:
                outcome = await attempt_fn(ctx)
            except Exception as exc:  # an attempt crash is an infrastructure fact, not a verdict
                outcome = AttemptOutcome(
                    outcome=OracleOutcome.INFRA_ERROR, notes=[f"attempt raised {type(exc).__name__}"]
                )
            durations[ctx.attempt] = (
                outcome.duration_ms if outcome.duration_ms is not None else int((time.monotonic() - t0) * 1000)
            )
            results[ctx.attempt] = outcome
            if outcome.outcome == OracleOutcome.INFRA_ERROR:
                infra_errors += 1
                if config.stop_after_infra_errors and infra_errors >= config.stop_after_infra_errors:
                    stop.set()

    await asyncio.gather(*(one(c) for c in contexts))
    ordered = [results[c.attempt] for c in contexts]
    counts = Counter(o.outcome.value for o in ordered)
    valid = [o for o in ordered if o.outcome not in INVALID_SAMPLE_OUTCOMES]
    matched = sum(1 for o in valid if o.outcome == OracleOutcome.MATCHED_FAILURE)
    samples = len(valid)
    interval = wilson_interval(matched, samples, config.confidence) if samples else None
    strict = (strict_verdict_fn or default_strict_verdict)(ordered)
    strict_value = strict.value if isinstance(strict, Verdict) else str(strict)
    blocked: list[str] = []
    if infra_errors:
        blocked.append(f"{infra_errors} attempt(s) ended with infrastructure errors and were excluded from samples")
    if stop.is_set():
        blocked.append("experiment stopped early after repeated infrastructure errors")
    if samples == 0:
        blocked.append("no valid samples")
    attempts = [
        AttemptSummary(
            attempt=c.attempt,
            seed=c.seed,
            outcome=o.outcome.value,
            duration_ms=durations.get(c.attempt, 0),
            evidence_refs=list(o.evidence_refs),
            parameters={"jitter_ms": c.jitter_ms, "order": c.order, **o.parameters},
        )
        for c, o in zip(contexts, ordered, strict=True)
    ]
    wall_ms = int((time.monotonic() - started) * 1000)
    fingerprint = content_hash({"profile": profile_fingerprint, "config": config.model_dump(mode="json")})
    return ExperimentResult(
        experiment_id=experiment_id,
        case_id=case_id,
        run_ids=list(run_ids or []),
        kind=kind,
        profile_fingerprint=fingerprint,
        strict_verdict=strict_value,
        attempts=attempts,
        match_count=matched,
        sample_count=samples,
        confidence_interval=interval,
        parameters={
            "config": config.model_dump(mode="json"),
            "outcome_counts": dict(sorted(counts.items())),
            "flake_rate": (matched / samples) if samples else None,
            "confidence_level": config.confidence,
            "statistical_verdict": statistical_verdict(matched, samples),
            "interval_method": "wilson",
        },
        blocked_reasons=blocked,
        cost={"wall_ms": wall_ms, "attempt_ms_total": sum(durations.values()), "attempts": len(contexts)},
    )
