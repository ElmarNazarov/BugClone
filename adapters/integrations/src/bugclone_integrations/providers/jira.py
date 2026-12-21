# SPDX-License-Identifier: Apache-2.0
"""Jira Cloud REST v3 client: issue import (ADF -> text) and approval-gated ADF comment upsert (FP-21).

Auth: ``basic`` = account e-mail (setting) + API token (secret_ref), or ``bearer`` = OAuth 2.0
(3LO) access token with ``read:jira-work`` (import) and ``write:jira-work`` (comments). Comments
are made idempotent with a ``bugclone.publish`` comment property carrying the publish marker.
"""

from __future__ import annotations

import base64
from typing import Any, ClassVar
from urllib.parse import quote, urlsplit

from bugclone_domain.models.api import IntegrationTestOut
from bugclone_integrations.errors import (
    IntegrationError,
    IntegrationNotFoundError,
    IntegrationPolicyError,
    IntegrationValidationError,
)
from bugclone_integrations.importing import (
    LinkPolicy,
    build_comments,
    extract_evidence,
    issue_to_case_draft,
    sanitize_text,
)
from bugclone_integrations.models import CaseDraft, DeliveryResult, EvidenceLink, ExternalIssue
from bugclone_integrations.providers._util import as_mapping, get_list, get_str, parse_dt
from bugclone_integrations.providers.base import ProviderClient
from bugclone_integrations.publisher import (
    JIRA_KEY_RE,
    IssueCommentTarget,
    PublishAuthorization,
    PublishPayload,
    require_authorization,
)
from bugclone_integrations.redaction import RedactionFinding, merge_findings, sanitize_url
from bugclone_integrations.rendering import adf_to_text
from bugclone_integrations.secrets import Secret
from bugclone_integrations.settings import JiraSettings

COMMENT_PROPERTY_KEY = "bugclone.publish"
ISSUE_FIELDS = "summary,description,labels,status,created,updated,attachment,issuetype,project,comment"


class JiraClient(ProviderClient):
    provider: ClassVar[str] = "jira"
    settings_model = JiraSettings
    settings: JiraSettings

    _account_id: str | None
    _account_known: bool

    @classmethod
    def _connection(cls, settings: Any, secret: Secret | None) -> tuple[str, dict[str, str]]:
        headers: dict[str, str] = {}
        if secret is not None:
            if settings.auth_scheme == "bearer":
                headers["Authorization"] = f"Bearer {secret.reveal()}"
            else:
                raw = f"{settings.email}:{secret.reveal()}".encode()
                headers["Authorization"] = "Basic " + base64.b64encode(raw).decode("ascii")
        return settings.site_url, headers

    def _post_init(self, secret: Secret | None) -> None:
        self._account_id = None
        self._account_known = False

    def _site_host(self) -> str:
        return self.settings.site_url.split("://", 1)[1].split("/", 1)[0].lower()

    def link_policy(self) -> LinkPolicy:
        site = self._site_host()
        return LinkPolicy(
            provider=self.provider,
            attachment_paths=(
                (site, r"^/rest/api/[23]/attachment/content/\d+$"),
                (site, r"^/secure/attachment/\d+/"),
            ),
            web_hosts=frozenset({site}),
        )

    def attachment_auth_hosts(self) -> frozenset[str]:
        return frozenset({self._site_host()})

    def attachment_redirect_hosts(self) -> frozenset[str]:
        return frozenset({"api.media.atlassian.com"})

    def _check_key(self, key: str, operation: str, *, write: bool) -> str:
        if not JIRA_KEY_RE.match(key):
            raise IntegrationValidationError("invalid Jira issue key", provider=self.provider, operation=operation)
        project = key.split("-", 1)[0]
        allowed = set(self.settings.projects)
        if (write or allowed) and project not in allowed:
            raise IntegrationPolicyError(
                "Jira project is not in the integration allowlist",
                provider=self.provider,
                operation=operation,
                remediation="add the project key to the integration 'projects' setting",
            )
        return key

    # ------------------------------------------------------------------ import
    async def import_issue(self, key: str, *, include_comments: bool | None = None) -> ExternalIssue:
        key = self._check_key(key, "import_issue", write=False)
        data = as_mapping(
            await self.http.json(
                "GET",
                f"/rest/api/3/issue/{quote(key, safe='')}",
                operation="get_issue",
                params={"fields": ISSUE_FIELDS},
            ),
            provider=self.provider,
            operation="get_issue",
        )
        fields = data.get("fields") if isinstance(data.get("fields"), dict) else {}
        raw_body = adf_to_text(fields.get("description")) if fields.get("description") is not None else ""
        title, title_findings = sanitize_text(get_str(fields, "summary") or "", self.redactor)
        body, body_findings = sanitize_text(raw_body, self.redactor)
        raw_comments: list[dict[str, Any]] = []
        with_comments = self.settings.import_comments if include_comments is None else include_comments
        if with_comments and self.settings.max_comments > 0:
            raw_comments = [c for c in get_list(fields, "comment", "comments") if isinstance(c, dict)]
        comment_rows = [
            (
                str(c.get("id")),
                adf_to_text(c.get("body")) if c.get("body") is not None else "",
                parse_dt(c.get("created")),
            )
            for c in raw_comments
        ]
        comments, comment_findings = build_comments(comment_rows, self.redactor, limit=self.settings.max_comments)
        evidence_text = "\n".join([raw_body, *(row[1] for row in comment_rows)])
        evidence, link_findings = extract_evidence(evidence_text, self.link_policy(), self.redactor)
        attachment_links, attachment_findings = self._attachments(get_list(fields, "attachment"))
        labels = [self.redactor.redact(lbl).text[:100] for lbl in get_list(fields, "labels") if isinstance(lbl, str)]
        return ExternalIssue(
            provider=self.provider,
            external_id=get_str(data, "id") or key,
            key=key,
            url=f"{self.settings.site_url}/browse/{key}",
            title_sanitized=title[:1000],
            body_sanitized=body[:200_000],
            state=get_str(fields, "status", "name"),
            labels=labels,
            created_at=parse_dt(fields.get("created")),
            updated_at=parse_dt(fields.get("updated")),
            comments=comments,
            evidence=attachment_links + evidence,
            redactions=merge_findings(
                title_findings, body_findings, comment_findings, link_findings, attachment_findings
            ),
            repository=get_str(fields, "project", "key"),
        )

    def _attachments(self, raw: list[Any]) -> tuple[list[EvidenceLink], list[RedactionFinding]]:
        policy = self.link_policy()
        links: list[EvidenceLink] = []
        findings: list[RedactionFinding] = []
        for item in raw[:100]:
            if not isinstance(item, dict):
                continue
            content_url = get_str(item, "content")
            name = self.redactor.redact(get_str(item, "filename") or "attachment")
            findings = merge_findings(findings, name.findings)
            url = sanitize_url(content_url, drop_query=True) if content_url else None
            parts = urlsplit(url) if url else None
            host = (parts.hostname or "").lower() or None if parts else None
            path = parts.path or "/" if parts else "/"
            fetchable = bool(url and host and policy.is_attachment(host, path))
            size = item.get("size")
            links.append(
                EvidenceLink(
                    kind="attachment",
                    label=name.text[:300],
                    url=url,
                    host=host,
                    media_type=get_str(item, "mimeType"),
                    size_bytes=size if isinstance(size, int) and size >= 0 else None,
                    provider_attachment_id=get_str(item, "id"),
                    fetchable=fetchable,
                )
            )
        return links, findings

    async def import_case(
        self, key: str, *, idempotency_key: str | None = None, include_comments: bool | None = None
    ) -> CaseDraft:
        issue = await self.import_issue(key, include_comments=include_comments)
        return issue_to_case_draft(issue, idempotency_key=idempotency_key)

    # ------------------------------------------------------------------ connection test
    async def _myself(self) -> str | None:
        if not self._account_known:
            data = await self.http.json("GET", "/rest/api/3/myself", operation="get_myself")
            self._account_id = get_str(data, "accountId") if isinstance(data, dict) else None
            self._account_known = True
        return self._account_id

    async def test_connection(self) -> IntegrationTestOut:
        notes: list[str] = []
        try:
            account = await self._myself()
            notes.append("credentials accepted" if account else "credentials accepted (no account id)")
            for project in self.settings.projects[:10]:
                await self.http.json("GET", f"/rest/api/3/project/{quote(project, safe='')}", operation="get_project")
                notes.append(f"{project}: reachable")
        except IntegrationError as exc:
            return IntegrationTestOut(provider=self.provider, ok=False, detail=exc.message)
        if not self.settings.projects:
            notes.append("no project allowlist configured: publishing is disabled")
        return IntegrationTestOut(provider=self.provider, ok=True, detail="; ".join(notes))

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
        if not isinstance(target, IssueCommentTarget):
            return await super().deliver(payload, authorization, previous_external_id=previous_external_id)
        key = self._check_key(target.item, "publish_issue_comment", write=True)
        base = f"/rest/api/3/issue/{quote(key, safe='')}/comment"
        adf = payload.body["adf"]
        if previous_external_id and previous_external_id.isdigit():
            try:
                data = await self.http.json(
                    "PUT", f"{base}/{previous_external_id}", operation="update_comment", json={"body": adf}
                )
                return self._result(data, key, "updated")
            except IntegrationNotFoundError:
                pass
        existing = await self._find_marked_comment(base, payload.marker)
        if existing is not None:
            data = await self.http.json("PUT", f"{base}/{existing}", operation="update_comment", json={"body": adf})
            return self._result(data, key, "updated")
        data = await self.http.json(
            "POST",
            base,
            operation="create_comment",
            json={"body": adf, "properties": [{"key": COMMENT_PROPERTY_KEY, "value": {"marker": payload.marker}}]},
            expected=(201,),
        )
        return self._result(data, key, "created")

    async def _find_marked_comment(self, base: str, marker: str) -> str | None:
        account = await self._myself()
        if account is None:
            return None  # cannot prove authorship: create a new comment instead of editing a foreign one
        start = 0
        for _page in range(30):
            data = as_mapping(
                await self.http.json(
                    "GET",
                    base,
                    operation="list_comments",
                    params={"startAt": start, "maxResults": 100, "expand": "properties"},
                ),
                provider=self.provider,
                operation="list_comments",
            )
            comments = get_list(data, "comments")
            for comment in comments:
                if not isinstance(comment, dict):
                    continue
                if get_str(comment, "author", "accountId") != account:
                    continue
                for prop in get_list(comment, "properties"):
                    if (
                        isinstance(prop, dict)
                        and prop.get("key") == COMMENT_PROPERTY_KEY
                        and isinstance(prop.get("value"), dict)
                        and prop["value"].get("marker") == marker
                    ):
                        return str(comment.get("id"))
            total = data.get("total")
            start += len(comments)
            if not comments or not isinstance(total, int) or start >= total:
                break
        return None

    def _result(self, data: Any, key: str, operation: str) -> DeliveryResult:
        mapping = as_mapping(data, provider=self.provider, operation="comment")
        comment_id = str(mapping.get("id"))
        return DeliveryResult(
            external_id=comment_id,
            url=f"{self.settings.site_url}/browse/{key}?focusedCommentId={comment_id}",
            operation="updated" if operation == "updated" else "created",
        )


__all__ = ["COMMENT_PROPERTY_KEY", "JiraClient"]
