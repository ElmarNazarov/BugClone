# SPDX-License-Identifier: Apache-2.0
"""RunHandle (NFR-12, FT-21): lease renewal and loss, cooperative cancellation, wall-time budget, writes.

The database and ``bugclone_api.services.runs`` are replaced by recording fakes and ``asyncio.sleep``
inside the renewal loop is made instant, so lease timing is asserted without real waiting.
"""

from __future__ import annotations

import asyncio
import contextlib
import time
from collections.abc import AsyncIterator, Callable, Iterable
from datetime import UTC, datetime
from types import SimpleNamespace
from typing import Any

import pytest

from bugclone_domain.enums import RunEventType, RunStatus, Stage
from bugclone_orchestrator import runstate
from bugclone_orchestrator.runstate import RunHandle, RunView
from bugclone_orchestrator.signals import LeaseLost, RunCancelled

RUN_ID = "run-synthetic-1"
TOKEN = "claim-a"


class _Session:
    def __init__(self, scalar: int = 0) -> None:
        self.scalar = scalar
        self.statements: list[Any] = []

    async def execute(self, statement: Any) -> Any:
        self.statements.append(statement)
        return SimpleNamespace(scalar_one=lambda: self.scalar)


class _Database:
    def __init__(self) -> None:
        self.session_obj = _Session()
        self.transactions = 0
        self.sessions = 0
        self.fail_transaction: Exception | None = None

    @contextlib.asynccontextmanager
    async def transaction(self) -> AsyncIterator[_Session]:
        self.transactions += 1
        if self.fail_transaction is not None:
            raise self.fail_transaction
        yield self.session_obj

    @contextlib.asynccontextmanager
    async def session(self) -> AsyncIterator[_Session]:
        self.sessions += 1
        yield self.session_obj


def _ctx(lease_s: float = 30.0) -> Any:
    return SimpleNamespace(
        config=SimpleNamespace(run_lease_s=lease_s), database=_Database(), executor_id="executor-synthetic"
    )


def _run(**overrides: Any) -> Any:
    fields: dict[str, Any] = {
        "id": RUN_ID,
        "project_id": "proj-1",
        "case_id": "case-1",
        "run_spec_id": "spec-1",
        "kind": "REPRODUCE",
        "profile": "local",
        "data_mode": "synthetic",
        "status": RunStatus.SEARCHING,
        "verdict": None,
        "parent_run_id": None,
        "capsule_id": None,
        "created_by": "user-1",
        "created_at": datetime(2026, 1, 1, tzinfo=UTC),
        "started_at": None,
        "cancel_requested_at": None,
        "pending_approval_id": None,
        "claim_token": TOKEN,
        "reference_signature": None,
        "report": None,
    }
    fields.update(overrides)
    return SimpleNamespace(**fields)


class _Runs:
    """Records the service calls RunHandle makes."""

    def __init__(self, monkeypatch: pytest.MonkeyPatch) -> None:
        self.calls: list[tuple[str, tuple[Any, ...], dict[str, Any]]] = []
        self.run = _run()
        self.renew_results: list[Any] = []
        for name in (
            "renew_lease",
            "release_lease",
            "get_run",
            "reserve_usage",
            "transition",
            "stage_started",
            "update_progress",
            "append_event",
        ):
            monkeypatch.setattr(runstate.runs, name, self._recorder(name))

    def _recorder(self, name: str) -> Callable[..., Any]:
        async def call(session: Any, *args: Any, **kwargs: Any) -> Any:
            self.calls.append((name, args, kwargs))
            if name == "get_run":
                return self.run
            if name == "renew_lease":
                result = self.renew_results.pop(0) if self.renew_results else True
                if isinstance(result, Exception):
                    raise result
                return result
            return None

        return call

    def named(self, name: str) -> list[tuple[tuple[Any, ...], dict[str, Any]]]:
        return [(args, kwargs) for n, args, kwargs in self.calls if n == name]


@pytest.fixture
def fake_runs(monkeypatch: pytest.MonkeyPatch) -> _Runs:
    return _Runs(monkeypatch)


@pytest.fixture
def sleeps(monkeypatch: pytest.MonkeyPatch) -> list[float]:
    """Instant ``asyncio.sleep`` that still yields to the loop; records the requested intervals."""
    real_sleep = asyncio.sleep
    recorded: list[float] = []

    async def fake_sleep(delay: float, result: Any = None) -> Any:
        recorded.append(delay)
        await real_sleep(0)
        return result

    monkeypatch.setattr(runstate.asyncio, "sleep", fake_sleep)
    return recorded


def _renewals(fake: _Runs, results: Iterable[Any]) -> None:
    fake.renew_results = list(results)


# ------------------------------------------------------------------------------------------ lease


@pytest.mark.req("FT-21", "NFR-12")
async def test_renewal_calls_on_renew_until_lease_is_refused(fake_runs: _Runs, sleeps: list[float]) -> None:
    handle = RunHandle(_ctx(lease_s=30.0), RUN_ID, TOKEN)
    renewed: list[int] = []

    async def on_renew() -> None:
        renewed.append(len(renewed))
        if len(renewed) == 1:
            raise RuntimeError("heartbeat sink down")  # suppressed: the lease itself was renewed

    _renewals(fake_runs, [True, True, False])
    await asyncio.wait_for(handle._renew_loop(on_renew), timeout=5)

    assert renewed == [0, 1]
    assert handle.lost is True
    assert handle.cancel_event.is_set()
    assert sleeps == [10.0, 10.0, 10.0]
    assert [kw for _, kw in fake_runs.named("renew_lease")] == [{"claim_token": TOKEN, "lease_seconds": 30.0}] * 3


@pytest.mark.req("FT-21", "NFR-12")
async def test_transient_renewal_failures_are_tolerated_then_lease_is_lost(
    fake_runs: _Runs, sleeps: list[float]
) -> None:
    handle = RunHandle(_ctx(lease_s=30.0), RUN_ID, TOKEN)
    boom = ConnectionError("db unavailable")
    # Two failures (20 s < 80% of the 30 s lease) are tolerated; a success resets the counter; the third
    # consecutive failure (30 s) means another worker may already own the run.
    _renewals(fake_runs, [boom, boom, True, boom, boom, boom, True])
    await asyncio.wait_for(handle._renew_loop(None), timeout=5)

    assert len(fake_runs.named("renew_lease")) == 6
    assert handle.lost is True and handle.cancel_event.is_set()


@pytest.mark.req("FT-21", "NFR-12")
async def test_a_refused_renewal_logs_how_long_the_lease_went_unrenewed(
    fake_runs: _Runs, sleeps: list[float], monkeypatch: pytest.MonkeyPatch
) -> None:
    """Diagnosing a lost lease needs to know whether renewals stalled (a blocked loop) or another driver took over."""
    handle = RunHandle(_ctx(lease_s=30.0), RUN_ID, TOKEN)
    ticks = [100.0, 110.0, 185.0]
    clock = SimpleNamespace(monotonic=lambda: ticks.pop(0) if len(ticks) > 1 else ticks[0])
    monkeypatch.setattr(runstate, "time", clock)
    warnings: list[tuple[str, dict[str, Any]]] = []
    monkeypatch.setattr(
        runstate.log, "warning", lambda msg, *a, extra=None, **k: warnings.append((msg, dict(extra or {})))
    )
    _renewals(fake_runs, [True, False])
    await asyncio.wait_for(handle._renew_loop(None), timeout=5)

    assert handle.lost
    msg, extra = warnings[-1]
    assert msg == "run lease refused: another driver owns the run"
    assert extra["run_id"] == RUN_ID and extra["since_last_renewal_s"] == 75.0 and extra["lease_s"] == 30.0


@pytest.mark.req("FT-21", "NFR-12")
async def test_short_lease_renews_at_least_every_second(fake_runs: _Runs, sleeps: list[float]) -> None:
    handle = RunHandle(_ctx(lease_s=1.5), RUN_ID, TOKEN)
    _renewals(fake_runs, [False])
    await asyncio.wait_for(handle._renew_loop(None), timeout=5)
    assert sleeps == [1.0]
    assert handle.lost


@pytest.mark.req("FT-21", "NFR-12")
async def test_start_and_stop_lease_renewal(fake_runs: _Runs, sleeps: list[float]) -> None:
    handle = RunHandle(_ctx(), RUN_ID, TOKEN)
    await handle.stop_lease_renewal()  # nothing started: a no-op
    renewed = asyncio.Event()
    beats: list[int] = []

    async def on_renew() -> None:
        beats.append(1)
        if len(beats) == 2:
            renewed.set()

    handle.start_lease_renewal(on_renew)
    task = handle._renewal
    assert task is not None
    await asyncio.wait_for(renewed.wait(), timeout=5)
    await handle.stop_lease_renewal()
    assert len(fake_runs.named("renew_lease")) >= 2
    assert handle._renewal is None
    assert task.cancelled()
    assert handle.lost is False and not handle.cancel_event.is_set()


@pytest.mark.req("FT-21", "NFR-12")
async def test_release_passes_delay_and_swallows_errors(fake_runs: _Runs) -> None:
    ctx = _ctx()
    handle = RunHandle(ctx, RUN_ID, TOKEN)
    await handle.release(delay_s=7.5)
    assert fake_runs.named("release_lease") == [((RUN_ID,), {"claim_token": TOKEN, "delay_seconds": 7.5})]
    ctx.database.fail_transaction = ConnectionError("db down")
    await handle.release()
    assert len(fake_runs.named("release_lease")) == 1


# ------------------------------------------------------------------------------------- checkpoints


@pytest.mark.req("FT-21", "NFR-12")
async def test_view_copies_the_row(fake_runs: _Runs) -> None:
    signature = {"category": "invariant_violation"}
    fake_runs.run = _run(reference_signature=signature, report={"summary": "x"})
    view = await RunHandle(_ctx(), RUN_ID, TOKEN).view()
    assert isinstance(view, RunView)
    assert view.status is RunStatus.SEARCHING
    assert view.reference_signature == signature and view.reference_signature is not signature
    assert view.report == {"summary": "x"}
    assert (await RunHandle(_ctx(), RUN_ID, TOKEN).view()).report == {"summary": "x"}
    fake_runs.run = _run()
    assert (await RunHandle(_ctx(), RUN_ID, TOKEN).view()).reference_signature is None


@pytest.mark.req("FT-21", "NFR-12")
async def test_checkpoint_raises_lease_lost(fake_runs: _Runs) -> None:
    handle = RunHandle(_ctx(), RUN_ID, TOKEN)
    handle.lost = True
    with pytest.raises(LeaseLost) as info:
        await handle.checkpoint()
    assert info.value.run_id == RUN_ID
    assert fake_runs.named("get_run") == []

    moved = RunHandle(_ctx(), RUN_ID, TOKEN)
    fake_runs.run = _run(claim_token="claim-b")
    with pytest.raises(LeaseLost):
        await moved.checkpoint()
    assert moved.lost is True


@pytest.mark.req("FR-39", "FT-21")
@pytest.mark.parametrize(
    "setup",
    ["status", "requested", "event"],
)
async def test_checkpoint_honours_cancellation(fake_runs: _Runs, setup: str) -> None:
    handle = RunHandle(_ctx(), RUN_ID, TOKEN)
    if setup == "status":
        fake_runs.run = _run(status=RunStatus.CANCELLING)
    elif setup == "requested":
        fake_runs.run = _run(cancel_requested_at=datetime(2026, 1, 1, tzinfo=UTC))
    else:
        handle.cancel_event.set()
    with pytest.raises(RunCancelled, match="cancellation requested"):
        await handle.checkpoint()
    assert fake_runs.named("reserve_usage") == []


@pytest.mark.req("FT-21", "NFR-12")
async def test_checkpoint_charges_whole_elapsed_seconds(fake_runs: _Runs) -> None:
    handle = RunHandle(_ctx(), RUN_ID, TOKEN)
    await handle.checkpoint()  # under one second since the claim: nothing charged
    assert fake_runs.named("reserve_usage") == []

    handle._charged_at = time.monotonic() - 5.6
    await handle.checkpoint()
    ((args, _),) = fake_runs.named("reserve_usage")
    assert args == (RUN_ID, runstate.runs.USAGE_WALL_SECONDS, 5.0)
    await handle.charge_wall_time()  # the clock was reset by the charge
    assert len(fake_runs.named("reserve_usage")) == 1


# ------------------------------------------------------------------------------------------ writes


@pytest.mark.req("FT-21", "NFR-12")
async def test_retry_count_and_reserve(fake_runs: _Runs) -> None:
    ctx = _ctx()
    ctx.database.session_obj.scalar = 2
    handle = RunHandle(ctx, RUN_ID, TOKEN)
    assert await handle.retry_count() == 2
    assert len(ctx.database.session_obj.statements) == 1
    await handle.reserve("llm_calls", 3.0)
    await handle.reserve("tool_calls")
    assert [args for args, _ in fake_runs.named("reserve_usage")] == [
        (RUN_ID, "llm_calls", 3.0),
        (RUN_ID, "tool_calls", 1.0),
    ]


@pytest.mark.req("FR-39", "FT-21")
async def test_transition_is_idempotent_and_attributed(fake_runs: _Runs) -> None:
    handle = RunHandle(_ctx(), RUN_ID, TOKEN)
    assert await handle.transition(RunStatus.SEARCHING, reason="resume") is RunStatus.SEARCHING
    assert fake_runs.named("transition") == []

    assert await handle.transition(RunStatus.VERIFYING, reason="candidate found", stage=Stage.VERIFY) is (
        RunStatus.VERIFYING
    )
    ((args, kwargs),) = fake_runs.named("transition")
    assert args == (RUN_ID, RunStatus.VERIFYING)
    assert kwargs["actor"] == "executor-synthetic"
    assert kwargs["reason"] == "candidate found" and kwargs["stage"] is Stage.VERIFY


@pytest.mark.req("FR-39", "FT-21")
async def test_ensure_status_skips_current_and_terminal_runs(fake_runs: _Runs) -> None:
    handle = RunHandle(_ctx(), RUN_ID, TOKEN)
    await handle.ensure_status(RunStatus.SEARCHING, reason="replayed")
    fake_runs.run = _run(status=RunStatus.COMPLETED)
    await handle.ensure_status(RunStatus.SEARCHING, reason="replayed")
    assert fake_runs.named("transition") == []
    fake_runs.run = _run(status=RunStatus.BASELINE)
    await handle.ensure_status(RunStatus.SEARCHING, reason="replayed")
    assert [args for args, _ in fake_runs.named("transition")] == [(RUN_ID, RunStatus.SEARCHING)]


@pytest.mark.req("FT-21", "NFR-12")
async def test_stage_progress_and_events_use_the_current_stage(fake_runs: _Runs) -> None:
    handle = RunHandle(_ctx(), RUN_ID, TOKEN)
    await handle.event(RunEventType.STATUS_CHANGED, {"n": 0})
    await handle.stage(Stage.VERIFY, detail="3 replays")
    assert handle.current_stage is Stage.VERIFY
    await handle.progress(Stage.VERIFY, 1, 3, message="replay 1/3")
    await handle.event(RunEventType.STATUS_CHANGED, {"n": 1})
    await handle.event(RunEventType.STATUS_CHANGED, {"n": 2}, stage=Stage.PACKAGE)

    assert fake_runs.named("stage_started") == [((RUN_ID, Stage.VERIFY), {"detail": "3 replays"})]
    assert fake_runs.named("update_progress") == [
        ((RUN_ID,), {"stage": Stage.VERIFY, "done": 1, "total": 3, "message": "replay 1/3"})
    ]
    events = fake_runs.named("append_event")
    assert [kw["stage"] for _, kw in events] == [None, Stage.VERIFY, Stage.PACKAGE]
    assert all(kw["state"] is RunStatus.SEARCHING for _, kw in events)
    assert [kw["payload"] for _, kw in events] == [{"n": 0}, {"n": 1}, {"n": 2}]
