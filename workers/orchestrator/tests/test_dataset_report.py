# SPDX-License-Identifier: Apache-2.0
"""The dataset report of a reproduce run (FR-35).

It states counts, iterations, cache hits, minimization coverage, the oracle outcome of every
candidate and its limitations; it never claims more reduction than was tested.
"""

from __future__ import annotations

from typing import Any

import pytest

from bugclone_domain.enums import Verdict


async def _verified_run(stack: Any) -> str:
    project = await stack.project()
    source = await stack.source(project, stack.repo.bugged_sha)
    case = await stack.case(project, source)
    plan_id, _ = await stack.submit_plan(case)
    run_id = await stack.start_run(case, plan_id=plan_id)
    await stack.drain()
    assert (await stack.run(run_id))["verdict"] == Verdict.VERIFIED_REPRODUCTION.value, await stack.explain(run_id)
    return run_id


@pytest.mark.req("FR-35")
async def test_the_dataset_report_states_counts_iterations_cache_hits_coverage_and_limitations(
    stack_factory: Any,
) -> None:
    async with stack_factory() as stack:
        run_id = await _verified_run(stack)
        datasets = await stack.get(f"/runs/{run_id}/datasets")
        assert datasets["run_id"] == run_id
        report = datasets["report"]

        # counts before and after the reduction
        assert 0 < report["final_rows"] < report["baseline_rows"], report
        assert 0 < report["final_bytes"] < report["baseline_bytes"], report
        assert report["reduction_ratio"] == pytest.approx(report["final_rows"] / report["baseline_rows"], abs=1e-5)

        # iterations, cache hits and the oracle outcome of every candidate
        candidates = report["candidates"]
        assert candidates and all("oracle_outcome" in c and "cache_hit" in c for c in candidates), candidates
        reductions = [c for c in candidates if c["origin"] == "reduction"]
        assert report["iterations"] >= 1 and len(reductions) >= report["iterations"], report
        assert isinstance(report["cache_hits"], int) and report["cache_hits"] >= 0
        accepted = [c for c in candidates if c["accepted"]]
        assert accepted[-1]["row_count"] == report["final_rows"]
        assert all(c["oracle_outcome"] == "MATCHED_FAILURE" for c in accepted)

        # minimization coverage: 1-minimal only when every single removal was tested
        coverage = report["coverage"]
        assert coverage["tested_removals"] <= coverage["total_removals"]
        assert coverage["one_minimal"] == (coverage["tested_removals"] == coverage["total_removals"])
        assert (report["status"] == "one_minimal") == coverage["one_minimal"], report

        # limitations are always reported (empty when nothing was left out)
        assert isinstance(report["limitations"], list)
        assert isinstance(report["unsupported_constraints"], list)
