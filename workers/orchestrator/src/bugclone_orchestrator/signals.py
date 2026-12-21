# SPDX-License-Identifier: Apache-2.0
"""Control-flow outcomes of a workflow step.

These are not errors of the platform: they tell the run driver how to leave the current attempt
(pause for a human, stop because the lease moved to another worker, honour a cancellation, retry
later). Typed platform failures stay ``bugclone_domain.errors.BugCloneError`` subclasses.
"""

from __future__ import annotations

from bugclone_domain.enums import RunStatus, Verdict


class WorkflowSignal(Exception):
    """Base class of driver control-flow signals."""


class WaitForApproval(WorkflowSignal):
    def __init__(self, approval_id: str, reason: str) -> None:
        super().__init__(reason)
        self.approval_id = approval_id
        self.reason = reason


class WaitForInput(WorkflowSignal):
    def __init__(self, reason: str) -> None:
        super().__init__(reason)
        self.reason = reason


class RunCancelled(WorkflowSignal):
    def __init__(self, reason: str = "cancellation requested") -> None:
        super().__init__(reason)
        self.reason = reason


class LeaseLost(WorkflowSignal):
    def __init__(self, run_id: str) -> None:
        super().__init__(f"run lease lost: {run_id}")
        self.run_id = run_id


class RetryLater(WorkflowSignal):
    """A transient condition (infrastructure, contention): retry the step after ``delay_s``."""

    def __init__(self, reason: str, *, delay_s: float | None = None) -> None:
        super().__init__(reason)
        self.reason = reason
        self.delay_s = delay_s


class FinishRun(WorkflowSignal):
    """End the run with a terminal status after the workflow already recorded its outcome."""

    def __init__(self, status: RunStatus, *, reason: str, verdict: Verdict | None = None) -> None:
        super().__init__(reason)
        self.status = status
        self.reason = reason
        self.verdict = verdict
