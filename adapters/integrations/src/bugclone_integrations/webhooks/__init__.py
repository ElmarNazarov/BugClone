# SPDX-License-Identifier: Apache-2.0
"""Signed inbound webhooks: verification, replay protection and normalized events."""

from bugclone_integrations.webhooks.dispatcher import WebhookDispatcher, get_webhook_handler, webhook_providers
from bugclone_integrations.webhooks.handlers import (
    constant_time_equals,
    sign_github,
    sign_jira,
    sign_linear,
    sign_sentry,
    sign_slack,
)
from bugclone_integrations.webhooks.models import (
    ExternalResourceRef,
    NormalizedWebhookEvent,
    WebhookOutcome,
    WebhookRequest,
)
from bugclone_integrations.webhooks.store import DeliveryStore, InMemoryDeliveryStore

__all__ = [
    "DeliveryStore",
    "ExternalResourceRef",
    "InMemoryDeliveryStore",
    "NormalizedWebhookEvent",
    "WebhookDispatcher",
    "WebhookOutcome",
    "WebhookRequest",
    "constant_time_equals",
    "get_webhook_handler",
    "sign_github",
    "sign_jira",
    "sign_linear",
    "sign_sentry",
    "sign_slack",
    "webhook_providers",
]
