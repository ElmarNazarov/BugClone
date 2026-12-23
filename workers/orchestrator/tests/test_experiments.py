# SPDX-License-Identifier: Apache-2.0
"""Experiments (FP-07, FP-11, FP-14, FP-15, BD-13, FT-05, FT-11): strict attempts of the verified plan per
kind, arms judged separately, honest blocked paths. The runner doubles extend ``orch_testkit.FakeRunner``
with the surfaces the Docker runner offers (fault proxy hook, browser engines, UI observations)."""

from __future__ import annotations

import json
import random
import re
from pathlib import Path
from typing import Any

import pytest
import yaml
from orch_testkit import DEMO_DIR, FakeRunner
from sqlalchemy import select

from bugclone_api.db.models import Artifact, Experiment, ExperimentAttempt, OutboxMessage
from bugclone_domain.enums import OracleOutcome, RunStatus, Verdict
from bugclone_domain.errors import UnsupportedError
from bugclone_domain.models.app import AppSpec
from bugclone_domain.models.faults import FaultEvent, FaultEventLog, FaultProfile
from bugclone_domain.models.oracle import OracleSpec, UiAction, UiObservation
from bugclone_domain.models.platform import AttemptSummary, EventPlan, ExperimentResult
from bugclone_orchestrator.experiments import (
    ExperimentExecutor,
    allocate_attempts,
    permute_event_plan,
    variant_app,
    wilson_interval,
    with_browser,
)

UI_ORACLE = DEMO_DIR / "oracles" / "overshipment-ui.yaml"
FAULT = {
    "target_service": "api",
    "direction": "inbound",
    "seed": 3,
    "scenarios": [
        {"kind": "delay", "delay_ms": 200, "jitter_ms": 20, "methods": ["GET"]},
        {"kind": "failure", "mode": "timeout", "rate": 1.0, "path_prefix": "/never-called"},
    ],
}


class FlakyRunner(FakeRunner):
    """Executes the demo; the listed executions (1-based) behave like the fixed application."""

    def __init__(self, passing: set[int]) -> None:
        super().__init__()
        self.passing = passing

    async def execute_plan(self, runtime_id: str, plan: Any, **kwargs: Any) -> Any:
        rec = self._record(runtime_id)
        number = self.executions + 1
        original = rec.fixed
        rec.fixed = number in self.passing
        try:
            return await super().execute_plan(runtime_id, plan, **kwargs)
        finally:
            rec.fixed = original


class FakeProxyHandle:
    """Runner-side double of ``bugclone_runner.fault_proxies.FaultProxyHandle``: one delayed GET per
    attempt for scenario 0, the timeout scenario never matches."""

    def __init__(self, profile: FaultProfile) -> None:
        self.profile = profile
        self.attempts: list[int] = []
        self.detached = False

    async def begin_attempt(self, attempt: int) -> None:
        self.attempts.append(attempt)

    def _events(self) -> list[FaultEvent]:
        return [
            FaultEvent(
                seq=0,
                at_ms=1,
                scenario="delay",
                scenario_index=0,
                action="delayed",
                attempt=n,
                method="GET",
                path="/orders/1042",
                delay_ms=205,
            )
            for n in self.attempts
        ]

    async def events(self) -> list[FaultEvent]:
        return self._events()

    async def detach(self) -> FaultEventLog:
        self.detached = True
        return FaultEventLog(profile_fingerprint=self.profile.fingerprint(), events=self._events())


class FaultyRunner(FakeRunner):
    """FakeRunner with the Docker runner's FP-14 hook."""

    def __init__(self, *, image_missing: bool = False) -> None:
        super().__init__()
        self.handles: list[FakeProxyHandle] = []
        self.image_missing = image_missing

    async def attach_fault_proxy(self, runtime_id: str, profile: Any) -> FakeProxyHandle:
        self._record(runtime_id)
        if self.image_missing:
            raise UnsupportedError(
                "fault proxy image bugclone/fault-proxy:dev is not available",
                details={"remediation": "python -m bugclone_runner images build --image fault-proxy"},
            )
        handle = FakeProxyHandle(FaultProfile.model_validate(profile))
        self.handles.append(handle)
        return handle


class BrowserRunner(FakeRunner):
    """FakeRunner that also answers UI actions: the order page shows the stored totals, except that the
    engines in ``clamped`` render the shipped quantity capped at the ordered one (an engine-specific
    rendering difference). ``missing`` engines are reported unavailable by the engine probe."""

    def __init__(self, *, clamped: set[str] | None = None, missing: set[str] | None = None) -> None:
        super().__init__()
        self.clamped = clamped or set()
        self.missing = missing or set()
        self.browsers_used: list[str] = []

    async def browser_engines(self) -> Any:
        from bugclone_runner.browser_engines import BrowserEngine, EngineReport

        versions = {"chromium": "161.0.8219.4", "firefox": "162.0.1", "webkit": "27.2"}
        engines = {
            name: BrowserEngine(
                name=name,
                image="bctest/browser-runner:fake",
                available=name not in self.missing,
                version=None if name in self.missing else version,
                playwright_version="1.66.1",
                error="browser_unavailable: executable not installed" if name in self.missing else None,
                remediation="rebuild the browser-runner image" if name in self.missing else None,
            )
            for name, version in versions.items()
        }
        return EngineReport(
            image="bctest/browser-runner:fake", image_digest=None, playwright_version="1.66.1", engines=engines
        )

    async def execute_plan(self, runtime_id: str, plan: Any, **kwargs: Any) -> Any:
        receipt = await super().execute_plan(runtime_id, plan, **kwargs)
        rec = self._record(runtime_id)
        observations: list[UiObservation] = []
        for phase, actions in plan.phases():
            for index, action in enumerate(actions):
                if not isinstance(action, UiAction):
                    continue
                self.browsers_used.append(action.browser)
                for step_index, step in enumerate(action.steps):
                    text = None
                    if step.action == "expect_visible" and rec.db is not None:
                        ordered, shipped = rec.db.execute(
                            "SELECT o.ordered_quantity, COALESCE(SUM(s.quantity), 0) FROM orders o "
                            "LEFT JOIN shipments s ON s.order_id = o.id WHERE o.id = 1042 GROUP BY o.id"
                        ).fetchone() or (0, 0)
                        if action.browser in self.clamped:
                            shipped = min(shipped, ordered)
                        text = f"Shipped {shipped} / Ordered {ordered}"
                    observations.append(
                        UiObservation(
                            phase=phase,
                            action_index=index,
                            step_index=step_index,
                            action=step.action,
                            ok=True,
                            text=text,
                            visible=True if step.action == "expect_visible" else None,
                            browser=action.browser,
                            selector=step.target,
                        )
                    )
        return receipt.model_copy(update={"ui": [*receipt.ui, *observations]})


# ------------------------------------------------------------------------------------------ helpers
async def _verified_case(stack: Any, *, oracle: OracleSpec | None = None) -> str:
    project = await stack.project()
    source = await stack.source(project, stack.repo.bugged_sha)
    case = await stack.case(project, source)
    if oracle is None:
        plan_id, _ = await stack.submit_plan(case)
    else:
        plan = {
            "plan_id": "overshipment-ui-plan",
            "case_id": case,
            "oracle": oracle.model_dump(mode="json", by_alias=True, exclude_none=True),
            "fixture_strategy": {"data_mode": "synthetic_only", "root_tables": ["public.orders"]},
            "provenance": {"planner": "human"},
        }
        out = await stack.post(f"/cases/{case}/plans", {"plan": plan})
        await stack.approve(str(out["plan_approval_id"]))
        plan_id = str(out["plan"]["plan_id"])
    run_id = await stack.start_run(case, plan_id=plan_id)
    await stack.drain()
    run = await stack.run(run_id)
    assert run["verdict"] == Verdict.VERIFIED_REPRODUCTION.value, await stack.explain(run_id)
    return case


async def _project_of(stack: Any, case_id: str) -> str:
    return str((await stack.get(f"/cases/{case_id}"))["project_id"])


async def _result(stack: Any, experiment_id: str) -> tuple[RunStatus, ExperimentResult | None, list[AttemptSummary]]:
    async with stack.ctx.database.session() as session:
        row = await session.get(Experiment, experiment_id, populate_existing=True)
        assert row is not None
        attempts = list(
            (
                await session.execute(
                    select(ExperimentAttempt)
                    .where(ExperimentAttempt.experiment_id == experiment_id)
                    .order_by(ExperimentAttempt.attempt)
                )
            ).scalars()
        )
        result = ExperimentResult.model_validate(row.result) if row.result else None
        summaries = [
            AttemptSummary(
                attempt=a.attempt,
                seed=a.seed,
                outcome=a.outcome,
                duration_ms=a.duration_ms,
                evidence_refs=list(a.evidence_refs or []),
                parameters=dict(a.parameters or {}),
            )
            for a in attempts
        ]
        return row.status, result, summaries


def _ui_oracle() -> OracleSpec:
    return OracleSpec.model_validate(yaml.safe_load(UI_ORACLE.read_text(encoding="utf-8")))


# ------------------------------------------------------------------------------------------ pure helpers
@pytest.mark.req("FP-15", "FT-11")
def test_wilson_interval_is_bounded_and_honest_about_small_samples() -> None:
    assert wilson_interval(0, 0) is None
    low, high = wilson_interval(5, 5) or (0, 0)
    assert high == 1.0 and 0.5 < low < 0.6
    low, high = wilson_interval(4, 5) or (0, 0)
    assert 0.3 < low < 0.4 and 0.9 < high < 1.0
    low, high = wilson_interval(0, 5) or (1, 1)
    assert low == 0.0 and high < 0.5


@pytest.mark.req("FP-07", "BD-13", "FT-05")
def test_attempt_budget_is_split_into_contiguous_arm_blocks_and_keeps_recorded_arms() -> None:
    assert allocate_attempts(5, ["baseline", "variant"]) == {
        1: "baseline",
        2: "baseline",
        3: "baseline",
        4: "variant",
        5: "variant",
    }
    resumed = allocate_attempts(4, ["baseline", "variant"], recorded={1: "variant"})
    assert resumed[1] == "variant" and sorted(resumed) == [1, 2, 3, 4]
    assert allocate_attempts(3, []) == {}


@pytest.mark.req("FP-07", "FT-05")
def test_with_browser_retargets_only_ui_actions() -> None:
    oracle = _ui_oracle()
    firefox = with_browser(oracle, "firefox")
    assert [a.browser for a in firefox.observe if isinstance(a, UiAction)] == ["firefox"]
    assert firefox.actions == oracle.actions and firefox.expected == oracle.expected
    assert [a.browser for a in oracle.observe if isinstance(a, UiAction)] == ["chromium"]


@pytest.mark.req("FP-11", "FP-12")
def test_event_permutations_keep_barriers_and_redelivery_after_publish() -> None:
    plan = EventPlan.model_validate(
        {
            "plan_id": "orders",
            "dependency_id": "broker",
            "steps": [
                {"step_id": "p1", "action": "publish", "channel": "orders", "key": "a"},
                {"step_id": "p2", "action": "publish", "channel": "orders", "key": "b"},
                {"step_id": "r1", "action": "redeliver", "channel": "orders", "key": "a"},
                {"step_id": "p3", "action": "publish", "channel": "orders", "key": "c"},
                {"step_id": "e1", "action": "expect", "channel": "orders"},
                {"step_id": "p4", "action": "publish", "channel": "orders", "key": "d"},
            ],
        }
    )
    orders = set()
    for seed in range(40):
        ids = [s.step_id for s in permute_event_plan(plan, random.Random(seed)).steps]
        assert sorted(ids[:4]) == ["p1", "p2", "p3", "r1"] and ids[4:] == ["e1", "p4"]
        assert ids.index("p1") < ids.index("r1"), ids
        orders.add(tuple(ids))
    assert len(orders) > 3, "seeds explore several orders"
    again = [s.step_id for s in permute_event_plan(plan, random.Random(7)).steps]
    assert again == [s.step_id for s in permute_event_plan(plan, random.Random(7)).steps]


@pytest.mark.req("BD-13", "FP-07")
def test_variant_app_replaces_one_service_image() -> None:
    app = AppSpec.model_validate(
        {
            "source": {"snapshot_sha256": "sha256:" + "0" * 64},
            "adapter": "test",
            "services": [
                {"name": "db", "role": "target_database", "image": "postgres:17.5-alpine", "internal_port": 5432},
                {"name": "api", "role": "backend", "build_context_ref": "app", "internal_port": 8000},
            ],
            "database_service": "db",
            "api_service": "api",
        }
    )
    changed = variant_app(app, "db=postgres:16.16-alpine")
    assert [s.image for s in changed.services] == ["postgres:16.16-alpine", None]
    rebuilt = variant_app(app, "api=bctest/api:2.0")
    assert rebuilt.services[1].image == "bctest/api:2.0" and rebuilt.services[1].build_context_ref is None
    with pytest.raises(Exception, match="not part of the application"):
        variant_app(app, "cache=redis:7.4.2")


# ------------------------------------------------------------------------------------------ flaky_repeat
@pytest.mark.req("FP-15", "FT-11", "FR-25")
async def test_flaky_repeat_runs_strict_attempts_of_the_verified_plan(stack_factory: Any) -> None:
    async with stack_factory() as stack:
        case = await _verified_case(stack)
        created = await stack.post(
            f"/cases/{case}/experiments",
            {"kind": "flaky_repeat", "attempts": 5, "seeds": [11, 12, 13, 14, 15], "idempotency_key": "e1"},
        )
        await stack.drain()
        status, result, attempts = await _result(stack, created["id"])
        assert status == RunStatus.COMPLETED, result
        assert result is not None
        assert [a.attempt for a in attempts] == [1, 2, 3, 4, 5]
        assert [a.seed for a in attempts] == [11, 12, 13, 14, 15]
        assert all(a.outcome == OracleOutcome.MATCHED_FAILURE.value for a in attempts)
        assert all(a.parameters["strict_match"] for a in attempts)
        assert result.strict_verdict == Verdict.VERIFIED_REPRODUCTION.value
        assert result.match_count == 5 and result.sample_count == 5
        assert result.confidence_interval is not None and result.confidence_interval[1] == 1.0
        assert result.parameters["negative_control"] == "PASS"
        assert result.profile_fingerprint.startswith("sha256:")
        assert result.blocked_reasons == [] and result.variants == []
        out = await stack.get(f"/experiments/{created['id']}")
        assert out["status"] == "COMPLETED" and out["result"]["match_count"] == 5
        assert "variants" not in out["result"] and "fault_events_artifact_id" not in out["result"]
        assert stack.runner.live == [], "the experiment sandbox is cleaned up"


@pytest.mark.req("FP-15", "FT-11", "T-14")
async def test_flaky_repeat_reports_the_rate_and_a_flaky_strict_verdict(stack_factory: Any) -> None:
    async with stack_factory() as stack:
        case = await _verified_case(stack)
        flaky = FlakyRunner(passing=set())
        executor = stack.executor()
        executor.ctx = stack.with_context(runner_factory=lambda: flaky)
        created = await stack.post(
            f"/cases/{case}/experiments", {"kind": "flaky_repeat", "attempts": 5, "idempotency_key": "e2"}
        )
        flaky.passing = {2, 4}
        await stack.drain(executor)
        status, result, attempts = await _result(stack, created["id"])
        assert status == RunStatus.COMPLETED and result is not None
        assert [a.outcome for a in attempts].count(OracleOutcome.PASS.value) == 2
        assert result.match_count == 3 and result.sample_count == 5
        assert result.strict_verdict == Verdict.FLAKY.value, result.parameters
        assert result.parameters["match_rate"] == 0.6
        low, high = result.confidence_interval or (0.0, 0.0)
        assert low < 0.6 < high


@pytest.mark.req("FP-15", "FT-11", "T-11")
async def test_infrastructure_attempts_are_excluded_from_the_rate(stack_factory: Any) -> None:
    async with stack_factory() as stack:
        case = await _verified_case(stack)
        created = await stack.post(
            f"/cases/{case}/experiments", {"kind": "flaky_repeat", "attempts": 3, "idempotency_key": "e3"}
        )
        stack.runner.infra_failures = 3  # the first attempt exhausts its infrastructure retries
        await stack.drain()
        status, result, attempts = await _result(stack, created["id"])
        assert status == RunStatus.COMPLETED and result is not None
        assert attempts[0].outcome == OracleOutcome.INFRA_ERROR.value
        assert result.parameters["infra_attempts"] == 1 and result.parameters["definite_samples"] == 2
        assert result.match_count == 2
        assert any("infrastructure" in r for r in result.blocked_reasons)
        assert result.strict_verdict != Verdict.VERIFIED_REPRODUCTION.value or result.match_count >= 3


@pytest.mark.req("FP-15", "FT-11", "T-22")
async def test_cancellation_stops_between_attempts_and_keeps_recorded_ones(stack_factory: Any) -> None:
    async with stack_factory() as stack:
        case = await _verified_case(stack)
        created = await stack.post(
            f"/cases/{case}/experiments", {"kind": "flaky_repeat", "attempts": 6, "idempotency_key": "e4"}
        )
        experiments = ExperimentExecutor(stack.ctx)
        original = experiments._record

        async def record_then_cancel(experiment_id: str, summary: Any) -> bool:
            stored = await original(experiment_id, summary)
            if summary.attempt == 2:
                await stack.post(f"/experiments/{experiment_id}/cancel", {})
            return stored

        experiments._record = record_then_cancel  # type: ignore[method-assign]
        await experiments.start({"experiment_id": created["id"]})
        status, result, attempts = await _result(stack, created["id"])
        assert status == RunStatus.CANCELLED
        assert [a.attempt for a in attempts] == [1, 2]
        assert result is not None and result.strict_verdict == Verdict.NOT_EVALUATED.value
        assert result.parameters["cancelled_after_attempts"] == 2
        assert stack.runner.live == []
        # the queued cancel message finds the experiment finished and does nothing
        await stack.drain()
        assert (await _result(stack, created["id"]))[0] == RunStatus.CANCELLED


@pytest.mark.req("FP-15", "T-19")
async def test_a_redelivered_start_resumes_without_repeating_recorded_attempts(stack_factory: Any) -> None:
    async with stack_factory() as stack:
        case = await _verified_case(stack)
        created = await stack.post(
            f"/cases/{case}/experiments", {"kind": "flaky_repeat", "attempts": 4, "idempotency_key": "e5"}
        )
        crashing = ExperimentExecutor(stack.ctx)
        original = crashing._record

        async def crash_after_two(experiment_id: str, summary: Any) -> bool:
            stored = await original(experiment_id, summary)
            if summary.attempt == 2:
                raise RuntimeError("worker lost")
            return stored

        crashing._record = crash_after_two  # type: ignore[method-assign]
        with pytest.raises(RuntimeError):
            await crashing.start({"experiment_id": created["id"]})
        before = stack.runner.executions
        await ExperimentExecutor(stack.ctx).start({"experiment_id": created["id"]})
        status, result, attempts = await _result(stack, created["id"])
        assert status == RunStatus.COMPLETED and result is not None
        assert [a.attempt for a in attempts] == [1, 2, 3, 4]
        assert stack.runner.executions - before == 3, "two attempts plus the negative control"
        assert result.match_count == 4 and result.strict_verdict == Verdict.VERIFIED_REPRODUCTION.value


@pytest.mark.req("FP-15")
async def test_flaky_repeat_without_a_verified_reproduction_is_blocked(stack_factory: Any) -> None:
    async with stack_factory() as stack:
        project = await stack.project()
        source = await stack.source(project, stack.repo.bugged_sha)
        case = await stack.case(project, source)
        created = await stack.post(
            f"/cases/{case}/experiments", {"kind": "flaky_repeat", "attempts": 3, "idempotency_key": "nv"}
        )
        await stack.drain()
        status, result, _ = await _result(stack, created["id"])
        assert status == RunStatus.FAILED and result is not None
        assert any("no verified reproduction" in r for r in result.blocked_reasons)
        async with stack.ctx.database.session() as session:
            pending = (
                await session.execute(
                    select(OutboxMessage).where(
                        OutboxMessage.event_type == "experiment.start", OutboxMessage.status != "DONE"
                    )
                )
            ).scalars()
            assert list(pending) == []


# ------------------------------------------------------------------------------------------ blocked requests
@pytest.mark.req("FP-14", "FP-15", "BD-13")
@pytest.mark.parametrize(
    ("kind", "extra", "needle"),
    [
        ("differential", {}, "nothing to compare"),
    ],
)
async def test_requests_that_cannot_run_end_blocked_before_any_sandbox(
    stack_factory: Any, kind: str, extra: dict[str, Any], needle: str
) -> None:
    async with stack_factory() as stack:
        project = await stack.project()
        source = await stack.source(project, stack.repo.bugged_sha)
        case = await stack.case(project, source)
        created = await stack.post(
            f"/cases/{case}/experiments", {"kind": kind, "attempts": 3, "idempotency_key": kind, **extra}
        )
        await stack.drain()
        status, result, attempts = await _result(stack, created["id"])
        assert status == RunStatus.FAILED and result is not None
        assert attempts == []
        assert result.strict_verdict == Verdict.NOT_EVALUATED.value
        assert any(needle in reason for reason in result.blocked_reasons), result.blocked_reasons
        assert any(reason.startswith("remediation:") for reason in result.blocked_reasons)
        assert stack.runner.executions == 0 and stack.runner.provisioned == []


@pytest.mark.req("FP-14", "BD-13")
async def test_a_fault_profile_outside_the_contract_is_refused_by_the_api(stack_factory: Any) -> None:
    async with stack_factory() as stack:
        project = await stack.project()
        source = await stack.source(project, stack.repo.bugged_sha)
        case = await stack.case(project, source)
        body = {
            "kind": "fault_injection",
            "attempts": 3,
            "idempotency_key": "bad-fault",
            "fault_profile": {"service": "api", "fault": "latency"},
        }
        refused = await stack.post(f"/cases/{case}/experiments", body, expect=422)
        assert refused["error"]["code"] == "VALIDATION_FAILED"
        assert "FaultProfile" in refused["error"]["message"]
        await stack.drain()
        assert stack.runner.executions == 0 and stack.runner.provisioned == []


@pytest.mark.req("FP-07", "FP-11", "FP-14", "FT-05")
async def test_kinds_without_the_needed_capability_end_not_evaluated_with_the_reason(stack_factory: Any) -> None:
    async with stack_factory() as stack:
        case = await _verified_case(stack)
        before = stack.runner.executions
        requests = {
            "fault_injection": ({"fault_profile": FAULT}, "no fault proxy hook"),
            "cross_browser": ({"browsers": ["chromium", "firefox"]}, "no UI actions"),
            "event_order": ({"attempts": 4}, "EventPlan"),
        }
        ids = {}
        for kind, (extra, _) in requests.items():
            body = {"kind": kind, "attempts": 3, "idempotency_key": f"cap-{kind}", **extra}
            ids[kind] = (await stack.post(f"/cases/{case}/experiments", body))["id"]
        await stack.drain()
        for kind, (_, needle) in requests.items():
            status, result, attempts = await _result(stack, ids[kind])
            assert status == RunStatus.FAILED and result is not None, kind
            assert attempts == [] and result.strict_verdict == Verdict.NOT_EVALUATED.value
            assert any(needle in r for r in result.blocked_reasons), (kind, result.blocked_reasons)
            assert any(r.startswith("remediation:") for r in result.blocked_reasons), kind
        assert stack.runner.executions == before, "nothing was executed for a blocked kind"
        assert stack.runner.live == []


# ------------------------------------------------------------------------------------------ fault_injection
@pytest.mark.req("FP-14", "FT-09", "FT-11", "FR-25")
async def test_fault_injection_runs_strict_attempts_behind_the_proxy_and_stores_the_events(
    stack_factory: Any,
) -> None:
    runner = FaultyRunner()
    async with stack_factory(runner=runner) as stack:
        case = await _verified_case(stack)
        created = await stack.post(
            f"/cases/{case}/experiments",
            {"kind": "fault_injection", "attempts": 3, "idempotency_key": "f1", "fault_profile": FAULT},
        )
        await stack.drain()
        status, result, attempts = await _result(stack, created["id"])
        assert status == RunStatus.COMPLETED and result is not None, result
        handle = runner.handles[-1]
        assert handle.attempts == [1, 2, 3, 4], "three attempts, then the negative control under faults"
        assert handle.detached and runner.live == []
        assert [a.parameters["fault_events"] for a in attempts] == [{"0": {"delayed": 1}}] * 3
        assert result.strict_verdict == Verdict.VERIFIED_REPRODUCTION.value
        assert result.match_count == 3 and result.parameters["negative_control"] == "PASS"
        assert result.parameters["negative_control_under_faults"] is True
        profile = FaultProfile.model_validate(FAULT)
        assert result.parameters["fault_profile_fingerprint"] == profile.fingerprint()
        scenarios = result.parameters["scenarios"]
        assert scenarios[0] == {
            "index": 0,
            "kind": "delay",
            "events": {"delayed": 3},
            "attempts_acted": [1, 2, 3],
            "matched_when_acted": 3,
        }
        assert scenarios[1]["kind"] == "failure" and scenarios[1]["attempts_acted"] == []
        assert result.fault_events_artifact_id is not None
        async with stack.ctx.database.session() as session:
            artifact = await session.get(Artifact, result.fault_events_artifact_id)
            assert artifact is not None and artifact.role == "log"
            from bugclone_api.services.artifacts import to_ref

            ref = to_ref(artifact)
        target = Path(stack.home) / "fault-events.json"
        await stack.ctx.artifacts.copy_to_path(ref, target)
        log = FaultEventLog.model_validate(json.loads(target.read_text(encoding="utf-8")))
        assert log.profile_fingerprint == profile.fingerprint() and len(log.events) == 4
        other = FaultProfile.model_validate({**FAULT, "seed": 4})
        assert result.profile_fingerprint != other.fingerprint()


@pytest.mark.req("FP-14", "FT-09")
async def test_fault_injection_without_the_proxy_image_is_blocked_with_the_build_command(stack_factory: Any) -> None:
    runner = FaultyRunner(image_missing=True)
    async with stack_factory(runner=runner) as stack:
        case = await _verified_case(stack)
        before = runner.executions
        created = await stack.post(
            f"/cases/{case}/experiments",
            {"kind": "fault_injection", "attempts": 3, "idempotency_key": "f2", "fault_profile": FAULT},
        )
        await stack.drain()
        status, result, attempts = await _result(stack, created["id"])
        assert status == RunStatus.FAILED and result is not None and attempts == []
        assert result.strict_verdict == Verdict.NOT_EVALUATED.value
        assert any("images build --image fault-proxy" in r for r in result.blocked_reasons), result.blocked_reasons
        assert runner.executions == before and runner.live == []


@pytest.mark.req("FP-14", "FT-09")
async def test_fault_profile_for_an_unknown_service_is_blocked(stack_factory: Any) -> None:
    runner = FaultyRunner()
    async with stack_factory(runner=runner) as stack:
        case = await _verified_case(stack)
        profile = {**FAULT, "target_service": "cache"}
        created = await stack.post(
            f"/cases/{case}/experiments",
            {"kind": "fault_injection", "attempts": 3, "idempotency_key": "f3", "fault_profile": profile},
        )
        await stack.drain()
        status, result, _ = await _result(stack, created["id"])
        assert status == RunStatus.FAILED and result is not None
        assert any("'cache'" in r for r in result.blocked_reasons) and runner.handles == []


@pytest.mark.req("FP-14", "FT-09")
async def test_fault_injection_on_a_service_the_verified_oracle_already_faults_is_blocked(
    stack_factory: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    import orch_testkit
    from test_fault_proxies_in_runs import PROFILE, FaultRunner, faulted_oracle

    monkeypatch.setattr(orch_testkit, "demo_oracle", faulted_oracle)
    runner = FaultRunner()
    async with stack_factory(runner=runner) as stack:
        case = await _verified_case(stack)
        profile = {**FAULT, "target_service": PROFILE.target_service}
        created = await stack.post(
            f"/cases/{case}/experiments",
            {"kind": "fault_injection", "attempts": 3, "idempotency_key": "f4", "fault_profile": profile},
        )
        await stack.drain()
        status, result, attempts = await _result(stack, created["id"])
        assert status == RunStatus.FAILED and result is not None and attempts == []
        assert any("already places a fault proxy" in r for r in result.blocked_reasons), result.blocked_reasons


# ------------------------------------------------------------------------------------------ cross_browser
@pytest.mark.req("FP-07", "FT-05", "FR-25")
async def test_cross_browser_judges_every_engine_separately_and_reports_engine_specific_failures(
    stack_factory: Any,
) -> None:
    runner = BrowserRunner(clamped={"webkit"})
    async with stack_factory(runner=runner) as stack:
        case = await _verified_case(stack, oracle=_ui_oracle())
        created = await stack.post(
            f"/cases/{case}/experiments",
            {
                "kind": "cross_browser",
                "attempts": 9,
                "browsers": ["chromium", "firefox", "webkit"],
                "idempotency_key": "b1",
            },
        )
        runner.browsers_used.clear()
        await stack.drain()
        status, result, attempts = await _result(stack, created["id"])
        assert status == RunStatus.COMPLETED and result is not None, result
        assert [a.parameters["arm"] for a in attempts] == ["chromium", "firefox", "webkit"] * 3
        arms = {v.name: v for v in result.variants}
        assert set(arms) == {"chromium", "firefox", "webkit"} and all(v.kind == "browser" for v in arms.values())
        assert arms["chromium"].strict_verdict == Verdict.VERIFIED_REPRODUCTION.value
        assert arms["firefox"].strict_verdict == Verdict.VERIFIED_REPRODUCTION.value
        assert arms["webkit"].strict_verdict == Verdict.NO_REPRODUCTION.value
        assert all(v.sample_count == 3 and v.negative_control == "PASS" for v in arms.values())
        assert arms["chromium"].match_count == 3 and arms["webkit"].match_count == 0
        assert result.strict_verdict == Verdict.VERIFIED_REPRODUCTION.value, "the verified plan's engine decides"
        assert result.parameters["baseline_browser"] == "chromium" and result.parameters["pooled"] is False
        assert result.parameters["engine_specific"] is True
        assert result.parameters["does_not_reproduce_on"] == ["webkit"]
        assert "engine-specific" in result.parameters["engine_specificity"]
        assert result.parameters["engine_profiles"]["firefox"]["browser_version"] == "162.0.1"
        assert (
            arms["firefox"].profile_fingerprint
            and arms["firefox"].profile_fingerprint != arms["webkit"].profile_fingerprint
        )
        assert result.confidence_interval is None and result.match_count == 6 and result.sample_count == 9
        assert set(runner.browsers_used) == {"chromium", "firefox", "webkit"}
        assert runner.live == []


@pytest.mark.req("FP-07", "FT-05")
async def test_an_engine_that_cannot_run_is_a_blocked_arm_with_the_exact_reason(stack_factory: Any) -> None:
    runner = BrowserRunner(missing={"webkit"})
    async with stack_factory(runner=runner) as stack:
        case = await _verified_case(stack, oracle=_ui_oracle())
        created = await stack.post(
            f"/cases/{case}/experiments",
            {"kind": "cross_browser", "attempts": 6, "browsers": ["chromium", "webkit"], "idempotency_key": "b2"},
        )
        runner.browsers_used.clear()
        await stack.drain()
        status, result, attempts = await _result(stack, created["id"])
        assert status == RunStatus.COMPLETED and result is not None
        assert {a.parameters["arm"] for a in attempts} == {"chromium"} and len(attempts) == 6
        arms = {v.name: v for v in result.variants}
        assert arms["webkit"].strict_verdict == Verdict.NOT_EVALUATED.value and arms["webkit"].sample_count == 0
        assert any("bctest/browser-runner:fake" in r for r in arms["webkit"].blocked_reasons)
        assert any("executable not installed" in r for r in arms["webkit"].blocked_reasons)
        assert arms["chromium"].strict_verdict == Verdict.VERIFIED_REPRODUCTION.value
        assert any(r.startswith("arm webkit:") for r in result.blocked_reasons)
        assert "webkit" not in runner.browsers_used


# ------------------------------------------------------------------------------------------ differential / variants
@pytest.mark.req("BD-13", "FP-15", "FR-25")
async def test_differential_compares_two_revisions_with_identical_fixtures(stack_factory: Any) -> None:
    async with stack_factory() as stack:
        case = await _verified_case(stack)
        project = await _project_of(stack, case)
        fixed = await stack.source(project, stack.repo.fixed_sha)
        created = await stack.post(
            f"/cases/{case}/experiments",
            {"kind": "differential", "attempts": 6, "variant_ref": f"source:{fixed}", "idempotency_key": "d1"},
        )
        provisioned = len(stack.runner.provisioned)
        await stack.drain()
        status, result, attempts = await _result(stack, created["id"])
        assert status == RunStatus.COMPLETED and result is not None, result
        assert [a.parameters["arm"] for a in attempts] == ["baseline"] * 3 + ["variant"] * 3
        arms = {v.name: v for v in result.variants}
        assert arms["baseline"].kind == "baseline" and arms["variant"].kind == "revision"
        assert arms["variant"].ref == f"source:{fixed}"
        assert arms["baseline"].strict_verdict == Verdict.VERIFIED_REPRODUCTION.value
        assert arms["variant"].strict_verdict == Verdict.NO_REPRODUCTION.value
        assert result.strict_verdict == Verdict.VERIFIED_REPRODUCTION.value
        assert result.parameters["arm_specific"] is True and result.parameters["does_not_reproduce_on"] == ["variant"]
        assert len(stack.runner.provisioned) - provisioned == 2 and stack.runner.live == []
        assert result.cost["sandboxes"] == 2


@pytest.mark.req("BD-13")
async def test_an_unregistered_revision_is_a_blocked_arm(stack_factory: Any) -> None:
    async with stack_factory() as stack:
        case = await _verified_case(stack)
        created = await stack.post(
            f"/cases/{case}/experiments",
            {"kind": "differential", "attempts": 3, "variant_ref": "commit:0123456789abcdef", "idempotency_key": "d2"},
        )
        await stack.drain()
        status, result, attempts = await _result(stack, created["id"])
        assert status == RunStatus.COMPLETED and result is not None
        assert {a.parameters["arm"] for a in attempts} == {"baseline"} and len(attempts) == 3
        arms = {v.name: v for v in result.variants}
        assert arms["variant"].strict_verdict == Verdict.NOT_EVALUATED.value
        assert any("not a registered source snapshot" in r for r in arms["variant"].blocked_reasons)
        assert any(r.startswith("arm variant:") for r in result.blocked_reasons)


@pytest.mark.req("BD-13", "FP-07", "TH-11")
async def test_version_variants_wait_for_their_own_launch_approval(stack_factory: Any) -> None:
    async with stack_factory() as stack:
        case = await _verified_case(stack)
        body = {"kind": "version_variant", "attempts": 6, "variants": ["db=postgres:16.16-alpine"]}
        first = await stack.post(f"/cases/{case}/experiments", {**body, "idempotency_key": "v1"})
        await stack.drain()
        status, result, attempts = await _result(stack, first["id"])
        assert status == RunStatus.COMPLETED and result is not None
        variant = next(v for v in result.variants if v.kind == "variant")
        assert variant.name == "db=postgres:16.16-alpine" and variant.sample_count == 0
        reason = next(r for r in variant.blocked_reasons if "LAUNCH_PLAN approval" in r)
        approval_id = re.search(r"approval (\S+)", reason).group(1)  # type: ignore[union-attr]
        assert {a.parameters["arm"] for a in attempts} == {"baseline"}

        await stack.approve(approval_id)  # a human principal reviews the variant launch
        second = await stack.post(f"/cases/{case}/experiments", {**body, "idempotency_key": "v2"})
        await stack.drain()
        status, result, attempts = await _result(stack, second["id"])
        assert status == RunStatus.COMPLETED and result is not None, result
        assert [a.parameters["arm"] for a in attempts] == ["baseline"] * 3 + ["db=postgres:16.16-alpine"] * 3
        arms = {v.name: v for v in result.variants}
        assert arms["db=postgres:16.16-alpine"].strict_verdict == Verdict.VERIFIED_REPRODUCTION.value
        assert arms["db=postgres:16.16-alpine"].profile_fingerprint
        assert result.parameters["arm_specific"] is False
        images = [
            s.image
            for rid in stack.runner.provisioned[-1:]
            for s in stack.runner.records[rid].manifest.services
            if s.name == "db"
        ]
        assert images == ["postgres:16.16-alpine"]


@pytest.mark.req("BD-13", "T-22")
async def test_cancelling_a_differential_experiment_keeps_the_arms_recorded_so_far(stack_factory: Any) -> None:
    async with stack_factory() as stack:
        case = await _verified_case(stack)
        project = await _project_of(stack, case)
        fixed = await stack.source(project, stack.repo.fixed_sha)
        created = await stack.post(
            f"/cases/{case}/experiments",
            {"kind": "differential", "attempts": 6, "variant_ref": f"source:{fixed}", "idempotency_key": "d3"},
        )
        experiments = ExperimentExecutor(stack.ctx)
        original = experiments._record

        async def record_then_cancel(experiment_id: str, summary: Any) -> bool:
            stored = await original(experiment_id, summary)
            if summary.attempt == 2:
                await stack.post(f"/experiments/{experiment_id}/cancel", {})
            return stored

        experiments._record = record_then_cancel  # type: ignore[method-assign]
        await experiments.start({"experiment_id": created["id"]})
        status, result, attempts = await _result(stack, created["id"])
        assert status == RunStatus.CANCELLED and result is not None
        assert [a.attempt for a in attempts] == [1, 2]
        assert result.strict_verdict == Verdict.NOT_EVALUATED.value
        assert all(v.strict_verdict == Verdict.NOT_EVALUATED.value for v in result.variants)
        assert stack.runner.live == []
