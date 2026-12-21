# SPDX-License-Identifier: Apache-2.0
"""Framework-agnostic webhook request/outcome models."""

from __future__ import annotations

from collections.abc import Iterable, Mapping
from dataclasses import dataclass, field
from datetime import datetime
from typing import Any, Literal

from pydantic import Field

from bugclone_domain.models.common import StrictModel

WebhookKind = Literal[
    "ping",
    "url_verification",
    "issue_opened",
    "issue_updated",
    "issue_labeled",
    "issue_closed",
    "comment_created",
    "pull_request",
    "chat_event",
    "slash_command",
    "interaction",
    "alert",
    "error_event",
    "other",
]


@dataclass(frozen=True)
class WebhookRequest:
    """Raw inbound request: lower-cased headers and the exact body bytes (needed for HMAC)."""

    headers: Mapping[str, str]
    body: bytes
    received_at: datetime

    @classmethod
    def from_raw(
        cls,
        headers: Mapping[str, str] | Iterable[tuple[str, str]],
        body: bytes,
        received_at: datetime,
    ) -> WebhookRequest:
        items = headers.items() if isinstance(headers, Mapping) else headers
        normalized: dict[str, str] = {}
        for key, value in items:
            normalized[str(key).lower()] = str(value)
        return cls(headers=normalized, body=body, received_at=received_at)

    def header(self, name: str) -> str | None:
        value = self.headers.get(name.lower())
        return value.strip() if isinstance(value, str) else None


@dataclass(frozen=True)
class VerifiedDelivery:
    """Produced only after the signature/token check succeeded."""

    provider: str
    delivery_id: str | None
    event: str | None
    timestamp: datetime | None = None
    extra: Mapping[str, Any] = field(default_factory=dict)


class ExternalResourceRef(StrictModel):
    provider: str
    container: str | None = Field(default=None, description="Repository / project / team / organization")
    key: str | None = Field(default=None, description="Issue number, key or identifier")
    external_id: str | None = None
    url: str | None = None


class NormalizedWebhookEvent(StrictModel):
    """Provider-neutral, sanitized view of a verified webhook delivery.

    ``suggested_action`` is advisory only: a webhook never starts a sandbox or run by itself
    (spec §12.1). ``requires_approval_to_run`` is always true.
    """

    provider: str
    delivery_id: str
    event: str
    action: str | None = None
    kind: WebhookKind
    resource: ExternalResourceRef | None = None
    labels: list[str] = Field(default_factory=list)
    title_sanitized: str | None = Field(default=None, max_length=1000)
    suggested_action: Literal["import_issue", "refresh_status", "none"] = "none"
    requires_approval_to_run: Literal[True] = True
    received_at: datetime
    payload_sha256: str


@dataclass(frozen=True)
class ParsedWebhook:
    delivery_id: str | None
    event: NormalizedWebhookEvent | None = None
    response_body: dict[str, Any] | None = None
    ignored_reason: str | None = None


class WebhookOutcome(StrictModel):
    status: Literal["accepted", "duplicate", "ignored"]
    http_status: int
    provider: str
    delivery_id: str | None = None
    event: NormalizedWebhookEvent | None = None
    response_body: dict[str, Any] | None = None
    reason: str | None = None


__all__ = [
    "ExternalResourceRef",
    "NormalizedWebhookEvent",
    "ParsedWebhook",
    "VerifiedDelivery",
    "WebhookKind",
    "WebhookOutcome",
    "WebhookRequest",
]
