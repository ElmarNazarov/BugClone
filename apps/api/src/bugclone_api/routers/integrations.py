"""Integrations (Master §12, FP-21, FP-22): per-project configuration (secret references only), connection
tests, GitHub issue import, approval-gated publishing and signed inbound webhooks."""

from __future__ import annotations

import hashlib
from datetime import datetime
from typing import Annotated, Any

from fastapi import APIRouter, Depends, Query, Request, Response
from fastapi.responses import JSONResponse
from pydantic import Field
from sqlalchemy import select

from bugclone_api.auth import Ctx, client_host, get_ctx, get_state
from bugclone_api.db.models import IntegrationPublication, ProjectIntegration, Run
from bugclone_api.errors import QuotaExceededError
from bugclone_api.pagination import paginate
from bugclone_api.routers._common import CursorQuery, LimitQuery
from bugclone_api.services import access, audit, cases, integrations, outbox, reports
from bugclone_api.state import AppState
from bugclone_api.views import approval_out, case_out
from bugclone_domain.enums import Scope
from bugclone_domain.errors import BugCloneError, ForbiddenError, NotFoundError
from bugclone_domain.models.api import (
    ApprovalOut,
    CaseOut,
    GithubIssueImport,
    GithubIssuePublish,
    IntegrationConfig,
    IntegrationOut,
    IntegrationTestOut,
    Page,
)
from bugclone_domain.models.common import LenientModel, StrictModel
from bugclone_integrations import (
    ChatMessageTarget,
    CheckRunTarget,
    IntegrationPolicyError,
    IssueCommentTarget,
    SecretResolutionError,
    WebhookDispatcher,
    WebhookVerificationError,
    get_integration,
    report_document_from_report,
)

router = APIRouter(tags=["integrations"])

PublishableTarget = Annotated[IssueCommentTarget | CheckRunTarget | ChatMessageTarget, Field(discriminator="kind")]


class IntegrationPublishRequest(StrictModel):
    """``POST /projects/{id}/integrations/{provider}/publish`` (contract gap: no shared DTO).

    Publishes the sanitized report of a terminal run as one comment / check run / chat message. Pull
    requests are only created from fix proposals (``POST /fix-proposals/{id}/pull-request``).
    """

    run_id: str
    target: PublishableTarget
    capsule_id: str | None = None
    idempotency_key: str = Field(min_length=1, max_length=200)


class PublicationOut(LenientModel):
    """An outbound publication and its state (contract gap: no shared DTO)."""

    id: str
    project_id: str
    provider: str
    kind: str
    destination: str
    status: str
    approval_id: str | None = None
    spec_hash: str
    case_id: str | None = None
    run_id: str | None = None
    subject_ref: str | None = None
    receipt: dict[str, Any] | None = None
    error: str | None = None
    created_at: datetime
    published_at: datetime | None = None


def publication_out(row: IntegrationPublication) -> PublicationOut:
    return PublicationOut(
        id=row.id,
        project_id=row.project_id,
        provider=row.provider,
        kind=row.kind,
        destination=row.destination,
        status=row.status,
        approval_id=row.approval_id,
        spec_hash=row.spec_hash,
        case_id=row.case_id,
        run_id=row.run_id,
        subject_ref=row.subject_ref,
        receipt=row.receipt,
        error=row.error,
        created_at=row.created_at,
        published_at=row.published_at,
    )


# ------------------------------------------------------------------------------------------ configuration
@router.get("/projects/{project_id}/integrations", response_model=list[IntegrationOut])
async def list_integrations(project_id: str, ctx: Ctx = Depends(get_ctx)) -> list[IntegrationOut]:
    await access.require_project(ctx.session, ctx.principal, project_id, Scope.INTEGRATION_REQUEST)
    rows = (
        await ctx.session.execute(
            select(ProjectIntegration)
            .where(ProjectIntegration.project_id == project_id)
            .order_by(ProjectIntegration.provider)
        )
    ).scalars()
    return [integrations.to_out(row) for row in rows]


@router.get("/projects/{project_id}/integrations/{provider}", response_model=IntegrationOut)
async def get_integration_config(project_id: str, provider: str, ctx: Ctx = Depends(get_ctx)) -> IntegrationOut:
    await access.require_project(ctx.session, ctx.principal, project_id, Scope.INTEGRATION_REQUEST)
    row = await integrations.require_row(ctx.session, project_id, integrations.canonical_provider(provider))
    return integrations.to_out(row)


@router.put("/projects/{project_id}/integrations/{provider}", response_model=IntegrationOut)
async def configure_integration(
    project_id: str, provider: str, body: IntegrationConfig, ctx: Ctx = Depends(get_ctx)
) -> JSONResponse:
    """Owner only. Settings are validated per provider; credentials only as ``env:``/``file:``/``keyring:`` refs."""
    await access.require_project(ctx.session, ctx.principal, project_id, Scope.PROJECT_ADMIN, for_write=True)
    row, created = await integrations.upsert(ctx.session, project_id=project_id, provider=provider, config=body)
    await ctx.audit(
        "integration.configure",
        project_id=project_id,
        subject_ref=f"integration:{row.provider}",
        metadata={
            "provider": row.provider,
            "enabled": row.enabled,
            "has_secret": row.secret_ref is not None,
            "webhooks": row.webhook_secret_ref is not None,
            "created": created,
        },
    )
    await ctx.commit()
    return JSONResponse(status_code=201 if created else 200, content=integrations.to_out(row).model_dump(mode="json"))


@router.delete("/projects/{project_id}/integrations/{provider}", status_code=204)
async def delete_integration(project_id: str, provider: str, ctx: Ctx = Depends(get_ctx)) -> Response:
    await access.require_project(ctx.session, ctx.principal, project_id, Scope.PROJECT_ADMIN, for_write=True)
    row = await integrations.require_row(ctx.session, project_id, integrations.canonical_provider(provider))
    await ctx.session.delete(row)
    await ctx.audit("integration.delete", project_id=project_id, subject_ref=f"integration:{row.provider}")
    await ctx.commit()
    return Response(status_code=204)


@router.post("/projects/{project_id}/integrations/{provider}/test", response_model=IntegrationTestOut)
async def test_integration(project_id: str, provider: str, ctx: Ctx = Depends(get_ctx)) -> IntegrationTestOut:
    """Read-only connection check against the provider (never writes); records ``last_test_ok``."""
    await access.require_project(ctx.session, ctx.principal, project_id, Scope.PROJECT_ADMIN)
    row = await integrations.require_row(ctx.session, project_id, integrations.canonical_provider(provider))
    result = await integrations.test_connection(row, transport=ctx.state.integration_transport)
    integrations.record_test(row, result)
    await ctx.audit(
        "integration.test",
        project_id=project_id,
        subject_ref=f"integration:{row.provider}",
        metadata={"ok": result.ok},
    )
    await ctx.commit()
    return result


# ------------------------------------------------------------------------------------------ import
@router.post("/integrations/github/issues/import", response_model=CaseOut, status_code=201)
async def import_github_issue(body: GithubIssueImport, ctx: Ctx = Depends(get_ctx)) -> JSONResponse:
    """Fetch one issue (sanitized, untrusted text) and create a case draft from it. Nothing is executed."""
    project_access = await access.require_project(
        ctx.session, ctx.principal, body.project_id, Scope.CASE_WRITE, for_write=True
    )
    if not project_access.has(Scope.INTEGRATION_REQUEST):
        raise access.forbidden(Scope.INTEGRATION_REQUEST, audit_project_id=body.project_id)
    row = await integrations.require_row(ctx.session, body.project_id, "github")
    client = get_integration("github").client(
        integrations.to_config(row),
        project_id=body.project_id,
        secrets=integrations.secret_resolver(),
        transport=ctx.state.integration_transport,
    )
    async with client:
        draft = await client.import_case(body)
    case, created = await cases.create(
        ctx.session,
        project=project_access.project,
        created_by=ctx.principal.id,
        request=draft.case,
        redactor=ctx.state.ports.redact_text,
    )
    if created:
        await ctx.audit(
            "case.import",
            project_id=body.project_id,
            subject_ref=f"case:{case.id}",
            metadata={
                "provider": "github",
                "external_key": draft.provenance.key,
                "content_hash": draft.provenance.content_hash,
                "evidence_links": len(draft.evidence),
                "redactions": len(draft.redactions),
            },
        )
        await ctx.commit()
    count = await cases.artifact_count(ctx.session, case.id)
    return JSONResponse(
        status_code=201 if created else 200,
        content=case_out(case, count).model_dump(mode="json"),
        headers={"Location": f"/api/v1/cases/{case.id}"},
    )


# ------------------------------------------------------------------------------------------ publishing
async def _request_report_publication(
    ctx: Ctx, *, run_id: str, target: Any, capsule_id: str | None, idempotency_key: str
) -> integrations.PublicationRequest:
    run, _ = await access.require_run(ctx.session, ctx.principal, run_id, Scope.INTEGRATION_REQUEST, for_write=True)
    report = await reports.build_report(ctx.session, run)
    document = report_document_from_report(report, capsule_id=capsule_id)
    result = await integrations.request_publication(
        ctx.session,
        project_id=run.project_id,
        requested_by=ctx.principal.id,
        target=target,
        idempotency_key=idempotency_key,
        ttl_seconds=ctx.settings.approval_ttl_seconds,
        document=document,
        case_id=run.case_id,
        run_id=run.id,
        subject_ref=f"run:{run.id}",
    )
    await ctx.audit(
        "integration.publish.requested",
        project_id=run.project_id,
        subject_ref=f"integration_publication:{result.publication.id}",
        metadata={
            "provider": result.publication.provider,
            "kind": result.publication.kind,
            "approval_id": result.approval.id,
            "spec_hash": result.publication.spec_hash,
            "created": result.created,
        },
    )
    await ctx.commit()
    return result


@router.post("/integrations/github/issues/publish", response_model=ApprovalOut, status_code=202)
async def publish_github_issue(body: GithubIssuePublish, ctx: Ctx = Depends(get_ctx)) -> ApprovalOut:
    """Ask for a PUBLISH_ISSUE approval to post the sanitized run report as one GitHub comment."""
    target = IssueCommentTarget(provider="github", container=body.repo, item=str(body.issue_number))
    result = await _request_report_publication(
        ctx, run_id=body.run_id, target=target, capsule_id=body.capsule_id, idempotency_key=body.idempotency_key
    )
    return approval_out(result.approval, ctx.settings.web_url)


@router.post("/projects/{project_id}/integrations/{provider}/publish", response_model=ApprovalOut, status_code=202)
async def publish_report(
    project_id: str, provider: str, body: IntegrationPublishRequest, ctx: Ctx = Depends(get_ctx)
) -> ApprovalOut:
    """Generic report publishing (GitHub/GitLab/Jira/Linear comments, GitHub check runs, Slack messages)."""
    await access.require_project(ctx.session, ctx.principal, project_id, Scope.INTEGRATION_REQUEST)
    if body.target.provider != integrations.canonical_provider(provider):
        raise ForbiddenError("target provider does not match the integration in the path")
    run = await ctx.session.get(Run, body.run_id)
    if run is None or run.project_id != project_id:
        raise NotFoundError("run not found")
    result = await _request_report_publication(
        ctx, run_id=body.run_id, target=body.target, capsule_id=body.capsule_id, idempotency_key=body.idempotency_key
    )
    return approval_out(result.approval, ctx.settings.web_url)


@router.get("/projects/{project_id}/publications", response_model=Page[PublicationOut])
async def list_publications(
    project_id: str,
    status: str | None = Query(None, max_length=24),
    limit: int = LimitQuery,
    cursor: str | None = CursorQuery,
    ctx: Ctx = Depends(get_ctx),
) -> Page[PublicationOut]:
    await access.require_project(ctx.session, ctx.principal, project_id, Scope.INTEGRATION_REQUEST)
    stmt = select(IntegrationPublication).where(IntegrationPublication.project_id == project_id)
    if status is not None:
        stmt = stmt.where(IntegrationPublication.status == status.upper())
    rows, next_cursor = await paginate(ctx.session, stmt, IntegrationPublication.id, limit=limit, cursor=cursor)
    return Page[PublicationOut](items=[publication_out(r) for r in rows], next_cursor=next_cursor)


@router.get("/publications/{publication_id}", response_model=PublicationOut)
async def get_publication(publication_id: str, ctx: Ctx = Depends(get_ctx)) -> PublicationOut:
    row = await ctx.session.get(IntegrationPublication, publication_id)
    if row is None:
        raise NotFoundError("publication not found")
    await access.require_project(
        ctx.session, ctx.principal, row.project_id, Scope.INTEGRATION_REQUEST, what="publication"
    )
    return publication_out(row)


# ------------------------------------------------------------------------------------------ webhooks
class WebhookAckOut(LenientModel):
    accepted: bool
    status: str
    receipt_id: str | None = None
    delivery_id: str | None = None


@router.post(
    "/integrations/{provider}/webhooks",
    response_model=WebhookAckOut,
    responses={202: {"model": WebhookAckOut}},
)
async def receive_webhook(
    provider: str,
    request: Request,
    project_id: str | None = Query(None, max_length=64, description="Owning project (recommended)"),
    state: AppState = Depends(get_state),
) -> JSONResponse:
    """Authenticated by the provider signature only (no bearer token). Only projects that opted in with a
    ``webhook_secret_ref`` accept deliveries; an unknown project and a project without opt-in answer the
    same 403. Duplicates answer 200 without a second side effect. A webhook never starts a run."""
    host = client_host(request)
    assert state.auth_failures is not None
    wait = state.auth_failures.blocked_for(host)
    if wait > 0:
        raise QuotaExceededError("too many failed webhook deliveries", retry_after_seconds=wait)
    provider = integrations.canonical_provider(provider)
    body = await request.body()
    payload_sha = hashlib.sha256(body).hexdigest()
    headers = list(request.headers.items())
    async with state.db.transaction() as session:
        candidates = await integrations.webhook_candidates(session, provider, project_id)
        if not candidates:
            state.auth_failures.consume(host)
            raise IntegrationPolicyError(
                "webhooks are not enabled for this provider (explicit project opt-in with a webhook secret required)",
                provider=provider,
                operation="dispatch_webhook",
            )
        last_error: BugCloneError | None = None
        for row in candidates:
            store = integrations.DbDeliveryStore(session, project_id=row.project_id, payload_sha256=payload_sha)
            dispatcher = WebhookDispatcher(
                delivery_store=store,
                secrets=integrations.secret_resolver(),
                max_body_bytes=state.settings.max_json_body_bytes,
            )
            try:
                outcome = await dispatcher.dispatch(
                    provider,
                    headers=headers,
                    body=body,
                    config=integrations.to_config(row),
                    project_id=row.project_id,
                )
            except (WebhookVerificationError, SecretResolutionError) as exc:
                last_error = exc
                continue
            await _record_webhook(session, row.project_id, provider, outcome, store.receipt_id)
            ack = WebhookAckOut(
                accepted=outcome.status == "accepted",
                status=outcome.status,
                receipt_id=store.receipt_id,
                delivery_id=outcome.delivery_id,
            )
            # Provider handshakes (Slack ``challenge``, GitHub ping) need their keys; the ack fields ride along.
            content = {**ack.model_dump(mode="json"), **(outcome.response_body or {})}
            return JSONResponse(status_code=outcome.http_status, content=content)
        state.auth_failures.consume(host)
        assert last_error is not None
        raise last_error


async def _record_webhook(session: Any, project_id: str, provider: str, outcome: Any, receipt_id: str | None) -> None:
    if outcome.status == "duplicate":
        return
    await integrations.mark_receipt(session, receipt_id, outcome.status)
    event = outcome.event
    await audit.record(
        session,
        operation="integration.webhook",
        project_id=project_id,
        subject_ref=f"webhook_receipt:{receipt_id}" if receipt_id else None,
        metadata={
            "provider": provider,
            "status": outcome.status,
            "event": event.event if event is not None else None,
            "kind": event.kind if event is not None else None,
            "suggested_action": event.suggested_action if event is not None else None,
        },
    )
    if outcome.status == "accepted" and event is not None:
        await outbox.add(
            session,
            event_type=integrations.WEBHOOK_EVENT,
            aggregate_type="webhook_receipt",
            aggregate_id=receipt_id or event.delivery_id,
            dedup_key=f"{integrations.WEBHOOK_EVENT}:{provider}:{receipt_id or event.delivery_id}",
            project_id=project_id,
            payload={
                "project_id": project_id,
                "provider": provider,
                "receipt_id": receipt_id,
                "event": event.model_dump(mode="json"),
            },
        )
