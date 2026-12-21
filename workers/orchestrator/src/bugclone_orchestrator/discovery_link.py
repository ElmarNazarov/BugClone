# SPDX-License-Identifier: Apache-2.0
"""Worker side of autonomous discovery (§21.7-21.8, BD-17, BD-21, DT-13).

* **Verdict adoption**: when a ``DISCOVERY_VERIFY`` run ends, the finding it was enqueued for adopts
  the run's verdict through ``services.discovery.sync_finding``. A finding becomes ``VERIFIED_DEFECT``
  only through this path, and only when the run itself carries strict evidence (recorded reference
  signature, >= 3 matching replays, passing negative control).
* **Approvals**: ``approval.decided`` queues (or denies) the campaigns and schedules waiting on the
  approval, so a campaign starts without anybody reading it first.
* **Schedules**: the executor fires due, approved campaign schedules periodically.

Everything here goes through ``bugclone_api.services.discovery``; the discovery engine package itself
is only needed to compute the next cron occurrence and is imported lazily by that service.
"""

from __future__ import annotations

from datetime import datetime
from typing import Any

from bugclone_domain.enums import RunKind
from bugclone_domain.errors import BackendUnavailableError
from bugclone_orchestrator.logs import get_logger

log = get_logger("discovery")


async def adopt_discovery_verdict(ctx: Any, run_id: str) -> str | None:
    """Adopt a finished verification run's verdict into its finding. Returns the finding id when the
    finding changed, else ``None`` (other run kinds, unfinished runs, already adopted)."""
    from bugclone_api.db.models import Run
    from bugclone_api.services import discovery

    async with ctx.database.transaction() as session:
        run = await session.get(Run, run_id)
        if run is None or run.kind != RunKind.DISCOVERY_VERIFY:
            return None
        finding = await discovery.adopt_run_verdict(session, run_id)
        changed = None if finding is None else finding.id
    if changed is not None:
        log.info("discovery finding adopted a verification verdict", extra={"run_id": run_id, "finding_id": changed})
    return changed


async def reconcile_discovery_approval(ctx: Any, approval_id: str) -> tuple[list[str], list[str]]:
    """Campaigns and schedules waiting on ``approval_id`` that were queued, denied or activated."""
    from bugclone_api.services import discovery

    async with ctx.database.transaction() as session:
        campaigns, schedules = await discovery.reconcile_approval(session, approval_id)
    if campaigns or schedules:
        log.info(
            "discovery approvals reconciled",
            extra={"approval_id": approval_id, "campaigns": len(campaigns), "schedules": len(schedules)},
        )
    return campaigns, schedules


async def fire_due_schedules(ctx: Any, *, now: datetime | None = None) -> list[str]:
    """Create the campaigns of approved, enabled schedules that are due. Without the discovery
    package installed nothing is due (``BACKEND_UNAVAILABLE`` is logged once per call, not raised)."""
    from bugclone_api.services import discovery

    ttl = ctx.config.approval_ttl_s or int(getattr(ctx.settings, "approval_ttl_seconds", 3600))
    try:
        async with ctx.database.transaction() as session:
            created = await discovery.fire_due_schedules(session, now=now, approval_ttl_seconds=int(ttl))
            ids = [c.id for c in created]
    except BackendUnavailableError as exc:
        log.warning("discovery schedules not fired", extra={"error": exc.message[:200]})
        return []
    if ids:
        log.info("discovery schedules fired", extra={"campaigns": len(ids)})
    return ids


__all__ = ["adopt_discovery_verdict", "fire_due_schedules", "reconcile_discovery_approval"]
