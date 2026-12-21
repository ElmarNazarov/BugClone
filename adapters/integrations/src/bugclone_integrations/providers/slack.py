# SPDX-License-Identifier: Apache-2.0
"""Slack client: sanitized, approval-gated status notifications (FP-22).

Modes:

* ``incoming_webhook`` - ``secret_ref`` resolves to the incoming-webhook URL (the URL *is* the
  secret). Only ``https://hooks.slack.com/...`` (or configured ``webhook_hosts``) is accepted.
* ``bot`` - ``secret_ref`` resolves to a bot token (``chat:write``); messages go to allowlisted
  channel ids via ``chat.postMessage`` and are updated in place via ``chat.update``.

Text is escaped for mrkdwn so ``<!channel>``-style broadcasts or links cannot be injected.
"""

from __future__ import annotations

from typing import Any, ClassVar
from urllib.parse import urlsplit

from bugclone_domain.models.api import IntegrationTestOut
from bugclone_integrations.errors import (
    IntegrationAuthError,
    IntegrationError,
    IntegrationNotFoundError,
    IntegrationPolicyError,
    IntegrationResponseError,
    IntegrationScopeError,
    IntegrationValidationError,
)
from bugclone_integrations.models import DeliveryResult
from bugclone_integrations.providers._util import as_mapping, get_str
from bugclone_integrations.providers.base import ProviderClient
from bugclone_integrations.publisher import (
    ChatMessageTarget,
    PublishAuthorization,
    PublishPayload,
    require_authorization,
)
from bugclone_integrations.secrets import Secret
from bugclone_integrations.settings import SlackSettings

_AUTH_ERRORS = frozenset({"not_authed", "invalid_auth", "account_inactive", "token_revoked", "token_expired"})
_SCOPE_ERRORS = frozenset(
    {"missing_scope", "not_in_channel", "restricted_action", "no_permission", "access_denied", "ekm_access_denied"}
)
_NOT_FOUND_ERRORS = frozenset({"channel_not_found", "message_not_found", "is_archived", "no_service"})
_VALIDATION_ERRORS = frozenset(
    {"invalid_blocks", "invalid_blocks_format", "msg_too_long", "no_text", "invalid_arguments", "invalid_payload"}
)
_WEBHOOK_PATH_PREFIXES = ("/services/", "/workflows/", "/triggers/")


class SlackClient(ProviderClient):
    provider: ClassVar[str] = "slack"
    settings_model = SlackSettings
    settings: SlackSettings

    _webhook_url: Secret | None

    @classmethod
    def _connection(cls, settings: Any, secret: Secret | None) -> tuple[str, dict[str, str]]:
        if settings.mode == "bot":
            headers = {"Content-Type": "application/json; charset=utf-8"}
            if secret is not None:
                headers["Authorization"] = f"Bearer {secret.reveal()}"
            return settings.api_url, headers
        return "", {"Content-Type": "application/json"}

    def _post_init(self, secret: Secret | None) -> None:
        self._webhook_url = None
        if self.settings.mode != "incoming_webhook" or secret is None:
            return
        parts = urlsplit(secret.reveal())
        if (
            parts.scheme != "https"
            or (parts.hostname or "").lower() not in set(self.settings.webhook_hosts)
            or not parts.path.startswith(_WEBHOOK_PATH_PREFIXES)
            or parts.username
            or parts.password
        ):
            raise IntegrationValidationError(
                "the Slack incoming-webhook secret is not an https://hooks.slack.com/... URL",
                provider=self.provider,
                operation="configure",
                remediation="store the incoming-webhook URL in the referenced secret",
            )
        self._webhook_url = secret

    # ------------------------------------------------------------------ Web API
    async def api(self, method: str, body: dict[str, Any], *, operation: str, mutation: bool = True) -> dict[str, Any]:
        data = as_mapping(
            await self.http.json("POST", f"/{method}", operation=operation, json=body, idempotent=not mutation),
            provider=self.provider,
            operation=operation,
        )
        if data.get("ok") is True:
            return dict(data)
        raise self._api_error(str(data.get("error") or "unknown_error"), operation)

    def _api_error(self, error: str, operation: str) -> IntegrationError:
        common: dict[str, Any] = {"provider": self.provider, "operation": operation, "details": {"slack_error": error}}
        if error in _AUTH_ERRORS:
            return IntegrationAuthError(
                f"Slack rejected the token ({error})",
                remediation="rotate the bot token referenced by secret_ref",
                **common,
            )
        if error in _SCOPE_ERRORS:
            return IntegrationScopeError(f"Slack denied the operation ({error})", **common)
        if error in _NOT_FOUND_ERRORS:
            return IntegrationNotFoundError(f"Slack target not found ({error})", **common)
        if error in _VALIDATION_ERRORS:
            return IntegrationValidationError(f"Slack rejected the message ({error})", **common)
        return IntegrationResponseError(f"Slack API error ({error})", **common)

    # ------------------------------------------------------------------ connection test
    async def test_connection(self) -> IntegrationTestOut:
        if self.settings.mode == "incoming_webhook":
            return IntegrationTestOut(
                provider=self.provider,
                ok=self._webhook_url is not None,
                detail=(
                    "incoming-webhook URL configured and format-checked; not exercised to avoid posting a message"
                    if self._webhook_url is not None
                    else "incoming-webhook URL missing"
                ),
            )
        try:
            response = await self.http.request("POST", "/auth.test", operation="auth_test", json={}, idempotent=True)
            data = response.json()
        except IntegrationError as exc:
            return IntegrationTestOut(provider=self.provider, ok=False, detail=exc.message)
        except ValueError:
            return IntegrationTestOut(provider=self.provider, ok=False, detail="Slack returned a non-JSON response")
        if not isinstance(data, dict) or data.get("ok") is not True:
            error = data.get("error") if isinstance(data, dict) else None
            return IntegrationTestOut(provider=self.provider, ok=False, detail=f"Slack auth.test failed ({error})")
        header = response.headers.get("x-oauth-scopes")
        scopes = [s.strip() for s in header.split(",") if s.strip()] if header else []
        detail = f"bot token accepted for team {get_str(data, 'team') or 'unknown'}"
        if not self.settings.channels:
            detail += "; no channel allowlist configured: posting is disabled"
        return IntegrationTestOut(provider=self.provider, ok=True, detail=detail, scopes=scopes)

    # ------------------------------------------------------------------ outbound (Publisher only)
    async def deliver(
        self,
        payload: PublishPayload,
        authorization: PublishAuthorization,
        *,
        previous_external_id: str | None = None,
    ) -> DeliveryResult:
        require_authorization(self.provider, payload, authorization)
        self._check_target_provider(payload)
        target = payload.target
        if not isinstance(target, ChatMessageTarget):
            return await super().deliver(payload, authorization, previous_external_id=previous_external_id)
        message = {
            "text": payload.body["text"],
            "blocks": payload.body["blocks"],
            "unfurl_links": False,
            "unfurl_media": False,
        }
        if self.settings.mode == "incoming_webhook":
            return await self._post_webhook(target, message, payload.marker)
        return await self._post_bot(target, message, previous_external_id)

    async def _post_webhook(self, target: ChatMessageTarget, message: dict[str, Any], marker: str) -> DeliveryResult:
        if target.channel is not None:
            raise IntegrationPolicyError(
                "incoming webhooks post to their fixed channel; omit the channel",
                provider=self.provider,
                operation="publish_chat_message",
            )
        if self._webhook_url is None:
            raise IntegrationValidationError(
                "incoming-webhook URL is not configured", provider=self.provider, operation="publish_chat_message"
            )
        response = await self.http.request(
            "POST",
            self._webhook_url.reveal(),
            operation="post_incoming_webhook",
            json=message,
            expected=(200,),
            idempotent=False,
        )
        if response.text.strip() not in ("ok", ""):
            raise IntegrationResponseError(
                "Slack incoming webhook did not acknowledge the message",
                provider=self.provider,
                operation="post_incoming_webhook",
            )
        return DeliveryResult(external_id=f"webhook:{marker}", url=None, operation="created")

    async def _post_bot(
        self, target: ChatMessageTarget, message: dict[str, Any], previous_ts: str | None
    ) -> DeliveryResult:
        channel = target.channel
        if channel is None or channel not in set(self.settings.channels):
            raise IntegrationPolicyError(
                "Slack channel is not in the integration allowlist",
                provider=self.provider,
                operation="publish_chat_message",
                remediation="add the channel id to the integration 'channels' setting",
            )
        if previous_ts:
            try:
                data = await self.api(
                    "chat.update", {"channel": channel, "ts": previous_ts, **message}, operation="update_message"
                )
                return DeliveryResult(
                    external_id=str(data.get("ts") or previous_ts),
                    url=await self._permalink(channel, str(data.get("ts") or previous_ts)),
                    operation="updated",
                )
            except IntegrationNotFoundError:
                pass
            except IntegrationResponseError as exc:
                if exc.details.get("slack_error") not in ("cant_update_message", "edit_window_closed"):
                    raise
        data = await self.api("chat.postMessage", {"channel": channel, **message}, operation="post_message")
        ts = str(data.get("ts") or "")
        if not ts:
            raise IntegrationResponseError(
                "Slack did not return a message timestamp", provider=self.provider, operation="post_message"
            )
        return DeliveryResult(external_id=ts, url=await self._permalink(channel, ts), operation="created")

    async def _permalink(self, channel: str, ts: str) -> str | None:
        try:
            data = as_mapping(
                await self.http.json(
                    "GET",
                    "/chat.getPermalink",
                    operation="get_permalink",
                    params={"channel": channel, "message_ts": ts},
                ),
                provider=self.provider,
                operation="get_permalink",
            )
        except IntegrationError:
            return None
        return get_str(data, "permalink") if data.get("ok") is True else None


__all__ = ["SlackClient"]
