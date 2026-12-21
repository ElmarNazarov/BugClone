# SPDX-License-Identifier: Apache-2.0
"""ReproduceWorkflow end to end with the runner/engine doubles and the real oracle (Master §7.2-7.6)."""

from __future__ import annotations

import dataclasses
from dataclasses import dataclass
from typing import Any

import pytest
import yaml
from orch_testkit import DEMO_DIR, FAST_CONFIG, FakeEngine, FakeRunner, demo_trigger_holds, predicate_truth
from sqlalchemy import func, select

from bugclone_api.db.models import ActivityReceipt, Capsule, OracleRun, Sandbox
from bugclone_domain.enums import RunStatus, Verdict
from bugclone_domain.models.dataset import DatasetSchema, Fixture, RowRef
from bugclone_domain.models.engine import (
    CandidateGenerateInput,
    CandidateGenerateResult,
    GenerationProvenance,
    GraphClosureResult,
)
from bugclone_domain.models.oracle import OracleSpec
from bugclone_engine import reference as engine_reference
from bugclone_orchestrator.datasets import witness_ids


async def _reproduce(stack: Any) -> tuple[str, str, str]:
    project = await stack.project()
    source = await stack.source(project, stack.repo.bugged_sha)
    case = await stack.case(project, source)
    plan_id, _ = await stack.submit_plan(case)
    run_id = await stack.start_run(case, plan_id=plan_id)
    await stack.drain()
    return project, case, run_id


@pytest.mark.req("FR-20", "FR-21", "FR-22", "FR-24", "FR-25", "T-11", "T-12")
async def test_reproduce_verifies_minimal_dataset_and_packages_a_capsule(stack_factory: Any) -> None:
    async with stack_factory() as stack:
        _, _, run_id = await _reproduce(stack)
        run = await stack.run(run_id)
        assert run["status"] == RunStatus.COMPLETED.value, await stack.explain(run_id)
        assert run["verdict"] == Verdict.VERIFIED_REPRODUCTION.value, await stack.explain(run_id)
        report = await stack.get(f"/runs/{run_id}/report")
        dataset = await stack.get(f"/runs/{run_id}/datasets")
        assert dataset["report"]["status"] == "one_minimal"
        assert dataset["report"]["final_rows"] < 10
        async with stack.ctx.database.session() as session:
            capsule = (await session.execute(select(Capsule).where(Capsule.run_id == run_id))).scalar_one()
            assert capsule.capsule_artifact_id is not None, await stack.explain(run_id)
            assert capsule.manifest_hash
            oracle_runs = (
                await session.execute(select(func.count()).select_from(OracleRun).where(OracleRun.run_id == run_id))
            ).scalar_one()
            assert oracle_runs >= 5
            sandboxes = (await session.execute(select(Sandbox).where(Sandbox.run_id == run_id))).scalars().all()
            assert sandboxes and all(s.cleanup_state == "CLEANED" for s in sandboxes)
        assert isinstance(stack.runner, FakeRunner) and not stack.runner.live
        assert isinstance(stack.engine, FakeEngine) and "closure" in stack.engine.calls
        assert report is not None


@pytest.mark.req("FR-39", "T-19")
async def test_receipts_make_completed_activities_idempotent(stack_factory: Any) -> None:
    async with stack_factory() as stack:
        _, _, run_id = await _reproduce(stack)
        async with stack.ctx.database.session() as session:
            keys = (
                (await session.execute(select(ActivityReceipt.logical_key).where(ActivityReceipt.run_id == run_id)))
                .scalars()
                .all()
            )
        assert len(keys) == len(set(keys))
        assert any(k.startswith("eval:verify:") for k in keys)
        assert any(k.startswith("provision:") for k in keys)


@dataclass
class SynthesizingEngine(FakeEngine):
    """Engine double whose targeted generation behaves like the real solver on the demo trigger: it
    invents its own keys (order 1, ordered 676, shipped 671), and given a base fixture it reports the
    truth of the predicates on that base without changing it."""

    ordered: int = 676
    shipped: int = 671
    ignore_rules: bool = False
    order_id: int = 1042

    async def generate(self, request: CandidateGenerateInput) -> CandidateGenerateResult:
        if request.strategy != "targeted":
            return await super().generate(request)
        self.calls.append("generate:targeted")
        if request.base_fixture is not None:
            fixture = request.base_fixture
            orders = fixture.tables.get("public.orders", [])
            holds = demo_trigger_holds(fixture) and any(o["id"] == self.order_id for o in orders)
        else:
            fixture = Fixture(
                tables={
                    "public.customers": [
                        {
                            "id": 1,
                            "name": "Synthetic name 1",
                            "contact_email": "user1@example.test",
                            "region": "north",
                            "created_at": "2024-07-01",
                        }
                    ],
                    "public.products": [{"id": 1, "sku": "sku-1", "name": "Synthetic name 1", "unit_price": "5.00"}],
                    "public.orders": [
                        {
                            "id": 1,
                            "customer_id": 1,
                            "product_id": 1,
                            "ordered_quantity": self.ordered,
                            "status": "open",
                            "placed_at": "2024-05-16",
                        }
                    ],
                    "public.shipments": [
                        {"id": 1, "order_id": 1, "quantity": self.shipped, "shipped_at": "2024-01-01T08:52:35+00:00"}
                    ],
                }
            )
            holds = demo_trigger_holds(fixture)
        satisfied, unsatisfied = predicate_truth(request, fixture, holds)
        if self.ignore_rules:  # a solver that reports every predicate as holding
            satisfied, unsatisfied = [p.id for p in request.predicates], []
        digest, size = engine_reference.fixture_hash(fixture)
        return CandidateGenerateResult(
            fixture=fixture,
            candidate_hash=digest,
            row_count=fixture.row_count(),
            bytes=size,
            satisfied=satisfied,
            unsatisfied=unsatisfied,
            provenance=GenerationProvenance(seed=request.seed, generator_version="fake-1", strategy="targeted"),
        )


@pytest.mark.req("FR-30", "FR-34", "T-09")
async def test_synthetic_only_run_reproduces_on_synthesized_rows_not_on_the_reference(stack_factory: Any) -> None:
    """Regression (BugCloneBench ``core.synthetic_share``): the manifest reference matched at baseline
    and synthesis was skipped, so every synthetic-only run was verified on reduced reference rows.
    Synthesis now runs first-class: its witness is re-keyed to the order the oracle names (1042)."""
    engine = SynthesizingEngine()
    async with stack_factory(engine=engine) as stack:
        _, _, run_id = await _reproduce(stack)
        run = await stack.run(run_id)
        assert run["verdict"] == Verdict.VERIFIED_REPRODUCTION.value, await stack.explain(run_id)
        dataset = (await stack.get(f"/runs/{run_id}/datasets"))["report"]
        assert dataset["synthetic"] is True, await stack.explain(run_id)
        assert dataset["final_rows"] <= 4  # the synthesized rows, not reduced reference rows
        assert dataset["baseline_rows"] > 1000  # the reference size stays the reduction denominator (FR-35)
        origins = {c["origin"] for c in dataset["candidates"]}
        assert "synthetic" in origins and "mutation" not in origins
        assert "generate:targeted" in engine.calls


@pytest.mark.req("FR-30", "FR-34", "T-09")
async def test_reference_fallback_is_reported_when_synthesis_cannot_run(stack_factory: Any) -> None:
    """The default double refuses targeted generation: the run still verifies on the manifest
    reference, honestly reported as not synthetic, with the reason in the limitations."""
    async with stack_factory() as stack:
        _, _, run_id = await _reproduce(stack)
        run = await stack.run(run_id)
        assert run["verdict"] == Verdict.VERIFIED_REPRODUCTION.value, await stack.explain(run_id)
        dataset = (await stack.get(f"/runs/{run_id}/datasets"))["report"]
        assert dataset["synthetic"] is False
        report = await stack.get(f"/runs/{run_id}/report")
        assert any("synthesis" in note for note in report["limitations"]), report["limitations"]


@pytest.mark.req("FR-30", "FR-21", "T-09")
async def test_synthesized_state_that_already_violates_the_oracle_is_rejected(stack_factory: Any) -> None:
    """Regression (BugCloneBench fix verification REGRESSION_FOUND): the generator satisfied the
    trigger with shipped 436 of 115 ordered, a state the application never reaches. The oracle then
    "reproduced" on any revision. Such a dataset fails the oracle without its triggering action and is
    rejected; the run falls back to the manifest reference and says so."""
    engine = SynthesizingEngine(ordered=115, shipped=436, ignore_rules=True)
    async with stack_factory(engine=engine) as stack:
        _, _, run_id = await _reproduce(stack)
        run = await stack.run(run_id)
        assert run["verdict"] == Verdict.VERIFIED_REPRODUCTION.value, await stack.explain(run_id)
        dataset = (await stack.get(f"/runs/{run_id}/datasets"))["report"]
        assert dataset["synthetic"] is False
        report = await stack.get(f"/runs/{run_id}/report")
        assert any("already violated" in note for note in report["limitations"]), report["limitations"]


@pytest.mark.req("FR-30", "FR-21", "T-09")
async def test_synthesis_does_not_manufacture_a_trigger_the_reference_does_not_show(stack_factory: Any) -> None:
    """Regression (BugCloneBench false VERIFIED on order-misattributed--order-1100 and the
    trigger-removed decoys): the report names an order whose reference rows do not reproduce the
    failure. Synthesis invented that order in the triggering state and the run was verified on the
    invented rows. Synthesis now only replaces a reference that reproduced; the run ends without
    a reproduction."""
    text = (DEMO_DIR / "oracle.yaml").read_text(encoding="utf-8").replace("1042", "1100")
    oracle = OracleSpec.model_validate(yaml.safe_load(text))
    engine = SynthesizingEngine(order_id=1100)
    async with stack_factory(engine=engine) as stack:
        project = await stack.project()
        source = await stack.source(project, stack.repo.bugged_sha)
        case = await stack.case(project, source)
        plan = {
            "plan_id": "overshipment-plan-1100",
            "case_id": case,
            "oracle": oracle.model_dump(mode="json", by_alias=True, exclude_none=True),
            "fixture_strategy": {"data_mode": "synthetic_only", "root_tables": ["public.orders"]},
            "provenance": {"planner": "human"},
        }
        out = await stack.post(f"/cases/{case}/plans", {"plan": plan})
        await stack.approve(str(out["plan_approval_id"]))
        run_id = await stack.start_run(case, plan_id=str(out["plan"]["plan_id"]))
        await stack.drain()
        run = await stack.run(run_id)
        assert run["verdict"] == Verdict.NO_REPRODUCTION.value, await stack.explain(run_id)
        dataset = (await stack.get(f"/runs/{run_id}/datasets"))["report"]
        origins = [c["origin"] for c in dataset["candidates"]]
        assert origins[0] == "reference" and "synthetic" not in origins, origins


@pytest.mark.req("FR-30", "T-09")
async def test_an_identical_synthesized_dataset_is_evaluated_once(stack_factory: Any) -> None:
    """Regression (BugCloneBench order-flaky-coinflip, run FAILED "an accepted candidate cannot be
    un-accepted"): the generator returned the same rows at the next seed, the identical dataset was
    evaluated again, the coin-flip oracle answered differently and recording the second outcome
    failed the run. A dataset already tried is not evaluated again."""
    engine = SynthesizingEngine(ordered=115, shipped=436, ignore_rules=True)  # same rows at every seed
    config = dataclasses.replace(FAST_CONFIG, max_synthesis_candidates=3)
    async with stack_factory(engine=engine, config=config) as stack:
        _, _, run_id = await _reproduce(stack)
        run = await stack.run(run_id)
        assert run["status"] == RunStatus.COMPLETED.value, await stack.explain(run_id)
        dataset = (await stack.get(f"/runs/{run_id}/datasets"))["report"]
        evaluated = [c["candidate_hash"] for c in dataset["candidates"] if c["origin"] == "synthetic"]
        assert evaluated and len(evaluated) == len(set(evaluated)), evaluated


@dataclass
class ReferenceAsNegativeEngine(FakeEngine):
    """Engine double whose negative-control generation hands back the reference dataset (already
    accepted at baseline) and reports the trigger as falsified on it."""

    reference: Fixture | None = None

    async def closure(
        self, schema: DatasetSchema, fixture: Fixture, roots: list[RowRef], include_children_via: list[str]
    ) -> GraphClosureResult:
        if self.reference is None:
            self.reference = fixture
        return await super().closure(schema, fixture, roots, include_children_via)

    async def generate(self, request: CandidateGenerateInput) -> CandidateGenerateResult:
        if request.strategy != "negative_control" or self.reference is None:
            return await super().generate(request)
        self.calls.append("generate:negative_control")
        witnesses, rules = witness_ids(request.predicates)
        digest, size = engine_reference.fixture_hash(self.reference)
        return CandidateGenerateResult(
            fixture=self.reference,
            candidate_hash=digest,
            row_count=self.reference.row_count(),
            bytes=size,
            satisfied=list(rules),
            unsatisfied=list(witnesses),
            provenance=GenerationProvenance(seed=request.seed, generator_version="fake-1", strategy=request.strategy),
        )


@pytest.mark.req("FR-25", "T-13")
async def test_a_negative_control_dataset_already_accepted_does_not_fail_the_run(stack_factory: Any) -> None:
    """Regression (BugCloneBench revenue-flaky-coinflip, run FAILED "an accepted candidate cannot be
    un-accepted"): the negative-control dataset was one the search had already evaluated, and the
    coin-flip oracle had matched on it. Recording it again as a not-accepted candidate failed the
    run. The control is still evaluated and decides; its earlier record is kept as it was."""
    engine = ReferenceAsNegativeEngine()
    async with stack_factory(engine=engine) as stack:
        _, _, run_id = await _reproduce(stack)
        run = await stack.run(run_id)
        assert run["status"] == RunStatus.COMPLETED.value, await stack.explain(run_id)
        assert "generate:negative_control" in engine.calls
        assert run["verdict"] != Verdict.VERIFIED_REPRODUCTION.value  # the reference still fails: control FAIL
        dataset = (await stack.get(f"/runs/{run_id}/datasets"))["report"]
        hashes = [c["candidate_hash"] for c in dataset["candidates"]]
        assert len(hashes) == len(set(hashes)), hashes


@pytest.mark.req("FR-30", "FR-21", "T-09")
def test_the_pre_action_check_keeps_only_checks_that_do_not_read_the_actions() -> None:
    """Regression (BugCloneBench revenue cases): every expected check of the revenue oracle reads
    the output of a command the actions run. Without the actions those checks failed, so every
    synthesized dataset was rejected as "already violated before the triggering action". Checks
    that read the actions are left out; with none left the dataset is not checked this way."""
    from bugclone_orchestrator.evaluation import pre_action_oracle

    revenue = OracleSpec.model_validate(
        yaml.safe_load((DEMO_DIR.parent / "demo-data-only" / "oracle.yaml").read_text(encoding="utf-8"))
    )
    assert pre_action_oracle(revenue) is None
    order = OracleSpec.model_validate(yaml.safe_load((DEMO_DIR / "oracle.yaml").read_text(encoding="utf-8")))
    variant = pre_action_oracle(order)
    assert variant is not None and not variant.actions
    assert [c.id for c in variant.expected] == [c.id for c in order.expected]
