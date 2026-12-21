# SPDX-License-Identifier: Apache-2.0
"""Project integrations (Master §12, FP-21, FP-22): configuration with secret references only, connection
tests, issue import, signed webhooks and approval-gated outbound publishing via ``bugclone_integrations``.

* Configuration rows store ``secret_ref`` / ``webhook_secret_ref`` references (``env:NAME``, ``file:/path``,
  ``keyring:name``); secret values are resolved only in the process that talks to the provider.
* Outbound writes are two-phase: :func:`request_publication` renders and sanitizes the payload, stores the
  preview and asks for a ``PUBLISH_ISSUE`` / ``CREATE_PULL_REQUEST`` approval bound to its ``spec_hash``;
  only an approval decision queues ``integration.publish``; :func:`perform_publication` (worker side)
  validates and consumes the approval through :class:`DbApprovalLedger` and records the receipt through
  :class:`DbPublishReceiptStore`.
* Webhook deliveries are deduplicated by :class:`DbDeliveryStore` in ``webhook_receipts`` within the
  request transaction (a rolled-back request releases its claim, so provider retries still work).
"""

from __future__ import annotations

import hashlib
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Any, Literal

import httpx
from sqlalchemy import select, update
from sqlalchemy.exc import IntegrityError as SAIntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from bugclone_api.db import Database
from bugclone_api.db.models import Approval, IntegrationPublication, ProjectIntegration, WebhookReceipt
from bugclone_api.errors import IdempotencyConflictError
from bugclone_api.services import approvals, audit, outbox
from bugclone_api.services._common import sanitize_text, utcnow
from bugclone_api.views import approval_out
from bugclone_domain.enums import ApprovalStatus, ApprovalType
from bugclone_domain.errors import NotFoundError
from bugclone_domain.ids import new_id
from bugclone_domain.models.api import IntegrationConfig, IntegrationOut, IntegrationTestOut
from bugclone_integrations import (
    DefaultRedactor,
    DefaultSecretResolver,
    IntegrationError,
    Publisher,
    PublishPreview,
    PublishReceipt,
    PullRequestProposal,
    RateLimitedError,
    ReportDocument,
    SecretResolver,
    UnsupportedOperationError,
    get_integration,
    integration_out,
    validate_integration_config,
)
from bugclone_integrations.publisher import TargetLike

PUBLISH_EVENT = "integration.publish"
WEBHOOK_EVENT = "integration.webhook.received"

PublicationStatus = Literal["AWAITING_APPROVAL", "QUEUED", "PUBLISHED", "FAILED", "REJECTED", "EXPIRED"]
AWAITING: PublicationStatus = "AWAITING_APPROVAL"
QUEUED: PublicationStatus = "QUEUED"
PUBLISHED: PublicationStatus = "PUBLISHED"
FAILED: PublicationStatus = "FAILED"
REJECTED: PublicationStatus = "REJECTED"
PUBLISH_APPROVAL_TYPES = frozenset({ApprovalType.PUBLISH_ISSUE, ApprovalType.CREATE_PULL_REQUEST})
MAX_DELIVERY_KEY = 200
MAX_WEBHOOK_CANDIDATES = 100


# ------------------------------------------------------------------------------------------ configuration
def to_config(row: ProjectIntegration) -> IntegrationConfig:
    return IntegrationConfig(
        enabled=row.enabled,
        settings=dict(row.settings or {}),
        secret_ref=row.secret_ref,
        webhook_secret_ref=row.webhook_secret_ref,
    )


def to_out(row: ProjectIntegration) -> IntegrationOut:
    return integration_out(row.project_id, row.provider, to_config(row), last_test_ok=row.last_test_ok)


def canonical_provider(provider: str) -> str:
    """Known provider name (``NOT_FOUND`` for anything else, without echoing the input)."""
    return str(get_integration(provider).provider)


async def get_row(session: AsyncSession, project_id: str, provider: str) -> ProjectIntegration | None:
    return (
        await session.execute(
            select(ProjectIntegration).where(
                ProjectIntegration.project_id == project_id, ProjectIntegration.provider == provider
            )
        )
    ).scalar_one_or_none()


async def require_row(session: AsyncSession, project_id: str, provider: str) -> ProjectIntegration:
    row = await get_row(session, project_id, provider)
    if row is None:
        raise NotFoundError("integration is not configured for this project", details={"provider": provider})
    return row


async def upsert(
    session: AsyncSession, *, project_id: str, provider: str, config: IntegrationConfig
) -> tuple[ProjectIntegration, bool]:
    """Validate (settings schema, secret refs only, no pasted secrets) and store. Returns ``(row, created)``."""
    provider = canonical_provider(provider)
    validate_integration_config(provider, config)
    row = await get_row(session, project_id, provider)
    created = row is None
    if row is None:
        row = ProjectIntegration(id=new_id(), project_id=project_id, provider=provider)
        session.add(row)
    changed_connection = (
        created
        or row.settings != dict(config.settings)
        or row.secret_ref != config.secret_ref
        or row.enabled != config.enabled
    )
    row.enabled = config.enabled
    row.settings = dict(config.settings)
    row.secret_ref = config.secret_ref
    row.webhook_secret_ref = config.webhook_secret_ref
    row.live_verified = False
    if changed_connection:
        row.last_test_ok = None
        row.last_tested_at = None
    await session.flush()
    return row, created


def secret_resolver() -> SecretResolver:
    return DefaultSecretResolver()


async def test_connection(
    row: ProjectIntegration,
    *,
    transport: httpx.AsyncBaseTransport | None = None,
    secrets: SecretResolver | None = None,
) -> IntegrationTestOut:
    """Call the provider's read-only connection check. Never raises for provider-side problems."""
    descriptor = get_integration(row.provider)
    try:
        client = descriptor.client(
            to_config(row),
            project_id=row.project_id,
            secrets=secrets or secret_resolver(),
            transport=transport,
            redactor=DefaultRedactor(),
        )
    except UnsupportedOperationError as exc:
        return IntegrationTestOut(provider=row.provider, ok=False, detail=exc.message)
    except IntegrationError as exc:
        return IntegrationTestOut(provider=row.provider, ok=False, detail=exc.message)
    try:
        async with client:
            return await client.test_connection()
    except IntegrationError as exc:
        return IntegrationTestOut(provider=row.provider, ok=False, detail=exc.message)


def record_test(row: ProjectIntegration, result: IntegrationTestOut) -> None:
    row.last_test_ok = result.ok
    row.last_tested_at = utcnow()


# ------------------------------------------------------------------------------------------ webhooks
def _delivery_key(key: str) -> str:
    if len(key) <= MAX_DELIVERY_KEY:
        return key
    return "sha256:" + hashlib.sha256(key.encode("utf-8")).hexdigest()


class DbDeliveryStore:
    """``bugclone_integrations.webhooks.DeliveryStore`` over ``webhook_receipts`` (request transaction).

    A claim is an INSERT on the unique ``(provider, delivery_id)`` inside a savepoint; an existing claim
    older than ``ttl_s`` is re-claimed with a conditional UPDATE (the provider's replay window passed).
    """

    def __init__(self, session: AsyncSession, *, project_id: str | None, payload_sha256: str) -> None:
        self._session = session
        self._project_id = project_id
        self._payload_sha256 = payload_sha256
        self.receipt_id: str | None = None

    async def claim(self, provider: str, delivery_id: str, *, ttl_s: int) -> bool:
        key = _delivery_key(delivery_id)
        now = utcnow()
        receipt = WebhookReceipt(
            id=new_id(),
            provider=provider,
            delivery_id=key,
            project_id=self._project_id,
            signature_valid=True,
            payload_sha256=self._payload_sha256,
            status="claimed",
            received_at=now,
        )
        try:
            async with self._session.begin_nested():
                self._session.add(receipt)
                await self._session.flush()
        except SAIntegrityError:
            reclaimed = await self._session.execute(
                update(WebhookReceipt)
                .where(
                    WebhookReceipt.provider == provider,
                    WebhookReceipt.delivery_id == key,
                    WebhookReceipt.received_at < now - timedelta(seconds=ttl_s),
                )
                .values(received_at=now, status="claimed", payload_sha256=self._payload_sha256)
                .execution_options(synchronize_session=False)
            )
            if reclaimed.rowcount != 1:  # type: ignore[attr-defined]
                return False
            self.receipt_id = (
                await self._session.execute(
                    select(WebhookReceipt.id).where(
                        WebhookReceipt.provider == provider, WebhookReceipt.delivery_id == key
                    )
                )
            ).scalar_one()
            return True
        self.receipt_id = receipt.id
        return True


async def webhook_candidates(
    session: AsyncSession, provider: str, project_id: str | None
) -> Sequence[ProjectIntegration]:
    """Opted-in integrations that may own a delivery (explicit project first, else every opted-in one)."""
    stmt = select(ProjectIntegration).where(
        ProjectIntegration.provider == provider,
        ProjectIntegration.enabled.is_(True),
        ProjectIntegration.webhook_secret_ref.is_not(None),
    )
    if project_id is not None:
        stmt = stmt.where(ProjectIntegration.project_id == project_id)
    stmt = stmt.order_by(ProjectIntegration.project_id).limit(MAX_WEBHOOK_CANDIDATES)
    return (await session.execute(stmt)).scalars().all()


async def mark_receipt(session: AsyncSession, receipt_id: str | None, status: str) -> None:
    if receipt_id is None:
        return
    receipt = await session.get(WebhookReceipt, receipt_id)
    if receipt is not None:
        receipt.status = status[:16]
        await session.flush()


# ------------------------------------------------------------------------------------------ publishing
def publisher(*, ledger: Any = None, receipts: Any = None) -> Publisher:
    return Publisher(redactor=DefaultRedactor(), ledger=ledger, receipts=receipts)


@dataclass(frozen=True)
class PublicationRequest:
    publication: IntegrationPublication
    approval: Approval
    created: bool


async def request_publication(
    session: AsyncSession,
    *,
    project_id: str,
    requested_by: str,
    target: TargetLike,
    idempotency_key: str,
    ttl_seconds: int,
    document: ReportDocument | None = None,
    proposal: PullRequestProposal | None = None,
    case_id: str | None = None,
    run_id: str | None = None,
    subject_ref: str | None = None,
) -> PublicationRequest:
    """Render + sanitize the payload and ask for the matching approval; nothing is sent here."""
    integration = await get_row(session, project_id, target.provider)
    if integration is None or not integration.enabled:
        raise NotFoundError("integration is not configured for this project", details={"provider": target.provider})
    preview = publisher().prepare(
        project_id=project_id,
        target=target,
        idempotency_key=idempotency_key,
        document=document,
        proposal=proposal,
        case_id=case_id,
        run_id=run_id,
    )
    existing = (
        await session.execute(
            select(IntegrationPublication).where(
                IntegrationPublication.project_id == project_id,
                IntegrationPublication.destination == preview.destination,
                IntegrationPublication.idempotency_key == idempotency_key,
            )
        )
    ).scalar_one_or_none()
    if existing is not None:
        if existing.spec_hash != preview.spec_hash:
            raise IdempotencyConflictError(
                "idempotency key was already used for different content", details={"publication_id": existing.id}
            )
        approval = await approvals.get(session, existing.approval_id) if existing.approval_id else None
        if approval is not None and existing.status in (QUEUED, PUBLISHED):
            return PublicationRequest(existing, approval, created=False)
        if (
            approval is not None
            and existing.status == AWAITING
            and approvals.effective_status(approval) in (ApprovalStatus.PENDING, ApprovalStatus.APPROVED)
        ):
            return PublicationRequest(existing, approval, created=False)
        # REJECTED, FAILED or an expired/superseded approval: the same content may be submitted again.
    approval = await approvals.request(
        session,
        scope=preview.approval_scope(),
        requested_by=requested_by,
        ttl_seconds=ttl_seconds,
        reason=f"{preview.action} to {preview.destination}",
    )
    if existing is not None:
        existing.approval_id = approval.id
        existing.status = AWAITING
        existing.error = None
        await session.flush()
        return PublicationRequest(existing, approval, created=False)
    publication = IntegrationPublication(
        id=new_id(),
        project_id=project_id,
        case_id=case_id,
        run_id=run_id,
        subject_ref=subject_ref,
        provider=target.provider,
        kind=target.kind,
        destination=preview.destination[:300],
        idempotency_key=idempotency_key,
        marker=preview.payload.marker,
        spec_hash=preview.spec_hash,
        approval_type=preview.approval_type,
        approval_id=approval.id,
        status=AWAITING,
        preview=preview.model_dump(mode="json"),
        attempts=0,
        created_by=requested_by,
    )
    session.add(publication)
    await session.flush()
    return PublicationRequest(publication, approval, created=True)


async def on_approval_decided(session: AsyncSession, approval: Approval) -> list[IntegrationPublication]:
    """Approval effect: APPROVED queues ``integration.publish``; REJECTED closes the publication."""
    if approval.approval_type not in PUBLISH_APPROVAL_TYPES:
        return []
    rows = (
        (
            await session.execute(
                select(IntegrationPublication).where(
                    IntegrationPublication.approval_id == approval.id, IntegrationPublication.status == AWAITING
                )
            )
        )
        .scalars()
        .all()
    )
    for row in rows:
        if approval.status == ApprovalStatus.APPROVED:
            row.status = QUEUED
            await outbox.add(
                session,
                event_type=PUBLISH_EVENT,
                aggregate_type="integration_publication",
                aggregate_id=row.id,
                dedup_key=f"{PUBLISH_EVENT}:{row.id}:{approval.id}",
                project_id=row.project_id,
                payload={"publication_id": row.id, "project_id": row.project_id, "approval_id": approval.id},
            )
        elif approval.status == ApprovalStatus.REJECTED:
            row.status = REJECTED
    await session.flush()
    return list(rows)


def receipt_of(row: IntegrationPublication) -> PublishReceipt | None:
    if row.status != PUBLISHED or not row.receipt:
        return None
    return PublishReceipt.model_validate(row.receipt)


class DbApprovalLedger:
    """``bugclone_integrations.ApprovalLedger`` over the ``approvals`` table; each call commits on its own so a
    consumption is durable before the provider is contacted (a crash can never re-use the approval)."""

    def __init__(self, database: Database) -> None:
        self._db = database

    async def consume(self, approval_id: str, scope_hash: str) -> bool:
        async with self._db.transaction() as session:
            result = await session.execute(
                update(Approval)
                .where(
                    Approval.id == approval_id,
                    Approval.status == ApprovalStatus.APPROVED,
                    Approval.scope_hash == scope_hash,
                    Approval.expires_at > utcnow(),
                )
                .values(status=ApprovalStatus.CONSUMED, consumed_at=utcnow(), version=Approval.version + 1)
                .execution_options(synchronize_session=False)
            )
            return bool(result.rowcount == 1)  # type: ignore[attr-defined]

    async def release(self, approval_id: str) -> None:
        async with self._db.transaction() as session:
            await session.execute(
                update(Approval)
                .where(Approval.id == approval_id, Approval.status == ApprovalStatus.CONSUMED)
                .values(status=ApprovalStatus.APPROVED, consumed_at=None, version=Approval.version + 1)
                .execution_options(synchronize_session=False)
            )


class DbPublishReceiptStore:
    """Project-bound ``bugclone_integrations.PublishReceiptStore`` over ``integration_publications``."""

    def __init__(self, database: Database, project_id: str) -> None:
        self._db = database
        self._project_id = project_id

    async def get(self, destination: str, idempotency_key: str) -> PublishReceipt | None:
        async with self._db.session() as session:
            row = (
                await session.execute(
                    select(IntegrationPublication).where(
                        IntegrationPublication.project_id == self._project_id,
                        IntegrationPublication.destination == destination,
                        IntegrationPublication.idempotency_key == idempotency_key,
                    )
                )
            ).scalar_one_or_none()
            return receipt_of(row) if row is not None else None

    async def find_by_marker(self, destination: str, marker: str) -> PublishReceipt | None:
        async with self._db.session() as session:
            row = (
                await session.execute(
                    select(IntegrationPublication)
                    .where(
                        IntegrationPublication.project_id == self._project_id,
                        IntegrationPublication.destination == destination,
                        IntegrationPublication.marker == marker,
                        IntegrationPublication.status == PUBLISHED,
                    )
                    .order_by(IntegrationPublication.published_at.desc())
                    .limit(1)
                )
            ).scalar_one_or_none()
            return receipt_of(row) if row is not None else None

    async def put(self, receipt: PublishReceipt) -> None:
        async with self._db.transaction() as session:
            row = (
                await session.execute(
                    select(IntegrationPublication).where(
                        IntegrationPublication.project_id == self._project_id,
                        IntegrationPublication.destination == receipt.destination,
                        IntegrationPublication.idempotency_key == receipt.idempotency_key,
                    )
                )
            ).scalar_one_or_none()
            if row is None:
                raise NotFoundError("publication not found for receipt")
            row.receipt = receipt.model_dump(mode="json")
            row.status = PUBLISHED
            row.error = None
            row.published_at = receipt.published_at
            await audit.record(
                session,
                operation="integration.publish.delivered",
                project_id=self._project_id,
                subject_ref=f"integration_publication:{row.id}",
                metadata={
                    "provider": receipt.provider,
                    "kind": receipt.kind,
                    "operation": receipt.operation,
                    "approval_id": receipt.approval_id,
                    "spec_hash": receipt.spec_hash,
                },
            )


async def perform_publication(
    database: Database,
    publication_id: str,
    *,
    transport: httpx.AsyncBaseTransport | None = None,
    secrets: SecretResolver | None = None,
    web_url: str | None = None,
) -> PublishReceipt:
    """Worker side of ``integration.publish``: validate + consume the approval, deliver, store the receipt.

    Typed provider failures mark the publication FAILED (sanitized message) and are re-raised as
    ``BugCloneError`` so the worker records a typed failure instead of retrying blindly.
    """
    async with database.session() as session:
        row = await session.get(IntegrationPublication, publication_id)
        if row is None:
            raise NotFoundError("publication not found", details={"publication_id": publication_id})
        stored = receipt_of(row)
        if stored is not None:
            return stored.model_copy(update={"replayed": True})
        integration = await get_row(session, row.project_id, row.provider)
        if integration is None:
            raise NotFoundError("integration is no longer configured", details={"provider": row.provider})
        approval = await session.get(Approval, row.approval_id) if row.approval_id else None
        approval_dto = approval_out(approval, web_url) if approval is not None else None
        preview = PublishPreview.model_validate(row.preview)
        config = to_config(integration)
        project_id = row.project_id
    try:
        client = get_integration(preview.payload.target.provider).client(
            config, project_id=project_id, secrets=secrets or secret_resolver(), transport=transport
        )
        async with client:
            receipt = await publisher(
                ledger=DbApprovalLedger(database), receipts=DbPublishReceiptStore(database, project_id)
            ).publish(preview, approval=approval_dto, client=client)
    except RateLimitedError as exc:
        # Not applied and the approval was released: let the worker retry later.
        await _mark_attempt(database, publication_id, exc.message, project_id, final=False)
        raise PublishRetryLaterError(exc.message) from None
    except IntegrationError as exc:
        await _mark_attempt(database, publication_id, exc.message, project_id, final=True)
        raise
    return receipt


class PublishRetryLaterError(RuntimeError):
    """Transient, not-applied failure (provider rate limit): deliberately *not* a ``BugCloneError`` so the
    worker retries the ``integration.publish`` event with back-off."""


async def _mark_attempt(database: Database, publication_id: str, message: str, project_id: str, *, final: bool) -> None:
    async with database.transaction() as session:
        row = await session.get(IntegrationPublication, publication_id)
        if row is None or row.status == PUBLISHED:
            return
        row.status = FAILED if final else QUEUED
        row.attempts = (row.attempts or 0) + 1
        row.error = sanitize_text(message, max_len=500)
        await audit.record(
            session,
            operation="integration.publish.failed" if final else "integration.publish.deferred",
            outcome="error",
            project_id=project_id,
            subject_ref=f"integration_publication:{row.id}",
            metadata={"provider": row.provider, "kind": row.kind, "attempts": row.attempts},
        )


def publication_summary(row: IntegrationPublication) -> dict[str, Any]:
    return {
        "id": row.id,
        "provider": row.provider,
        "kind": row.kind,
        "destination": row.destination,
        "status": row.status,
        "approval_id": row.approval_id,
        "spec_hash": row.spec_hash,
        "receipt": row.receipt,
        "error": row.error,
        "published_at": row.published_at.isoformat() if isinstance(row.published_at, datetime) else None,
    }
