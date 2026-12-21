# SPDX-License-Identifier: Apache-2.0
"""Linear GraphQL client: issue import and approval-gated comment upsert (FP-21).

Auth: a personal API key (``api_key``, sent as the raw ``Authorization`` value) or an OAuth access
token (``bearer``) with ``read`` (import) and ``comments:create`` / ``write`` (publishing).
Writes require the issue's team key in the ``teams`` allowlist.
"""

from __future__ import annotations

import re
import time
from typing import Any, ClassVar
from urllib.parse import urlsplit

import httpx

from bugclone_domain.models.api import IntegrationTestOut
from bugclone_integrations.errors import (
    IntegrationAuthError,
    IntegrationError,
    IntegrationNotFoundError,
    IntegrationPolicyError,
    IntegrationResponseError,
    IntegrationScopeError,
    IntegrationValidationError,
    RateLimitedError,
)
from bugclone_integrations.http import rate_limit_delay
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
    LINEAR_ID_RE,
    IssueCommentTarget,
    PublishAuthorization,
    PublishPayload,
    require_authorization,
)
from bugclone_integrations.redaction import merge_findings, sanitize_url
from bugclone_integrations.rendering import publish_marker_footer
from bugclone_integrations.secrets import Secret
from bugclone_integrations.settings import LinearSettings

ISSUE_QUERY = """
query BugCloneIssue($id: String!, $comments: Int!) {
  issue(id: $id) {
    id identifier title description url createdAt updatedAt
    state { name }
    team { key }
    labels(first: 50) { nodes { name } }
    attachments(first: 50) { nodes { id title url sourceType } }
    comments(first: $comments) { nodes { id body createdAt } }
  }
}
"""
ISSUE_REF_QUERY = """
query BugCloneIssueRef($id: String!) { issue(id: $id) { id identifier url team { key } } }
"""
COMMENTS_QUERY = """
query BugCloneComments($id: String!, $after: String) {
  issue(id: $id) {
    comments(first: 100, after: $after) {
      nodes { id body url user { id } }
      pageInfo { hasNextPage endCursor }
    }
  }
}
"""
VIEWER_QUERY = "query BugCloneViewer { viewer { id } organization { urlKey } }"
COMMENT_CREATE = """
mutation BugCloneCommentCreate($input: CommentCreateInput!) {
  commentCreate(input: $input) { success comment { id url } }
}
"""
COMMENT_UPDATE = """
mutation BugCloneCommentUpdate($id: String!, $input: CommentUpdateInput!) {
  commentUpdate(id: $id, input: $input) { success comment { id url } }
}
"""
LINEAR_UPLOAD_HOSTS = frozenset({"uploads.linear.app"})
_IDENTIFIER_RE = re.compile(r"^([A-Z][A-Z0-9]{0,9})-[1-9]\d{0,9}$")


class LinearClient(ProviderClient):
    provider: ClassVar[str] = "linear"
    settings_model = LinearSettings
    settings: LinearSettings

    _viewer_id: str | None

    @classmethod
    def _connection(cls, settings: Any, secret: Secret | None) -> tuple[str, dict[str, str]]:
        headers = {"Content-Type": "application/json"}
        if secret is not None:
            value = secret.reveal()
            headers["Authorization"] = f"Bearer {value}" if settings.auth_scheme == "bearer" else value
        return settings.api_url, headers

    def _post_init(self, secret: Secret | None) -> None:
        self._viewer_id = None

    def link_policy(self) -> LinkPolicy:
        return LinkPolicy(
            provider=self.provider,
            attachment_hosts=LINEAR_UPLOAD_HOSTS,
            web_hosts=frozenset({"linear.app"}),
        )

    def attachment_auth_hosts(self) -> frozenset[str]:
        return LINEAR_UPLOAD_HOSTS

    # ------------------------------------------------------------------ GraphQL
    async def graphql(self, query: str, variables: dict[str, Any], *, operation: str, mutation: bool = False) -> Any:
        # Absolute URL: httpx would append a trailing slash to the base URL ("/graphql/").
        response = await self.http.request(
            "POST",
            self.settings.api_url,
            operation=operation,
            json={"query": query, "variables": variables},
            expected=(200, 400),
            idempotent=not mutation,
        )
        try:
            body = response.json()
        except ValueError:
            raise IntegrationResponseError(
                "Linear returned a non-JSON response", provider=self.provider, operation=operation
            ) from None
        if not isinstance(body, dict):
            raise IntegrationResponseError(
                "Linear returned an unexpected response shape", provider=self.provider, operation=operation
            )
        errors = body.get("errors")
        if isinstance(errors, list) and errors:
            raise self._graphql_error(errors, operation, response)
        if response.status_code != 200:
            raise IntegrationValidationError(
                "Linear rejected the request", provider=self.provider, operation=operation, status_code=400
            )
        return body.get("data")

    def _graphql_error(self, errors: list[Any], operation: str, response: httpx.Response) -> IntegrationError:
        first = errors[0] if isinstance(errors[0], dict) else {}
        ext = first.get("extensions") if isinstance(first.get("extensions"), dict) else {}
        code = str(ext.get("code") or "").upper()
        kind = str(ext.get("type") or "").lower()
        message = str(first.get("message") or "").lower()
        common = {"provider": self.provider, "operation": operation, "status_code": response.status_code}
        if code in {"AUTHENTICATION_ERROR", "UNAUTHENTICATED"} or "authentication" in kind:
            return IntegrationAuthError(
                "Linear rejected the credentials (invalid, revoked or expired key)",
                remediation="rotate the Linear API key referenced by secret_ref",
                **common,
            )
        if code == "FORBIDDEN" or "forbidden" in kind:
            return IntegrationScopeError("Linear denied the operation for this key", **common)
        if code == "RATELIMITED" or "ratelimit" in kind:
            return RateLimitedError(
                "Linear rate limit exhausted",
                retry_after_s=rate_limit_delay(response.headers, now=time.time()),
                **common,
            )
        if "not found" in message or code in {"ENTITY_NOT_FOUND", "NOT_FOUND"}:
            return IntegrationNotFoundError("Linear entity not found or not accessible", **common)
        if code in {"INVALID_INPUT", "BAD_USER_INPUT", "GRAPHQL_VALIDATION_FAILED"} or "invalid" in kind:
            return IntegrationValidationError("Linear rejected the request input", **common)
        return IntegrationResponseError("Linear returned a GraphQL error", **common)

    # ------------------------------------------------------------------ policy
    def _check_team(self, team_key: str | None, operation: str, *, write: bool) -> None:
        allowed = set(self.settings.teams)
        if (write or allowed) and (team_key is None or team_key not in allowed):
            raise IntegrationPolicyError(
                "Linear team is not in the integration allowlist",
                provider=self.provider,
                operation=operation,
                remediation="add the team key to the integration 'teams' setting",
            )

    @staticmethod
    def _validate_identifier(identifier: str, operation: str) -> None:
        if not LINEAR_ID_RE.match(identifier):
            raise IntegrationValidationError("invalid Linear issue identifier", provider="linear", operation=operation)

    # ------------------------------------------------------------------ import
    async def import_issue(self, identifier: str, *, include_comments: bool | None = None) -> ExternalIssue:
        self._validate_identifier(identifier, "import_issue")
        human = _IDENTIFIER_RE.match(identifier)
        if human is not None:
            self._check_team(human.group(1), "import_issue", write=False)
        with_comments = self.settings.import_comments if include_comments is None else include_comments
        limit = self.settings.max_comments if with_comments else 0
        data = await self.graphql(ISSUE_QUERY, {"id": identifier, "comments": max(limit, 1)}, operation="get_issue")
        issue = data.get("issue") if isinstance(data, dict) else None
        if not isinstance(issue, dict):
            raise IntegrationNotFoundError(
                "Linear issue not found or not accessible", provider=self.provider, operation="get_issue"
            )
        team_key = get_str(issue, "team", "key")
        self._check_team(team_key, "import_issue", write=False)
        raw_body = get_str(issue, "description") or ""
        title, title_findings = sanitize_text(get_str(issue, "title") or "", self.redactor)
        body, body_findings = sanitize_text(raw_body, self.redactor)
        raw_comments = [c for c in get_list(issue, "comments", "nodes") if isinstance(c, dict)] if limit else []
        comments, comment_findings = build_comments(
            ((str(c.get("id")), get_str(c, "body"), parse_dt(c.get("createdAt"))) for c in raw_comments),
            self.redactor,
            limit=limit,
        )
        evidence_text = "\n".join([raw_body, *(get_str(c, "body") or "" for c in raw_comments)])
        evidence, link_findings = extract_evidence(evidence_text, self.link_policy(), self.redactor)
        attachment_findings = []
        for node in get_list(issue, "attachments", "nodes"):
            if not isinstance(node, dict) or not get_str(node, "url"):
                continue
            url = sanitize_url(get_str(node, "url") or "", drop_query=True)
            label = self.redactor.redact(get_str(node, "title") or "attachment")
            attachment_findings = merge_findings(attachment_findings, label.findings)
            host = (urlsplit(url).hostname or "").lower() or None
            uploaded = host in LINEAR_UPLOAD_HOSTS
            evidence.append(
                EvidenceLink(
                    kind="attachment" if uploaded else "external_link",
                    label=label.text[:300],
                    url=url,
                    host=host,
                    provider_attachment_id=get_str(node, "id"),
                    fetchable=uploaded,
                )
            )
        labels = [
            self.redactor.redact(get_str(n, "name") or "").text[:100]
            for n in get_list(issue, "labels", "nodes")
            if isinstance(n, dict) and get_str(n, "name")
        ]
        issue_url = get_str(issue, "url")
        key = get_str(issue, "identifier") or identifier
        return ExternalIssue(
            provider=self.provider,
            external_id=get_str(issue, "id") or key,
            key=key,
            url=sanitize_url(issue_url, drop_query=True) if issue_url else None,
            title_sanitized=title[:1000],
            body_sanitized=body[:200_000],
            state=get_str(issue, "state", "name"),
            labels=labels,
            created_at=parse_dt(issue.get("createdAt")),
            updated_at=parse_dt(issue.get("updatedAt")),
            comments=comments,
            evidence=evidence,
            redactions=merge_findings(
                title_findings, body_findings, comment_findings, link_findings, attachment_findings
            ),
            repository=team_key,
        )

    async def import_case(
        self, identifier: str, *, idempotency_key: str | None = None, include_comments: bool | None = None
    ) -> CaseDraft:
        issue = await self.import_issue(identifier, include_comments=include_comments)
        return issue_to_case_draft(issue, idempotency_key=idempotency_key)

    # ------------------------------------------------------------------ connection test
    async def _viewer(self) -> str | None:
        if self._viewer_id is None:
            data = await self.graphql(VIEWER_QUERY, {}, operation="get_viewer")
            self._viewer_id = get_str(data, "viewer", "id") if isinstance(data, dict) else None
        return self._viewer_id

    async def test_connection(self) -> IntegrationTestOut:
        try:
            data = await self.graphql(VIEWER_QUERY, {}, operation="get_viewer")
        except IntegrationError as exc:
            return IntegrationTestOut(provider=self.provider, ok=False, detail=exc.message)
        org = get_str(data, "organization", "urlKey") if isinstance(data, dict) else None
        detail = f"key accepted for workspace {org}" if org else "key accepted"
        if not self.settings.teams:
            detail += "; no team allowlist configured: publishing is disabled"
        return IntegrationTestOut(provider=self.provider, ok=True, detail=detail)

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
        ref = await self.graphql(ISSUE_REF_QUERY, {"id": target.item}, operation="get_issue")
        issue = ref.get("issue") if isinstance(ref, dict) else None
        if not isinstance(issue, dict) or not get_str(issue, "id"):
            raise IntegrationNotFoundError(
                "Linear issue not found or not accessible", provider=self.provider, operation="get_issue"
            )
        self._check_team(get_str(issue, "team", "key"), "publish_issue_comment", write=True)
        issue_id = get_str(issue, "id") or ""
        markdown = payload.body["markdown"]
        comment_id = previous_external_id or await self._find_marked_comment(issue_id, payload.marker)
        if comment_id:
            try:
                data = await self.graphql(
                    COMMENT_UPDATE,
                    {"id": comment_id, "input": {"body": markdown}},
                    operation="update_comment",
                    mutation=True,
                )
                return self._result(data, "commentUpdate", "updated")
            except IntegrationNotFoundError:
                pass
        data = await self.graphql(
            COMMENT_CREATE,
            {"input": {"issueId": issue_id, "body": markdown}},
            operation="create_comment",
            mutation=True,
        )
        return self._result(data, "commentCreate", "created")

    async def _find_marked_comment(self, issue_id: str, marker: str) -> str | None:
        viewer = await self._viewer()
        if viewer is None:
            return None
        footer = publish_marker_footer(marker)
        after: str | None = None
        for _page in range(30):
            data = await self.graphql(COMMENTS_QUERY, {"id": issue_id, "after": after}, operation="list_comments")
            issue_node = data.get("issue") if isinstance(data, dict) else None
            raw_connection = issue_node.get("comments") if isinstance(issue_node, dict) else None
            connection: dict[str, Any] = raw_connection if isinstance(raw_connection, dict) else {}
            for node in get_list(connection, "nodes"):
                if (
                    isinstance(node, dict)
                    and footer in str(node.get("body") or "")
                    and get_str(node, "user", "id") == viewer
                ):
                    return get_str(node, "id")
            page_info = connection.get("pageInfo")
            if not isinstance(page_info, dict) or not page_info.get("hasNextPage"):
                break
            after = get_str(page_info, "endCursor")
        return None

    def _result(self, data: Any, field: str, operation: str) -> DeliveryResult:
        mapping = as_mapping(data, provider=self.provider, operation=field)
        result = mapping.get(field) if isinstance(mapping.get(field), dict) else {}
        if not result.get("success"):
            raise IntegrationValidationError(
                "Linear did not accept the comment", provider=self.provider, operation=field
            )
        comment = result.get("comment") if isinstance(result.get("comment"), dict) else {}
        url = get_str(comment, "url")
        return DeliveryResult(
            external_id=get_str(comment, "id") or "",
            url=sanitize_url(url, drop_query=True) if url else None,
            operation="updated" if operation == "updated" else "created",
        )


__all__ = ["LinearClient"]
