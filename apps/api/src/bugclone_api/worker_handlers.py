"""Outbox handlers owned by the API package (entry point group ``bugclone.worker_handlers``, name ``api``).

The orchestrator worker loads ``create_handlers(ctx)`` and dispatches outbox events by type. ``ctx`` is the
orchestrator's ``WorkerContext``; this module only needs:

* ``ctx.database`` - the control-plane :class:`bugclone_api.db.Database` (the same metadata DB the API uses);
* ``ctx.settings`` - optional; ``web_url`` is read from it when present (approval links in receipts);
* ``ctx.integration_transport`` - optional ``httpx.AsyncBaseTransport`` override (tests).

Handlers raise ``BugCloneError`` subclasses for typed, final failures; anything else is retried by the
worker (only provider rate limiting is surfaced that way).
"""

from __future__ import annotations

from collections.abc import Awaitable, Callable, Mapping
from typing import Any

from bugclone_api.db import Database
from bugclone_api.services import audit, integrations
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

    return {
        integrations.PUBLISH_EVENT: publish,
        integrations.WEBHOOK_EVENT: webhook_received,
    }
