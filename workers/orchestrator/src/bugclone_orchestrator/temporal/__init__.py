# SPDX-License-Identifier: Apache-2.0
"""Temporal backend (``BUGCLONE_WORKFLOW_BACKEND=temporal``).

The Temporal workflow is a thin durable loop around the *same* run driver the local executor uses
(one activity = one claim of the run). ``temporalio`` is imported lazily: it is only a dependency on
Linux (its Rust bridge is blocked by Windows Smart App Control on the development host), and every
entry point reports an honest BLOCKED status with remediation when it is missing.
"""

from __future__ import annotations

import importlib.util
from dataclasses import dataclass
from typing import Any

TASK_QUEUE = "bugclone-runs"
WORKFLOW_NAME = "BugCloneRun"
DRIVE_ACTIVITY = "bugclone.drive_run"
RESUME_SIGNAL = "resume"


@dataclass(frozen=True)
class TemporalStatus:
    available: bool
    status: str
    message: str
    remediation: str | None = None

    def as_dict(self) -> dict[str, Any]:
        return {
            "available": self.available,
            "status": self.status,
            "message": self.message,
            "remediation": self.remediation,
        }


def temporal_status() -> TemporalStatus:
    if importlib.util.find_spec("temporalio") is None:
        return TemporalStatus(
            available=False,
            status="BLOCKED",
            message="the temporalio SDK is not installed in this environment",
            remediation=(
                "temporalio is a Linux-only dependency of bugclone-orchestrator (its native bridge is not "
                "allowed on this host); run `python -m bugclone_orchestrator temporal-worker` in the Linux "
                "worker container (compose profile with Temporal), or use the default local backend: "
                "`python -m bugclone_orchestrator worker`"
            ),
        )
    return TemporalStatus(available=True, status="READY", message="temporalio is available")


__all__ = ["DRIVE_ACTIVITY", "RESUME_SIGNAL", "TASK_QUEUE", "WORKFLOW_NAME", "TemporalStatus", "temporal_status"]
