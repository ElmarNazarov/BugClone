# SPDX-License-Identifier: Apache-2.0
"""Sentry REST client: issue + latest event import as sanitized evidence (FP-22).

Token: a Sentry auth token / internal integration token with ``event:read`` and ``org:read``.
Sentry is import-only (no outbound publishing). Offline imports use
:func:`bugclone_integrations.sentry_events.import_sentry_event` and need no account.
"""

from __future__ import annotations

import re
from typing import Any, ClassVar
from urllib.parse import quote

from pydantic import Field

from bugclone_domain.models.api import IntegrationTestOut
from bugclone_domain.models.common import StrictModel
from bugclone_domain.models.evidence import Observation
from bugclone_integrations.errors import (
    IntegrationError,
    IntegrationPolicyError,
    IntegrationValidationError,
)
from bugclone_integrations.importing import issue_to_case_draft, sanitize_text
from bugclone_integrations.models import CaseDraft, EvidenceLink, ExternalIssue
from bugclone_integrations.providers._util import as_mapping, get_str, parse_dt
from bugclone_integrations.providers.base import ProviderClient
from bugclone_integrations.redaction import merge_findings, sanitize_url
from bugclone_integrations.secrets import Secret
from bugclone_integrations.sentry_events import sanitize_sentry_event, sentry_observations
from bugclone_integrations.settings import SentrySettings

_ISSUE_ID_RE = re.compile(r"^\d{1,20}$")


class SentryImport(StrictModel):
    """A Sentry issue plus the sanitized latest-event document (store it as a sentry_event artifact)."""

    issue: ExternalIssue
    event: dict[str, Any] | None = None
    notes: list[str] = Field(default_factory=list)

    def observations(self, *, case_id: str, artifact_id: str | None = None) -> list[Observation]:
        if self.event is None:
            return []
        return sentry_observations(self.event, case_id=case_id, artifact_id=artifact_id)


class SentryClient(ProviderClient):
    provider: ClassVar[str] = "sentry"
    settings_model = SentrySettings
    settings: SentrySettings

    @classmethod
    def _connection(cls, settings: Any, secret: Secret | None) -> tuple[str, dict[str, str]]:
        headers = {"Authorization": f"Bearer {secret.reveal()}"} if secret is not None else {}
        return settings.api_url, headers

    def _org(self) -> str:
        return f"/organizations/{quote(self.settings.organization, safe='')}"

    async def import_issue(self, issue_id: str, *, with_latest_event: bool = True) -> SentryImport:
        if not _ISSUE_ID_RE.match(issue_id):
            raise IntegrationValidationError(
                "Sentry issue id must be numeric", provider=self.provider, operation="import_issue"
            )
        data = as_mapping(
            await self.http.json("GET", f"{self._org()}/issues/{issue_id}/", operation="get_issue"),
            provider=self.provider,
            operation="get_issue",
        )
        project = get_str(data, "project", "slug")
        if self.settings.projects and project not in set(self.settings.projects):
            raise IntegrationPolicyError(
                "Sentry project is not in the integration allowlist",
                provider=self.provider,
                operation="import_issue",
                remediation="add the project slug to the integration 'projects' setting",
            )
        event_doc: dict[str, Any] | None = None
        notes: list[str] = []
        event_findings: list[Any] = []
        if with_latest_event:
            event = await self.http.json(
                "GET", f"{self._org()}/issues/{issue_id}/events/latest/", operation="get_latest_event"
            )
            if isinstance(event, dict):
                event_doc, event_findings = sanitize_sentry_event(
                    event,
                    redactor=self.redactor,
                    issue_id=issue_id,
                    max_breadcrumbs=self.settings.max_breadcrumbs,
                )
            else:
                notes.append("latest event unavailable")
        title, title_findings = sanitize_text(get_str(data, "title") or "", self.redactor)
        culprit, culprit_findings = sanitize_text(get_str(data, "culprit") or "", self.redactor)
        body_lines = []
        if culprit:
            body_lines.append(f"Culprit: {culprit}")
        for label, key in (("Level", "level"), ("Status", "status"), ("Events", "count"), ("Users", "userCount")):
            value = get_str(data, key)
            if value:
                body_lines.append(f"{label}: {value}")
        if event_doc and event_doc.get("message"):
            body_lines.append(f"Message: {event_doc['message']}")
        permalink = get_str(data, "permalink")
        url = sanitize_url(permalink, drop_query=True) if permalink else None
        evidence: list[EvidenceLink] = []
        if event_doc and event_doc.get("event_id"):
            evidence.append(
                EvidenceLink(
                    kind="sentry_event",
                    label="latest Sentry event (sanitized)",
                    url=url,
                    ref=str(event_doc["event_id"]),
                    download_requires_approval=False,
                )
            )
        trace_id = ((event_doc or {}).get("contexts") or {}).get("trace", {}).get("trace_id")
        if trace_id:
            evidence.append(EvidenceLink(kind="trace", label=f"trace {trace_id}", ref=str(trace_id)[:255]))
        short_id = get_str(data, "shortId") or issue_id
        level = get_str(data, "level")
        issue = ExternalIssue(
            provider=self.provider,
            external_id=issue_id,
            key=short_id,
            url=url,
            title_sanitized=title[:1000] or f"Sentry issue {short_id}",
            body_sanitized="\n".join(body_lines)[:200_000],
            state=get_str(data, "status"),
            labels=[level] if level else [],
            created_at=parse_dt(data.get("firstSeen")),
            updated_at=parse_dt(data.get("lastSeen")),
            evidence=evidence,
            redactions=merge_findings(title_findings, culprit_findings, event_findings),
            repository=project,
        )
        return SentryImport(issue=issue, event=event_doc, notes=notes)

    async def import_case(self, issue_id: str, *, idempotency_key: str | None = None) -> tuple[CaseDraft, SentryImport]:
        imported = await self.import_issue(issue_id)
        return issue_to_case_draft(imported.issue, idempotency_key=idempotency_key), imported

    async def test_connection(self) -> IntegrationTestOut:
        try:
            data = await self.http.json("GET", f"{self._org()}/", operation="get_organization")
        except IntegrationError as exc:
            return IntegrationTestOut(provider=self.provider, ok=False, detail=exc.message)
        slug = get_str(data, "slug") if isinstance(data, dict) else None
        return IntegrationTestOut(
            provider=self.provider, ok=True, detail=f"token accepted for organization {slug or 'unknown'}"
        )


__all__ = ["SentryClient", "SentryImport"]
