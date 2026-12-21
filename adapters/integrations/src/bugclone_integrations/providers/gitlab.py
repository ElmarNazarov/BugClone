# SPDX-License-Identifier: Apache-2.0
"""GitLab REST v4 client: issue + note import and approval-gated note upsert (FP-21).

Token scopes: ``read_api`` for import; ``api`` (or a project access token with Reporter+ role and
``api`` scope) for publishing notes. Writes require the project in the ``projects`` allowlist.
Merge-request creation is not implemented (capability matrix: unsupported).
"""

from __future__ import annotations

from typing import Any, ClassVar
from urllib.parse import quote

from bugclone_domain.models.api import IntegrationTestOut
from bugclone_integrations.errors import (
    IntegrationError,
    IntegrationNotFoundError,
    IntegrationPolicyError,
    IntegrationScopeError,
)
from bugclone_integrations.importing import (
    LinkPolicy,
    build_comments,
    extract_evidence,
    issue_to_case_draft,
    sanitize_text,
)
from bugclone_integrations.models import CaseDraft, DeliveryResult, ExternalIssue
from bugclone_integrations.providers._util import as_mapping, get_list, get_str, parse_dt
from bugclone_integrations.providers.base import ProviderClient
from bugclone_integrations.publisher import (
    IssueCommentTarget,
    PublishAuthorization,
    PublishPayload,
    require_authorization,
)
from bugclone_integrations.redaction import merge_findings, sanitize_url
from bugclone_integrations.rendering import publish_marker_comment
from bugclone_integrations.secrets import Secret
from bugclone_integrations.settings import GitLabSettings


class GitLabClient(ProviderClient):
    provider: ClassVar[str] = "gitlab"
    settings_model = GitLabSettings
    settings: GitLabSettings

    _viewer_id: str | None
    _viewer_known: bool

    @classmethod
    def _connection(cls, settings: Any, secret: Secret | None) -> tuple[str, dict[str, str]]:
        headers: dict[str, str] = {}
        if secret is not None:
            if settings.auth_scheme == "bearer":
                headers["Authorization"] = f"Bearer {secret.reveal()}"
            else:
                headers["PRIVATE-TOKEN"] = secret.reveal()
        return settings.api_url, headers

    def _post_init(self, secret: Secret | None) -> None:
        self._viewer_id = None
        self._viewer_known = False

    # ------------------------------------------------------------------ policy
    def _web_host(self) -> str:
        return self.settings.web_url.split("://", 1)[1].split("/", 1)[0].lower()

    def _api_host(self) -> str:
        return self.settings.api_url.split("://", 1)[1].split("/", 1)[0].lower()

    def link_policy(self, project: str | None = None) -> LinkPolicy:
        web = self._web_host()
        return LinkPolicy(
            provider=self.provider,
            attachment_paths=((web, r"/uploads/[0-9a-f]{16,64}/"),),
            web_hosts=frozenset({web}),
            relative_base=f"{self.settings.web_url}/{project}" if project else None,
        )

    def attachment_auth_hosts(self) -> frozenset[str]:
        return frozenset({self._web_host(), self._api_host()})

    def _allowed(self, project: str) -> bool:
        return project.lower() in {p.lower() for p in self.settings.projects}

    @staticmethod
    def _project_path(project: str) -> str:
        return f"/projects/{quote(project, safe='')}"

    # ------------------------------------------------------------------ import
    async def check_project(self, project: str) -> dict[str, Any]:
        data = as_mapping(
            await self.http.json("GET", self._project_path(project), operation="get_project"),
            provider=self.provider,
            operation="get_project",
        )
        return {
            "path_with_namespace": get_str(data, "path_with_namespace") or project,
            "visibility": get_str(data, "visibility"),
            "permissions": data.get("permissions") if isinstance(data.get("permissions"), dict) else {},
        }

    async def import_issue(self, project: str, iid: int, *, include_comments: bool | None = None) -> ExternalIssue:
        if self.settings.projects and not self._allowed(project):
            raise IntegrationPolicyError(
                "project is not in the GitLab allowlist",
                provider=self.provider,
                operation="import_issue",
                remediation="add the project path to the integration 'projects' setting",
            )
        info = await self.check_project(project)
        path = info["path_with_namespace"]
        base = f"{self._project_path(project)}/issues/{int(iid)}"
        data = as_mapping(
            await self.http.json("GET", base, operation="get_issue"), provider=self.provider, operation="get_issue"
        )
        raw_body = get_str(data, "description") or ""
        title, title_findings = sanitize_text(get_str(data, "title") or "", self.redactor)
        body, body_findings = sanitize_text(raw_body, self.redactor)
        raw_notes: list[dict[str, Any]] = []
        with_comments = self.settings.import_comments if include_comments is None else include_comments
        if with_comments and self.settings.max_comments > 0:
            notes = await self.http.paginate(
                f"{base}/notes",
                operation="list_issue_notes",
                params={"sort": "asc", "order_by": "created_at", "per_page": 100},
                max_items=self.settings.max_comments * 2,
            )
            raw_notes = [n for n in notes if isinstance(n, dict) and not n.get("system")]
        comments, comment_findings = build_comments(
            ((str(n.get("id")), get_str(n, "body"), parse_dt(n.get("created_at"))) for n in raw_notes),
            self.redactor,
            limit=self.settings.max_comments,
        )
        evidence_text = "\n".join([raw_body, *(get_str(n, "body") or "" for n in raw_notes)])
        evidence, link_findings = extract_evidence(evidence_text, self.link_policy(path), self.redactor)
        labels = [self.redactor.redact(lbl).text[:100] for lbl in get_list(data, "labels") if isinstance(lbl, str)]
        web_url = get_str(data, "web_url")
        return ExternalIssue(
            provider=self.provider,
            external_id=f"{path}#{int(iid)}",
            key=f"{path}#{int(iid)}",
            url=sanitize_url(web_url, drop_query=True) if web_url else None,
            title_sanitized=title[:1000],
            body_sanitized=body[:200_000],
            state=get_str(data, "state"),
            labels=labels,
            created_at=parse_dt(data.get("created_at")),
            updated_at=parse_dt(data.get("updated_at")),
            comments=comments,
            evidence=evidence,
            redactions=merge_findings(title_findings, body_findings, comment_findings, link_findings),
            repository=path,
        )

    async def import_case(
        self,
        project: str,
        iid: int,
        *,
        idempotency_key: str | None = None,
        include_comments: bool | None = None,
    ) -> CaseDraft:
        issue = await self.import_issue(project, iid, include_comments=include_comments)
        return issue_to_case_draft(issue, idempotency_key=idempotency_key)

    # ------------------------------------------------------------------ connection test
    async def _viewer(self) -> str | None:
        if not self._viewer_known:
            try:
                data = await self.http.json("GET", "/user", operation="get_viewer")
                self._viewer_id = get_str(data, "id") if isinstance(data, dict) else None
            except (IntegrationScopeError, IntegrationNotFoundError):
                self._viewer_id = None
            self._viewer_known = True
        return self._viewer_id

    async def test_connection(self) -> IntegrationTestOut:
        scopes: list[str] = []
        notes: list[str] = []
        try:
            try:
                data = await self.http.json("GET", "/personal_access_tokens/self", operation="get_token_info")
                if isinstance(data, dict):
                    scopes = [str(s) for s in get_list(data, "scopes")]
                    expires = get_str(data, "expires_at")
                    notes.append(f"token accepted; expires {expires or 'never'}")
            except IntegrationNotFoundError:
                await self.http.json("GET", "/user", operation="get_viewer")
                notes.append("token accepted (OAuth token)")
            for project in self.settings.projects[:10]:
                info = await self.check_project(project)
                notes.append(f"{info['path_with_namespace']}: reachable")
        except IntegrationError as exc:
            return IntegrationTestOut(provider=self.provider, ok=False, detail=exc.message, scopes=scopes)
        if not self.settings.projects:
            notes.append("no project allowlist configured: publishing is disabled")
        return IntegrationTestOut(provider=self.provider, ok=True, detail="; ".join(notes), scopes=scopes)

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
        assert target.container is not None
        if not self._allowed(target.container):
            raise IntegrationPolicyError(
                "writes require the project in the GitLab allowlist",
                provider=self.provider,
                operation="publish_issue_comment",
            )
        base = f"{self._project_path(target.container)}/issues/{int(target.item)}/notes"
        markdown = payload.body["markdown"]
        if previous_external_id and previous_external_id.isdigit():
            try:
                data = await self.http.json(
                    "PUT", f"{base}/{previous_external_id}", operation="update_note", json={"body": markdown}
                )
                return self._note_result(data, target, "updated")
            except IntegrationNotFoundError:
                pass
        existing = await self._find_marked_note(base, payload.marker)
        if existing is not None:
            data = await self.http.json("PUT", f"{base}/{existing}", operation="update_note", json={"body": markdown})
            return self._note_result(data, target, "updated")
        data = await self.http.json("POST", base, operation="create_note", json={"body": markdown}, expected=(201,))
        return self._note_result(data, target, "created")

    async def _find_marked_note(self, base: str, marker: str) -> str | None:
        marker_text = publish_marker_comment(marker)
        viewer = await self._viewer()
        if viewer is None:
            return None  # cannot prove authorship: create a new note instead of editing a foreign one
        notes = await self.http.paginate(
            base, operation="list_issue_notes", params={"per_page": 100}, max_items=3000, max_pages=30
        )
        for note in notes:
            if not isinstance(note, dict) or marker_text not in str(note.get("body") or ""):
                continue
            author = note.get("author") if isinstance(note.get("author"), dict) else {}
            if str(author.get("id")) == viewer:
                return str(note.get("id"))
        return None

    def _note_result(self, data: Any, target: IssueCommentTarget, operation: str) -> DeliveryResult:
        mapping = as_mapping(data, provider=self.provider, operation="note")
        note_id = str(mapping.get("id"))
        url = f"{self.settings.web_url}/{target.container}/-/issues/{target.item}#note_{note_id}"
        return DeliveryResult(
            external_id=note_id, url=url, operation="updated" if operation == "updated" else "created"
        )


__all__ = ["GitLabClient"]
