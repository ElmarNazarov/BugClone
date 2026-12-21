# SPDX-License-Identifier: Apache-2.0
"""Deterministic Temporal workflow: drive one run until it is terminal (imports only temporalio).

Each iteration executes the ``bugclone.drive_run`` activity (one claim of the run by the shared
:class:`~bugclone_orchestrator.workflow.driver.RunDriver`). Paused runs wait for the ``resume``
signal (sent on ``approval.decided`` / ``run.cancel``) or a bounded poll timer; retrying runs sleep
for the backoff the driver chose. Activity receipts keep side effects exactly-once across retries.
"""

from __future__ import annotations

from datetime import timedelta

from temporalio import workflow
from temporalio.common import RetryPolicy

from bugclone_orchestrator.temporal import DRIVE_ACTIVITY, RESUME_SIGNAL, WORKFLOW_NAME

TERMINAL = frozenset({"COMPLETED", "CANCELLED", "FAILED", "BUDGET_EXHAUSTED", "POLICY_DENIED"})
PAUSED = frozenset({"WAITING_APPROVAL", "WAITING_INPUT"})
PAUSE_POLL = timedelta(minutes=5)
MAX_ITERATIONS = 10_000


@workflow.defn(name=WORKFLOW_NAME)
class BugCloneRunWorkflow:
    def __init__(self) -> None:
        self._resume = False

    @workflow.signal(name=RESUME_SIGNAL)  # type: ignore[untyped-decorator,unused-ignore]
    def resume(self) -> None:
        self._resume = True

    @workflow.run  # type: ignore[untyped-decorator,unused-ignore]
    async def run(self, run_id: str) -> str:
        status = "QUEUED"
        for _ in range(MAX_ITERATIONS):
            result: dict[str, object] = await workflow.execute_activity(
                DRIVE_ACTIVITY,
                run_id,
                start_to_close_timeout=timedelta(hours=12),
                heartbeat_timeout=timedelta(minutes=3),
                retry_policy=RetryPolicy(
                    initial_interval=timedelta(seconds=5),
                    backoff_coefficient=2.0,
                    maximum_interval=timedelta(minutes=5),
                ),
            )
            status = str(result.get("status") or "UNKNOWN")
            if status in TERMINAL:
                return status
            if status in PAUSED:
                self._resume = False
                try:
                    await workflow.wait_condition(lambda: self._resume, timeout=PAUSE_POLL)
                except TimeoutError:
                    pass
                continue
            delay = float(result.get("delay_s") or 5.0)  # type: ignore[arg-type]
            await workflow.sleep(timedelta(seconds=max(1.0, min(delay, 3600.0))))
        return status
