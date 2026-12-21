# SPDX-License-Identifier: Apache-2.0
"""Per-provider, non-secret integration settings (``IntegrationConfig.settings``).

Settings are strict (unknown keys rejected). Endpoint URLs must be https without credentials,
query or fragment; plain http is accepted only for loopback hosts or with an explicit
``allow_insecure_http`` opt-in (self-hosted Jaeger/Tempo on a lab network).
"""

from __future__ import annotations

import re
from typing import Literal
from urllib.parse import urlsplit

from pydantic import Field, field_validator, model_validator

from bugclone_domain.models.common import StrictModel

GITHUB_REPO_PATTERN = r"^[A-Za-z0-9_.\-]+/[A-Za-z0-9_.\-]+$"
GITLAB_PROJECT_PATTERN = r"^[A-Za-z0-9_.\-]+(?:/[A-Za-z0-9_.\-]+){1,20}$"
LOOPBACK_HOSTS = frozenset({"localhost", "127.0.0.1", "::1"})
_HOST_RE = re.compile(r"^[a-z0-9.\-]{1,253}$")


def validate_endpoint(url: str, *, allow_insecure_http: bool = False) -> str:
    try:
        parts = urlsplit(url.strip())
    except ValueError as exc:
        raise ValueError("endpoint is not a valid URL") from exc
    if parts.scheme not in ("https", "http") or not parts.hostname:
        raise ValueError("endpoint must be an absolute http(s) URL")
    if parts.username or parts.password or "@" in parts.netloc:
        raise ValueError("endpoint must not embed credentials; use secret_ref")
    if parts.query or parts.fragment:
        raise ValueError("endpoint must not contain a query string or fragment")
    if parts.scheme == "http" and parts.hostname not in LOOPBACK_HOSTS and not allow_insecure_http:
        raise ValueError("endpoint must use https (set allow_insecure_http for a lab-network endpoint)")
    return url.strip().rstrip("/")


class _EndpointSettings(StrictModel):
    allow_insecure_http: bool = False
    timeout_s: float = Field(default=30.0, gt=0, le=300)


class GitHubSettings(_EndpointSettings):
    api_url: str = "https://api.github.com"
    web_url: str = "https://github.com"
    repositories: list[str] = Field(
        default_factory=list, description="Allowlist (owner/repo). Required for any write; enforced on import if set"
    )
    webhook_labels: list[str] = Field(
        default_factory=lambda: ["bugclone"], description="Issue labels that make a webhook suggest an import"
    )
    import_comments: bool = False
    max_comments: int = Field(default=50, ge=0, le=500)
    attachment_hosts: list[str] = Field(default_factory=list, description="Extra attachment hosts (GitHub Enterprise)")

    @field_validator("repositories")
    @classmethod
    def _repos(cls, value: list[str]) -> list[str]:
        for repo in value:
            if not re.match(GITHUB_REPO_PATTERN, repo):
                raise ValueError("repositories must be owner/repo entries")
        return value

    @model_validator(mode="after")
    def _urls(self) -> GitHubSettings:
        self.api_url = validate_endpoint(self.api_url, allow_insecure_http=self.allow_insecure_http)
        self.web_url = validate_endpoint(self.web_url, allow_insecure_http=self.allow_insecure_http)
        for host in self.attachment_hosts:
            if not _HOST_RE.match(host):
                raise ValueError("attachment_hosts must be bare lower-case host names")
        return self


class GitLabSettings(_EndpointSettings):
    api_url: str = "https://gitlab.com/api/v4"
    auth_scheme: Literal["private-token", "bearer"] = "private-token"
    projects: list[str] = Field(default_factory=list, description="Allowlist of project paths (group/project)")
    webhook_labels: list[str] = Field(default_factory=lambda: ["bugclone"])
    import_comments: bool = False
    max_comments: int = Field(default=50, ge=0, le=500)

    @field_validator("projects")
    @classmethod
    def _projects(cls, value: list[str]) -> list[str]:
        for project in value:
            if not re.match(GITLAB_PROJECT_PATTERN, project):
                raise ValueError("projects must be group/project paths")
        return value

    @model_validator(mode="after")
    def _urls(self) -> GitLabSettings:
        self.api_url = validate_endpoint(self.api_url, allow_insecure_http=self.allow_insecure_http)
        return self

    @property
    def web_url(self) -> str:
        url = self.api_url
        return url[: -len("/api/v4")] if url.endswith("/api/v4") else url


class JiraSettings(_EndpointSettings):
    site_url: str = Field(description="https://<site>.atlassian.net")
    auth_scheme: Literal["basic", "bearer"] = "basic"
    email: str | None = Field(default=None, description="Account e-mail for basic auth with an API token")
    projects: list[str] = Field(default_factory=list, description="Allowlist of project keys")
    import_comments: bool = False
    max_comments: int = Field(default=50, ge=0, le=500)

    @field_validator("projects")
    @classmethod
    def _projects(cls, value: list[str]) -> list[str]:
        for key in value:
            if not re.match(r"^[A-Z][A-Z0-9_]{0,30}$", key):
                raise ValueError("projects must be Jira project keys")
        return value

    @model_validator(mode="after")
    def _check(self) -> JiraSettings:
        self.site_url = validate_endpoint(self.site_url, allow_insecure_http=self.allow_insecure_http)
        if self.auth_scheme == "basic" and not self.email:
            raise ValueError("basic auth needs the account email setting")
        return self


class LinearSettings(_EndpointSettings):
    api_url: str = "https://api.linear.app/graphql"
    auth_scheme: Literal["api_key", "bearer"] = "api_key"
    teams: list[str] = Field(default_factory=list, description="Allowlist of team keys (ENG, OPS)")
    import_comments: bool = False
    max_comments: int = Field(default=50, ge=0, le=250)
    webhook_timestamp_tolerance_s: int = Field(default=60, ge=5, le=3600)

    @field_validator("teams")
    @classmethod
    def _teams(cls, value: list[str]) -> list[str]:
        for key in value:
            if not re.match(r"^[A-Z][A-Z0-9]{0,9}$", key):
                raise ValueError("teams must be Linear team keys")
        return value

    @model_validator(mode="after")
    def _urls(self) -> LinearSettings:
        self.api_url = validate_endpoint(self.api_url, allow_insecure_http=self.allow_insecure_http)
        return self


class SlackSettings(_EndpointSettings):
    mode: Literal["incoming_webhook", "bot"] = "incoming_webhook"
    api_url: str = "https://slack.com/api"
    channels: list[str] = Field(default_factory=list, description="Allowlist of channel ids for bot mode")
    webhook_hosts: list[str] = Field(default_factory=lambda: ["hooks.slack.com"])
    signature_tolerance_s: int = Field(default=300, ge=30, le=3600)

    @field_validator("channels")
    @classmethod
    def _channels(cls, value: list[str]) -> list[str]:
        for channel in value:
            if not re.match(r"^[A-Z0-9]{6,20}$", channel):
                raise ValueError("channels must be Slack channel ids (e.g. C0123456789)")
        return value

    @model_validator(mode="after")
    def _urls(self) -> SlackSettings:
        self.api_url = validate_endpoint(self.api_url, allow_insecure_http=self.allow_insecure_http)
        for host in self.webhook_hosts:
            if not _HOST_RE.match(host):
                raise ValueError("webhook_hosts must be bare lower-case host names")
        return self


class SentrySettings(_EndpointSettings):
    api_url: str = "https://sentry.io/api/0"
    organization: str = Field(pattern=r"^[a-z0-9][a-z0-9_\-]{0,63}$")
    projects: list[str] = Field(default_factory=list, description="Allowlist of project slugs")
    webhook_timestamp_tolerance_s: int = Field(default=300, ge=5, le=3600)
    max_breadcrumbs: int = Field(default=20, ge=0, le=100)

    @model_validator(mode="after")
    def _urls(self) -> SentrySettings:
        self.api_url = validate_endpoint(self.api_url, allow_insecure_http=self.allow_insecure_http)
        return self


class TraceBackendSettings(_EndpointSettings):
    """Jaeger query API or Grafana Tempo HTTP API."""

    base_url: str
    auth_scheme: Literal["none", "bearer"] = "none"
    max_spans: int = Field(default=20_000, ge=1, le=200_000)

    @model_validator(mode="after")
    def _urls(self) -> TraceBackendSettings:
        self.base_url = validate_endpoint(self.base_url, allow_insecure_http=self.allow_insecure_http)
        return self


class OtlpFileSettings(StrictModel):
    """OTLP JSON import is file-based only (no live connector, FP-22)."""

    max_spans: int = Field(default=20_000, ge=1, le=200_000)


__all__ = [
    "GitHubSettings",
    "GitLabSettings",
    "JiraSettings",
    "LinearSettings",
    "OtlpFileSettings",
    "SentrySettings",
    "SlackSettings",
    "TraceBackendSettings",
    "validate_endpoint",
]
