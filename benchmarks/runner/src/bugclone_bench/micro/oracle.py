# SPDX-License-Identifier: Apache-2.0
"""Oracle evaluation throughput: compile + evaluate the benchmark's over-shipment oracle against
synthetic failing and passing receipts (``bugclone_oracle.testing`` builders, no sandbox)."""

from __future__ import annotations

from bugclone_bench.loader import load_oracle
from bugclone_bench.micro.common import measure, rate
from bugclone_bench.results import MicroBenchResult
from bugclone_domain.enums import OracleOutcome
from bugclone_domain.models.oracle import ExecutionReceipt
from bugclone_oracle import DefaultOracleEvaluator, compile_oracle
from bugclone_oracle.testing import http_obs, make_receipt, sql_obs

ORACLE = "benchmarks/suites/bugclone-bench/oracles/order-overshipment.yaml"


def receipt(shipped: int, run_index: int) -> ExecutionReceipt:
    """Receipt of one synthetic replay of the over-shipment oracle (order 1042, ordered 15)."""
    before = {"id": 1042, "status": "open", "ordered": 15, "shipped": 12}
    after = {"id": 1042, "status": "open", "ordered": 15, "shipped": shipped}
    return make_receipt(
        run_id=f"bench-run-{run_index}",
        http=[
            http_obs("get_order", 200, before, phase="setup", path="/orders/1042", operation_id="get_order"),
            http_obs(
                "ship_order",
                200,
                {"id": 1042, "shipped": shipped},
                method="POST",
                path="/orders/1042/ship",
                operation_id="ship_order",
            ),
            http_obs("get_order", 200, after, phase="observe", path="/orders/1042", operation_id="get_order"),
        ],
        sql=[sql_obs("order_totals", [{"id": 1042, "ordered": 15, "shipped": shipped}])],
        reached_actions=1,
        total_actions=1,
    )


def run_oracle(*, quick: bool) -> MicroBenchResult:
    spec = load_oracle(ORACLE)
    evaluator = DefaultOracleEvaluator()
    batch = 50 if quick else 500
    repeat = 1 if quick else 5
    receipts = [receipt(18 if i % 2 == 0 else 15, i) for i in range(batch)]

    def evaluate_batch() -> list[OracleOutcome]:
        return [evaluator.evaluate_sync(spec, r, None, run_index=i + 1).outcome for i, r in enumerate(receipts)]

    compile_timing, _ = measure(lambda: compile_oracle(spec), repeat=repeat * 10)
    timing, outcomes = measure(evaluate_batch, repeat=repeat)
    expected = [OracleOutcome.MATCHED_FAILURE if i % 2 == 0 else OracleOutcome.PASS for i in range(batch)]
    if outcomes != expected:
        wrong = sum(1 for a, b in zip(outcomes, expected, strict=True) if a != b)
        return MicroBenchResult(
            name="oracle",
            status="ERROR",
            quick=quick,
            reason=f"{wrong} of {batch} synthetic receipts were evaluated to an unexpected outcome",
        )
    return MicroBenchResult(
        name="oracle",
        status="OK",
        quick=quick,
        metrics={
            "evaluations_per_s": round(rate(batch, timing.median_s), 3),
            "compiles_per_s": round(compile_timing.per_second, 3),
            "batch": float(batch),
        },
        details={"oracle": ORACLE, "receipts": "half failing (shipped 18/15), half passing (15/15)"},
    )
