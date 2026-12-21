# SPDX-License-Identifier: Apache-2.0
"""Framework-agnostic webhook dispatcher: opt-in check -> size limit -> verify -> parse -> dedupe.

Usage from any web framework::

    outcome = await dispatcher.dispatch("github", headers=request.headers, body=await request.body(),
                                        config=project_integration_config, project_id=project.id)
    return JSONResponse(outcome.response_body or {"status": outcome.status}, status_code=outcome.http_status)

Errors are typed (401 verification failure, 403 not opted in, 404 unknown provider, 413 too large,
400 malformed). A duplicate delivery returns ``status="duplicate"`` with HTTP 200 and no event, so
retries never produce a second side effect (FT-17).
"""

from __future__ import annotations

from collections.abc import Callable, Iterable, Mapping
from datetime import UTC, datetime

from bugclone_domain.models.api import IntegrationConfig
from bugclone_integrations.errors import (
    IntegrationNotFoundError,
    IntegrationPolicyError,
    PayloadTooLargeError,
    WebhookPayloadError,
)
from bugclone_integrations.providers.base import parse_settings
from bugclone_integrations.redaction import DefaultRedactor, Redactor
from bugclone_integrations.secrets import DefaultSecretResolver, SecretResolver
from bugclone_integrations.settings import (
    GitHubSettings,
    GitLabSettings,
    JiraSettings,
    LinearSettings,
    SentrySettings,
    SlackSettings,
)
from bugclone_integrations.webhooks.handlers import HANDLERS, WebhookHandler
from bugclone_integrations.webhooks.models import WebhookOutcome, WebhookRequest
from bugclone_integrations.webhooks.store import DeliveryStore, InMemoryDeliveryStore

DEFAULT_MAX_BODY_BYTES = 5 * 1024 * 1024
DEFAULT_REPLAY_TTL_S = 7 * 86_400

_SETTINGS = {
    "github": GitHubSettings,
    "gitlab": GitLabSettings,
    "jira": JiraSettings,
    "linear": LinearSettings,
    "slack": SlackSettings,
    "sentry": SentrySettings,
}


def webhook_providers() -> list[str]:
    return sorted(HANDLERS)


def get_webhook_handler(provider: str) -> WebhookHandler:
    handler = HANDLERS.get(provider)
    if handler is None:
        raise IntegrationNotFoundError(
            "no webhook support for this provider", provider=provider, operation="dispatch_webhook"
        )
    return handler


class WebhookDispatcher:
    def __init__(
        self,
        *,
        delivery_store: DeliveryStore | None = None,
        secrets: SecretResolver | None = None,
        redactor: Redactor | None = None,
        clock: Callable[[], datetime] | None = None,
        max_body_bytes: int = DEFAULT_MAX_BODY_BYTES,
        replay_ttl_s: int = DEFAULT_REPLAY_TTL_S,
    ) -> None:
        self._store = delivery_store or InMemoryDeliveryStore()
        self._secrets = secrets or DefaultSecretResolver()
        self._redactor = redactor or DefaultRedactor()
        self._clock = clock or (lambda: datetime.now(UTC))
        self._max_body_bytes = max_body_bytes
        self._replay_ttl_s = replay_ttl_s

    async def dispatch(
        self,
        provider: str,
        *,
        headers: Mapping[str, str] | Iterable[tuple[str, str]],
        body: bytes,
        config: IntegrationConfig | None,
        project_id: str | None = None,
    ) -> WebhookOutcome:
        handler = get_webhook_handler(provider)
        if config is None or not config.enabled or not config.webhook_secret_ref:
            raise IntegrationPolicyError(
                "webhooks are not enabled for this provider (explicit project opt-in with a webhook secret required)",
                provider=provider,
                operation="dispatch_webhook",
                remediation="configure webhook_secret_ref on the project integration",
            )
        if len(body) > self._max_body_bytes:
            raise PayloadTooLargeError(
                f"webhook body exceeds {self._max_body_bytes} bytes", provider=provider, operation="dispatch_webhook"
            )
        now = self._clock()
        request = WebhookRequest.from_raw(headers, body, now)
        settings = parse_settings(_SETTINGS[provider], config.settings, provider=provider)
        secret = self._secrets.resolve(config.webhook_secret_ref, provider=provider)
        delivery = handler.verify(request, secret, settings=settings, now=now)
        parsed = handler.parse(request, delivery, settings=settings, redactor=self._redactor)
        if not parsed.delivery_id:
            raise WebhookPayloadError(
                "webhook delivery has no delivery id; it cannot be deduplicated and was rejected",
                provider=provider,
                operation="dispatch_webhook",
            )
        key = f"{project_id}:{parsed.delivery_id}" if project_id else parsed.delivery_id
        first = await self._store.claim(provider, key, ttl_s=self._replay_ttl_s)
        if not first:
            return WebhookOutcome(
                status="duplicate",
                http_status=200,
                provider=provider,
                delivery_id=parsed.delivery_id,
                response_body=parsed.response_body,
                reason="delivery already processed",
            )
        if parsed.ignored_reason is not None or parsed.event is None:
            return WebhookOutcome(
                status="ignored",
                http_status=202,
                provider=provider,
                delivery_id=parsed.delivery_id,
                response_body=parsed.response_body,
                reason=parsed.ignored_reason or "no event",
            )
        return WebhookOutcome(
            status="accepted",
            http_status=200 if parsed.response_body is not None else 202,
            provider=provider,
            delivery_id=parsed.delivery_id,
            event=parsed.event,
            response_body=parsed.response_body,
        )


__all__ = ["DEFAULT_MAX_BODY_BYTES", "WebhookDispatcher", "get_webhook_handler", "webhook_providers"]
