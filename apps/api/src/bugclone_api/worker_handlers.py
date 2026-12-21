# SPDX-License-Identifier: Apache-2.0
"""Outbox handlers owned by the API package (entry point group ``bugclone.worker_handlers``, name ``api``).

The orchestrator worker loads ``create_handlers(ctx)`` and dispatches outbox events by type. ``ctx`` is the
orchestrator's ``WorkerContext``; this module only needs:

* ``ctx.database`` - the control-plane :class:`bugclone_api.db.Database` (the same metadata DB the API uses);
* ``ctx.settings`` - optional; ``web_url`` is read from it when present (approval links in receipts);
* ``ctx.integration_transport`` - optional ``httpx.AsyncBaseTransport`` override (tests);
* ``ctx.get_ports()`` or ``ctx.ports`` - optional :class:`bugclone_api.ports.Ports` (artifact store) for the
  visual timeline build; without them the default ports are loaded from ``ctx.settings`` on first use.

Handlers raise ``BugCloneError`` subclasses for typed, final failures; anything else is retried by the
worker (only provider rate limiting is surfaced that way).
"""

from __future__ import annotations

from collections.abc import Awaitable, Callable, Mapping
from pathlib import Path
from typing import Any

from bugclone_api.db import Database
from bugclone_api.ports import Ports, load_default_ports
from bugclone_api.services import audit, integrations, visual_lab
from bugclone_domain.errors import ValidationFailedError

Handler = Callable[[dict[str, Any]], Awaitable[None]]


def _database(ctx: Any) -> Database:
    database = getattr(ctx, "database", None)
    if not isinstance(database, Database):
        raise TypeError("worker context must provide the control-plane bugclone_api.db.Database as ctx.database")
    return database


def _str(payload: Mapping[str, Any], key: str) -> str:
    value = payload.get(key)
    if not isinstance(value, str) or not value or len(value) > 64:
        raise ValidationFailedError(f"outbox payload field {key!r} is missing or invalid")
    return value


def _ports(ctx: Any) -> Ports:
    getter = getattr(ctx, "get_ports", None)
    if callable(getter):
        ports = getter()
        if isinstance(ports, Ports):
            return ports
    ports = getattr(ctx, "ports", None)
    if isinstance(ports, Ports):
        return ports
    settings = getattr(ctx, "settings", None)
    if settings is None:
        raise TypeError("worker context must provide ports or settings for the visual timeline build")
    ports = load_default_ports(settings)
    ctx.ports = ports
    return ports


def _tmp_root(ctx: Any) -> Path:
    settings = getattr(ctx, "settings", None)
    tmp_dir = getattr(settings, "tmp_dir", None)
    if isinstance(tmp_dir, Path):
        return tmp_dir
    home = getattr(ctx, "home", None)
    if isinstance(home, Path):
        return home / "tmp"
    raise TypeError("worker context must provide settings.tmp_dir or home for the visual timeline build")


def create_handlers(ctx: Any) -> Mapping[str, Handler]:
    database = _database(ctx)
    settings = getattr(ctx, "settings", None)
    web_url = getattr(settings, "web_url", None)
    transport = getattr(ctx, "integration_transport", None)

    async def publish(payload: dict[str, Any]) -> None:
        """``integration.publish``: deliver one approved publication exactly once."""
        await integrations.perform_publication(
            database, _str(payload, "publication_id"), transport=transport, web_url=web_url
        )

    async def webhook_received(payload: dict[str, Any]) -> None:
        """``integration.webhook.received``: record the normalized event for the project's activity feed.

        Webhooks never start runs or imports on their own (TH-01); ``suggested_action`` is surfaced to humans.
        """
        project_id = _str(payload, "project_id")
        raw_event = payload.get("event")
        event: dict[str, Any] = raw_event if isinstance(raw_event, dict) else {}
        async with database.transaction() as session:
            await audit.record(
                session,
                operation="integration.webhook.processed",
                project_id=project_id,
                subject_ref=f"webhook_receipt:{payload.get('receipt_id')}" if payload.get("receipt_id") else None,
                metadata={
                    "provider": str(payload.get("provider", ""))[:32],
                    "kind": str(event.get("kind", ""))[:32],
                    "suggested_action": str(event.get("suggested_action", "none"))[:32],
                },
            )

    async def visual_timeline_build(payload: dict[str, Any]) -> None:
        """``case.visual_timeline.build``: build the case's visual timeline (FP-09) with the worker's media tools.

        A stale message (the case's visual evidence changed since) is a no-op; a failed build is recorded as
        ``FAILED`` with the reason on the timeline instead of being retried."""
        key = payload.get("evidence_key")
        if not isinstance(key, str) or not key or len(key) > 80:
            raise ValidationFailedError("outbox payload field 'evidence_key' is missing or invalid")
        await visual_lab.build(
            database, _ports(ctx), tmp_root=_tmp_root(ctx), case_id=_str(payload, "case_id"), key=key
        )

    return {
        integrations.PUBLISH_EVENT: publish,
        integrations.WEBHOOK_EVENT: webhook_received,
        visual_lab.BUILD_EVENT: visual_timeline_build,
    }
