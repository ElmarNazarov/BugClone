# SPDX-License-Identifier: Apache-2.0
"""Run driver: one claimed run from lease to the next durable status (NFR-12, NFR-13, NFR-14).

The driver owns the run lease (renewed in the background), dispatches to the workflow of the run
kind and maps every way a workflow can stop to a status transition:

* waiting for a human approval / input -> WAITING_APPROVAL / WAITING_INPUT (lease released);
* cooperative cancellation -> CANCELLED; budget -> BUDGET_EXHAUSTED; policy -> POLICY_DENIED;
* transient problems -> RETRYING with exponential backoff, FAILED after ``max_run_retries``;
* typed errors -> FAILED with the error code and remediation in the run report.

Sandboxes are cleaned up on every path; a lost lease stops the driver without any further write.
"""

from __future__ import annotations

import asyncio
import contextlib
import json
import time
from typing import Any

from bugclone_api.services import runs
from bugclone_domain.enums import RunKind, RunStatus, Stage, Verdict
from bugclone_domain.errors import (
    BudgetExhaustedError,
    BugCloneError,
    ConflictError,
    InvalidStateTransition,
    PolicyDeniedError,
)
from bugclone_domain.state import RUN_PAUSED, RUN_TERMINAL
from bugclone_orchestrator.context import error_text
from bugclone_orchestrator.logs import get_logger
from bugclone_orchestrator.runstate import RunHandle
from bugclone_orchestrator.signals import (
    FinishRun,
    LeaseLost,
    RetryLater,
    RunCancelled,
    WaitForApproval,
    WaitForInput,
)
from bugclone_orchestrator.workflow.reproduce import ReproduceWorkflow
from bugclone_orchestrator.workflow.target import BuildNeedsEgress

log = get_logger("driver")
SUPPORTED_KINDS = frozenset({RunKind.REPRODUCE, RunKind.DISCOVERY_VERIFY, RunKind.REPLAY, RunKind.VERIFY_FIX})


def make_workflow(ctx: Any, handle: RunHandle, kind: RunKind) -> Any:
    if kind in (RunKind.REPRODUCE, RunKind.DISCOVERY_VERIFY):
        return ReproduceWorkflow(ctx, handle)
    from bugclone_orchestrator.workflow.replay_run import FixRunWorkflow, ReplayRunWorkflow

    if kind == RunKind.REPLAY:
        return ReplayRunWorkflow(ctx, handle)
    if kind == RunKind.VERIFY_FIX:
        return FixRunWorkflow(ctx, handle)
    raise PolicyDeniedError(f"run kind {kind.value} is not executed by the local worker")


def _reason(exc: BaseException) -> str:
    if isinstance(exc, BugCloneError):
        remediation = (exc.details or {}).get("remediation")
        text = exc.message + (f" (remediation: {remediation})" if remediation else "")
        return str(text[:900])
    return error_text(exc)


def _error_report(exc: BaseException) -> dict[str, Any]:
    report: dict[str, Any] = {"error": {"type": type(exc).__name__, "message": _reason(exc)}}
    if isinstance(exc, BugCloneError):
        report["error"]["code"] = exc.code.value if exc.code else None
        details = exc.details or {}
        if details.get("remediation"):
            report["error"]["remediation"] = str(details["remediation"])[:500]
    encoded: dict[str, Any] = json.loads(json.dumps(report, default=str))
    return encoded


class RunDriver:
    def __init__(self, ctx: Any, run_id: str, claim_token: str) -> None:
        self.ctx = ctx
        self.handle = RunHandle(ctx, run_id, claim_token)
        self.run_id = run_id
        self.workflow: Any | None = None

    async def drive(self) -> RunStatus | None:
        """Execute the run until it pauses, retries or ends. Returns the resulting status."""
        started = time.monotonic()
        view = await self.handle.view()
        self.ctx.register_run(self.run_id, self.handle)
        self.handle.start_lease_renewal()
        outcome: RunStatus | None = None
        interrupted = False
        try:
            if view.status == RunStatus.CANCELLING:
                outcome = await self._cancelled("cancelled before execution")
                return outcome
            self.workflow = make_workflow(self.ctx, self.handle, view.kind)
            await self.workflow.execute()
            outcome = (await self.handle.view()).status
        except asyncio.CancelledError:
            interrupted = True  # worker shutdown: clean up, release the lease, keep the run resumable
            raise
        except LeaseLost:
            log.warning("run lease lost; stopping without further writes", extra={"run_id": self.run_id})
            outcome = None
        except RunCancelled as exc:
            outcome = await self._cancelled(exc.reason)
        except WaitForApproval as wait:
            outcome = await self._wait_approval(wait)
        except WaitForInput as wait:
            outcome = await self._pause(
                RunStatus.WAITING_INPUT, reason=wait.reason, verdict=Verdict.NEEDS_INPUT, approval_id=None
            )
        except FinishRun as finish:
            outcome = await self._finish(finish)
        except BudgetExhaustedError as exc:
            outcome = await self._terminal(RunStatus.BUDGET_EXHAUSTED, exc)
        except PolicyDeniedError as exc:
            outcome = await self._terminal(RunStatus.POLICY_DENIED, exc)
        except (RetryLater, ConflictError, BuildNeedsEgress) as exc:
            outcome = await self._retry(exc, delay=getattr(exc, "delay_s", None))
        except InvalidStateTransition as exc:
            outcome = await self._after_conflict(exc)
        except BugCloneError as exc:
            outcome = await self._terminal(RunStatus.FAILED, exc)
        except Exception as exc:  # unexpected: retried with backoff, then FAILED
            log.exception("run step failed unexpectedly", extra={"run_id": self.run_id})
            outcome = await self._retry(exc, delay=None)
        finally:
            await self.handle.stop_lease_renewal()
            await self._cleanup(outcome if not interrupted else RunStatus.RETRYING)
            if interrupted:
                with contextlib.suppress(Exception):
                    await self.handle.release(delay_s=0.0)
            self.ctx.unregister_run(self.run_id)
            if outcome in RUN_TERMINAL:
                await self._observe_terminal(outcome, started)
        return outcome

    # ------------------------------------------------------------------ outcomes
    async def _cleanup(self, outcome: RunStatus | None) -> None:
        if self.workflow is None:
            return
        reason = outcome.value.lower() if outcome is not None else "lease_lost"
        try:
            await self.workflow.cleanup(reason=reason)
        except Exception as exc:
            log.warning("cleanup failed", extra={"run_id": self.run_id, "error": type(exc).__name__})

    async def _current(self) -> RunStatus:
        return (await self.handle.view()).status

    async def _cancelled(self, reason: str) -> RunStatus:
        await self._cleanup(RunStatus.CANCELLED)
        self.workflow = None
        status = await self._current()
        if status in RUN_TERMINAL:
            return status
        if status != RunStatus.CANCELLING:
            await self.handle.transition(RunStatus.CANCELLING, reason=reason)
        await self.handle.transition(RunStatus.CANCELLED, reason=reason, stage=Stage.CLEANUP)
        return RunStatus.CANCELLED

    async def _pause(
        self, target: RunStatus, *, reason: str, verdict: Verdict | None, approval_id: str | None
    ) -> RunStatus:
        status = await self._current()
        if status in RUN_TERMINAL or status in RUN_PAUSED:
            return status
        if status == RunStatus.CANCELLING:
            return await self._cancelled("cancelled while waiting")
        await self.handle.transition(
            target,
            reason=reason,
            verdict=verdict,
            waiting_reason=reason,
            pending_approval_id=approval_id,
        )
        return target

    async def _wait_approval(self, wait: WaitForApproval) -> RunStatus:
        status = await self._current()
        if status == RunStatus.CANCELLING:
            return await self._cancelled("cancelled while an approval was pending")
        if status not in (RunStatus.PLANNING, RunStatus.PACKAGING) and status not in RUN_TERMINAL | RUN_PAUSED:
            if status == RunStatus.QUEUED:
                await self.handle.transition(RunStatus.INGESTING, reason="checking approvals")
            elif status != RunStatus.RETRYING:
                await self.handle.transition(RunStatus.RETRYING, reason="re-planning for a new approval")
            await self.handle.transition(RunStatus.PLANNING, reason="approval required")
        return await self._pause(
            RunStatus.WAITING_APPROVAL, reason=wait.reason, verdict=None, approval_id=wait.approval_id
        )

    async def _finish(self, finish: FinishRun) -> RunStatus:
        if finish.status == RunStatus.COMPLETED:
            verdict = finish.verdict or Verdict.NOT_EVALUATED
            async with self.ctx.database.transaction() as session:
                await runs.set_outcome(session, self.run_id, verdict=verdict, report={"reason": finish.reason})
        await self.handle.transition(finish.status, reason=finish.reason, verdict=finish.verdict)
        return finish.status

    async def _terminal(self, target: RunStatus, exc: BaseException) -> RunStatus:
        await self._cleanup(target)
        self.workflow = None
        status = await self._current()
        if status in RUN_TERMINAL:
            return status
        if status == RunStatus.CANCELLING and target != RunStatus.FAILED:
            return await self._cancelled("cancelled")
        with contextlib.suppress(BugCloneError):
            async with self.ctx.database.transaction() as session:
                await runs.set_outcome(
                    session,
                    self.run_id,
                    verdict=Verdict.INCONCLUSIVE if target == RunStatus.BUDGET_EXHAUSTED else Verdict.NOT_EVALUATED,
                    report=_error_report(exc),
                )
        await self.handle.transition(target, reason=_reason(exc), stage=Stage.CLEANUP)
        log.info("run ended", extra={"run_id": self.run_id, "status": target.value})
        return target

    async def _retry(self, exc: BaseException, *, delay: float | None) -> RunStatus:
        status = await self._current()
        if status in RUN_TERMINAL or status in RUN_PAUSED:
            return status
        if status == RunStatus.CANCELLING:
            return await self._cancelled("cancelled")
        retries = await self.handle.retry_count()
        if retries >= self.ctx.config.max_run_retries:
            return await self._terminal(RunStatus.FAILED, exc)
        await self._cleanup(RunStatus.RETRYING)
        self.workflow = None
        if status != RunStatus.RETRYING:
            await self.handle.transition(RunStatus.RETRYING, reason=_reason(exc))
        wait = delay if delay is not None else self.ctx.config.retry_delay(retries + 1)
        await self.handle.release(delay_s=wait)
        return RunStatus.RETRYING

    async def _after_conflict(self, exc: InvalidStateTransition) -> RunStatus:
        status = await self._current()
        if status == RunStatus.CANCELLING:
            return await self._cancelled("cancelled")
        if status in RUN_TERMINAL or status in RUN_PAUSED:
            return status
        return await self._terminal(RunStatus.FAILED, exc)

    async def _observe_terminal(self, status: RunStatus, started: float) -> None:
        view = await self.handle.view()
        duration = None
        if view.started_at is not None:
            from datetime import UTC, datetime

            begun = view.started_at if view.started_at.tzinfo else view.started_at.replace(tzinfo=UTC)
            duration = (datetime.now(UTC) - begun).total_seconds()
        self.ctx.metrics.run_finished(
            outcome=status.value, profile=str(getattr(view.profile, "value", view.profile)), duration_s=duration
        )
        log.info(
            "run finished",
            extra={
                "run_id": self.run_id,
                "status": status.value,
                "verdict": view.verdict.value if view.verdict else None,
                "claim_seconds": round(time.monotonic() - started, 3),
            },
        )


async def drive_run(ctx: Any, run_id: str, claim_token: str) -> RunStatus | None:
    return await RunDriver(ctx, run_id, claim_token).drive()
