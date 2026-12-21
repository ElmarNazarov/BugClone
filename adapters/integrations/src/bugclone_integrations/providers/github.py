# SPDX-License-Identifier: Apache-2.0
"""GitHub REST v3 client: issue import, comments, check runs and draft pull requests (FR-42, FP-17, FP-21).

Token scopes (least privilege): issue import needs read access to the repository (classic PAT
``repo``/``public_repo`` read, fine-grained "Issues: read" + "Metadata: read", or a GitHub App
installation token with ``issues: read``). Publishing needs "Issues: write"; check runs need a
GitHub App with ``checks: write``; pull requests need "Contents: write" + "Pull requests: write".
All writes additionally require the repository in the ``repositories`` allowlist and an approval.
"""

from __future__ import annotations

from datetime import UTC, datetime
from typing import Any, ClassVar
from urllib.parse import quote

from bugclone_domain.models.api import GithubIssueImport, IntegrationTestOut
from bugclone_integrations.errors import (
    IntegrationAuthError,
    IntegrationConflictError,
    IntegrationError,
    IntegrationNotFoundError,
    IntegrationPolicyError,
    IntegrationScopeError,
    IntegrationValidationError,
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
    CheckRunTarget,
    IssueCommentTarget,
    PublishAuthorization,
    PublishPayload,
    PullRequestTarget,
    require_authorization,
)
from bugclone_integrations.redaction import merge_findings, sanitize_url
from bugclone_integrations.rendering import publish_marker_comment
from bugclone_integrations.secrets import Secret
from bugclone_integrations.settings import GitHubSettings

GITHUB_API_VERSION = "2022-11-28"


class GitHubClient(ProviderClient):
    provider: ClassVar[str] = "github"
    settings_model = GitHubSettings
    settings: GitHubSettings

    _viewer: str | None
    _viewer_known: bool

    @classmethod
    def _connection(cls, settings: Any, secret: Secret | None) -> tuple[str, dict[str, str]]:
        headers = {"Accept": "application/vnd.github+json", "X-GitHub-Api-Version": GITHUB_API_VERSION}
        if secret is not None:
            headers["Authorization"] = f"Bearer {secret.reveal()}"
        return settings.api_url, headers

    def _post_init(self, secret: Secret | None) -> None:
        self._viewer = None
        self._viewer_known = False

    # ------------------------------------------------------------------ policy
    def _web_host(self) -> str:
        return (self.settings.web_url.split("://", 1)[1].split("/", 1)[0]).lower()

    def _api_host(self) -> str:
        return (self.settings.api_url.split("://", 1)[1].split("/", 1)[0]).lower()

    def link_policy(self) -> LinkPolicy:
        web = self._web_host()
        hosts = {
            "user-images.githubusercontent.com",
            "private-user-images.githubusercontent.com",
            "objects.githubusercontent.com",
            *self.settings.attachment_hosts,
        }
        return LinkPolicy(
            provider=self.provider,
            attachment_hosts=frozenset(hosts),
            attachment_paths=(
                (web, r"^/user-attachments/(?:assets|files)/"),
                (web, r"^/[^/]+/[^/]+/files/\d+/"),
            ),
            web_hosts=frozenset({web}),
        )

    def attachment_auth_hosts(self) -> frozenset[str]:
        return frozenset({self._web_host(), self._api_host()})

    def attachment_redirect_hosts(self) -> frozenset[str]:
        return frozenset(
            {
                "objects.githubusercontent.com",
                "private-user-images.githubusercontent.com",
                "github-production-user-asset-6210df.s3.amazonaws.com",
                "github-production-repository-file-5c1aeb.s3.amazonaws.com",
            }
        )

    def _allowed(self, repo: str) -> bool:
        return repo.lower() in {r.lower() for r in self.settings.repositories}

    def _check_import_allowed(self, repo: str) -> None:
        if self.settings.repositories and not self._allowed(repo):
            raise IntegrationPolicyError(
                "repository is not in the project's GitHub allowlist",
                provider=self.provider,
                operation="import_issue",
                remediation="add the repository to the integration 'repositories' setting",
            )

    def _check_write_allowed(self, repo: str, operation: str) -> None:
        if not self._allowed(repo):
            raise IntegrationPolicyError(
                "writes require the repository in the project's GitHub allowlist",
                provider=self.provider,
                operation=operation,
                remediation="add the repository to the integration 'repositories' setting",
            )

    @staticmethod
    def _repo_path(repo: str) -> str:
        owner, name = repo.split("/", 1)
        return f"/repos/{quote(owner, safe='')}/{quote(name, safe='')}"

    # ------------------------------------------------------------------ import
    async def check_repository(self, repo: str) -> dict[str, Any]:
        """Scope check before ingestion: the token must see the repository with pull access."""
        data = as_mapping(
            await self.http.json("GET", self._repo_path(repo), operation="get_repository"),
            provider=self.provider,
            operation="get_repository",
        )
        permissions = data.get("permissions")
        if isinstance(permissions, dict) and permissions.get("pull") is False:
            raise IntegrationScopeError(
                "the token has no read access to the repository",
                provider=self.provider,
                operation="get_repository",
            )
        return {
            "full_name": get_str(data, "full_name") or repo,
            "private": bool(data.get("private")),
            "permissions": permissions if isinstance(permissions, dict) else {},
            "default_branch": get_str(data, "default_branch"),
        }

    async def import_issue(self, repo: str, number: int, *, include_comments: bool | None = None) -> ExternalIssue:
        self._check_import_allowed(repo)
        repo_info = await self.check_repository(repo)
        operation = "get_issue"
        data = as_mapping(
            await self.http.json("GET", f"{self._repo_path(repo)}/issues/{int(number)}", operation=operation),
            provider=self.provider,
            operation=operation,
        )
        raw_body = get_str(data, "body") or ""
        title, title_findings = sanitize_text(get_str(data, "title") or "", self.redactor)
        body, body_findings = sanitize_text(raw_body, self.redactor)
        raw_comments: list[dict[str, Any]] = []
        with_comments = self.settings.import_comments if include_comments is None else include_comments
        if with_comments and self.settings.max_comments > 0 and int(data.get("comments") or 0) > 0:
            pages = await self.http.paginate(
                f"{self._repo_path(repo)}/issues/{int(number)}/comments",
                operation="list_issue_comments",
                params={"per_page": 100},
                max_items=self.settings.max_comments,
            )
            raw_comments = [c for c in pages if isinstance(c, dict)]
        comments, comment_findings = build_comments(
            ((str(c.get("id")), get_str(c, "body"), parse_dt(c.get("created_at"))) for c in raw_comments),
            self.redactor,
            limit=self.settings.max_comments,
        )
        evidence_text = "\n".join([raw_body, *(get_str(c, "body") or "" for c in raw_comments)])
        evidence, link_findings = extract_evidence(evidence_text, self.link_policy(), self.redactor)
        labels = []
        for label in get_list(data, "labels"):
            name = label.get("name") if isinstance(label, dict) else label
            if isinstance(name, str) and name:
                labels.append(self.redactor.redact(name).text[:100])
        html_url = get_str(data, "html_url")
        return ExternalIssue(
            provider=self.provider,
            external_id=f"{repo_info['full_name']}#{int(number)}",
            key=f"{repo_info['full_name']}#{int(number)}",
            url=sanitize_url(html_url, drop_query=True) if html_url else None,
            title_sanitized=title[:1000],
            body_sanitized=body[:200_000],
            state=get_str(data, "state"),
            labels=labels,
            created_at=parse_dt(data.get("created_at")),
            updated_at=parse_dt(data.get("updated_at")),
            is_pull_request="pull_request" in data,
            comments=comments,
            evidence=evidence,
            redactions=merge_findings(title_findings, body_findings, comment_findings, link_findings),
            repository=repo_info["full_name"],
        )

    async def import_case(
        self,
        request: GithubIssueImport | None = None,
        *,
        repo: str | None = None,
        number: int | None = None,
        idempotency_key: str | None = None,
        include_comments: bool | None = None,
    ) -> CaseDraft:
        if request is not None:
            repo, number, idempotency_key = (
                request.repo,
                request.issue_number,
                request.idempotency_key or idempotency_key,
            )
        if not repo or not number:
            raise IntegrationValidationError(
                "repo and issue number are required", provider=self.provider, operation="import_issue"
            )
        issue = await self.import_issue(repo, number, include_comments=include_comments)
        return issue_to_case_draft(issue, idempotency_key=idempotency_key)

    # ------------------------------------------------------------------ connection test
    async def _viewer_login(self) -> str | None:
        if self._viewer_known:
            return self._viewer
        try:
            data = await self.http.json("GET", "/user", operation="get_viewer")
            self._viewer = get_str(data, "login") if isinstance(data, dict) else None
        except (IntegrationScopeError, IntegrationNotFoundError):
            self._viewer = None  # installation tokens cannot read /user
        self._viewer_known = True
        return self._viewer

    async def test_connection(self) -> IntegrationTestOut:
        scopes: list[str] = []
        notes: list[str] = []
        try:
            try:
                response = await self.http.request("GET", "/user", operation="get_viewer")
                header = response.headers.get("x-oauth-scopes")
                scopes = [s.strip() for s in header.split(",") if s.strip()] if header else []
                notes.append("token accepted (user token)")
            except IntegrationScopeError:
                await self.http.request(
                    "GET", "/installation/repositories", operation="list_installation_repos", params={"per_page": 1}
                )
                notes.append("token accepted (GitHub App installation token)")
            for repo in self.settings.repositories[:10]:
                info = await self.check_repository(repo)
                perms = info["permissions"]
                notes.append(
                    f"{info['full_name']}: pull={perms.get('pull', 'n/a')} push={perms.get('push', 'n/a')}"
                    f" private={info['private']}"
                )
        except IntegrationError as exc:
            return IntegrationTestOut(provider=self.provider, ok=False, detail=exc.message, scopes=scopes)
        if not self.settings.repositories:
            notes.append("no repository allowlist configured: publishing is disabled")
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
        if isinstance(target, IssueCommentTarget):
            assert target.container is not None
            self._check_write_allowed(target.container, "publish_issue_comment")
            return await self._upsert_comment(
                target.container, int(target.item), payload.body["markdown"], payload.marker, previous_external_id
            )
        if isinstance(target, CheckRunTarget):
            self._check_write_allowed(target.repo, "publish_check_run")
            return await self._create_check_run(target, payload)
        if isinstance(target, PullRequestTarget):
            self._check_write_allowed(target.repo, "create_pull_request")
            return await self._create_pull_request(target, payload)
        return await super().deliver(payload, authorization, previous_external_id=previous_external_id)

    async def _upsert_comment(
        self, repo: str, number: int, markdown: str, marker: str, previous_external_id: str | None
    ) -> DeliveryResult:
        base = self._repo_path(repo)
        if previous_external_id and previous_external_id.isdigit():
            try:
                data = await self.http.json(
                    "PATCH",
                    f"{base}/issues/comments/{previous_external_id}",
                    operation="update_issue_comment",
                    json={"body": markdown},
                    expected=(200,),
                )
                return self._comment_result(data, "updated")
            except IntegrationNotFoundError:
                pass  # comment was deleted: fall through to marker search / create
        existing_id = await self._find_marked_comment(base, number, marker)
        if existing_id is not None:
            data = await self.http.json(
                "PATCH",
                f"{base}/issues/comments/{existing_id}",
                operation="update_issue_comment",
                json={"body": markdown},
                expected=(200,),
            )
            return self._comment_result(data, "updated")
        data = await self.http.json(
            "POST",
            f"{base}/issues/{number}/comments",
            operation="create_issue_comment",
            json={"body": markdown},
            expected=(201,),
        )
        return self._comment_result(data, "created")

    async def _find_marked_comment(self, base: str, number: int, marker: str) -> str | None:
        marker_text = publish_marker_comment(marker)
        viewer = await self._viewer_login()
        comments = await self.http.paginate(
            f"{base}/issues/{number}/comments",
            operation="list_issue_comments",
            params={"per_page": 100},
            max_items=3000,
            max_pages=30,
        )
        for comment in comments:
            if not isinstance(comment, dict) or marker_text not in str(comment.get("body") or ""):
                continue
            user = comment.get("user") if isinstance(comment.get("user"), dict) else {}
            login = str(user.get("login") or "")
            # Only ever update comments authored by this integration (never a user's spoofed marker).
            if viewer is not None and login.lower() != viewer.lower():
                continue
            if viewer is None and not (user.get("type") == "Bot" or login.endswith("[bot]")):
                continue
            return str(comment.get("id"))
        return None

    def _comment_result(self, data: Any, operation: str) -> DeliveryResult:
        mapping = as_mapping(data, provider=self.provider, operation="issue_comment")
        html_url = get_str(mapping, "html_url")
        return DeliveryResult(
            external_id=str(mapping.get("id")),
            url=sanitize_url(html_url, drop_query=True) if html_url else None,
            operation="updated" if operation == "updated" else "created",
        )

    async def _create_check_run(self, target: CheckRunTarget, payload: PublishPayload) -> DeliveryResult:
        body: dict[str, Any] = {
            "name": target.name,
            "head_sha": target.head_sha,
            "status": "completed",
            "conclusion": target.conclusion,
            "completed_at": datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%SZ"),
            "external_id": f"bugclone-{payload.marker}",
            "output": {"title": payload.body["title"], "summary": payload.body["summary"]},
        }
        if target.details_url:
            body["details_url"] = target.details_url
        data = as_mapping(
            await self.http.json(
                "POST",
                f"{self._repo_path(target.repo)}/check-runs",
                operation="create_check_run",
                json=body,
                expected=(201,),
            ),
            provider=self.provider,
            operation="create_check_run",
        )
        html_url = get_str(data, "html_url")
        return DeliveryResult(external_id=str(data.get("id")), url=html_url, operation="created")

    async def _create_pull_request(self, target: PullRequestTarget, payload: PublishPayload) -> DeliveryResult:
        base = self._repo_path(target.repo)
        files = payload.body.get("files") or []
        created_ref = False
        if files:
            ref = as_mapping(
                await self.http.json(
                    "GET", f"{base}/git/ref/heads/{quote(target.base, safe='/')}", operation="get_base_ref"
                ),
                provider=self.provider,
                operation="get_base_ref",
            )
            base_sha = get_str(ref, "object", "sha")
            commit = as_mapping(
                await self.http.json("GET", f"{base}/git/commits/{base_sha}", operation="get_base_commit"),
                provider=self.provider,
                operation="get_base_commit",
            )
            base_tree = get_str(commit, "tree", "sha")
            tree_entries: list[dict[str, Any]] = []
            for change in files:
                entry: dict[str, Any] = {"path": change["path"], "mode": change["mode"], "type": "blob"}
                if change.get("content") is None:
                    entry["sha"] = None
                else:
                    entry["content"] = change["content"]
                tree_entries.append(entry)
            tree = as_mapping(
                await self.http.json(
                    "POST",
                    f"{base}/git/trees",
                    operation="create_tree",
                    json={"base_tree": base_tree, "tree": tree_entries},
                    expected=(201,),
                ),
                provider=self.provider,
                operation="create_tree",
            )
            new_commit = as_mapping(
                await self.http.json(
                    "POST",
                    f"{base}/git/commits",
                    operation="create_commit",
                    json={
                        "message": payload.body["commit_message"],
                        "tree": get_str(tree, "sha"),
                        "parents": [base_sha],
                    },
                    expected=(201,),
                ),
                provider=self.provider,
                operation="create_commit",
            )
            try:
                await self.http.json(
                    "POST",
                    f"{base}/git/refs",
                    operation="create_branch",
                    json={"ref": f"refs/heads/{target.head_branch}", "sha": get_str(new_commit, "sha")},
                    expected=(201,),
                )
            except IntegrationValidationError:
                raise IntegrationConflictError(
                    "the head branch already exists; BugClone never overwrites existing branches",
                    provider=self.provider,
                    operation="create_branch",
                ) from None
            created_ref = True
        try:
            pull = as_mapping(
                await self.http.json(
                    "POST",
                    f"{base}/pulls",
                    operation="create_pull_request",
                    json={
                        "title": payload.body["title"],
                        "head": target.head_branch,
                        "base": target.base,
                        "body": payload.body["body"],
                        "draft": target.draft,
                        "maintainer_can_modify": False,
                    },
                    expected=(201,),
                ),
                provider=self.provider,
                operation="create_pull_request",
            )
        except (IntegrationValidationError, IntegrationScopeError, IntegrationAuthError):
            if created_ref:
                await self._delete_branch(base, target.head_branch)
            raise
        html_url = get_str(pull, "html_url")
        return DeliveryResult(external_id=str(pull.get("number")), url=html_url, operation="created")

    async def _delete_branch(self, base: str, branch: str) -> None:
        """Best-effort rollback of a branch BugClone created for a pull request that failed."""
        try:
            await self.http.request(
                "DELETE", f"{base}/git/refs/heads/{quote(branch, safe='/')}", operation="delete_branch"
            )
        except IntegrationError:
            return


__all__ = ["GITHUB_API_VERSION", "GitHubClient"]
