# SPDX-License-Identifier: Apache-2.0
"""Outbound publication targets (FP-21, FP-22; moved from ``bugclone_integrations.publisher`` in 0.11).

``POST /projects/{id}/integrations/{provider}/publish`` (:class:`~bugclone_domain.models.api.IntegrationPublishRequest`)
names one of these targets; ``bugclone_integrations`` re-exports them. The wire form and the validation
rules are exactly those the integrations adapter enforced before the move.
"""

from __future__ import annotations

import re
from typing import Annotated, Literal
from urllib.parse import urlsplit, urlunsplit

from pydantic import Field, field_validator, model_validator

from bugclone_domain.models.common import StrictModel

GITHUB_REPO_RE = r"^[A-Za-z0-9_.\-]+/[A-Za-z0-9_.\-]+$"
GITLAB_PATH_RE = r"^[A-Za-z0-9_.\-]+(?:/[A-Za-z0-9_.\-]+){1,20}$"
JIRA_KEY_RE = re.compile(r"^[A-Z][A-Z0-9_]{0,30}-[1-9]\d{0,9}$")
LINEAR_ID_RE = re.compile(
    r"^(?:[A-Z][A-Z0-9]{0,9}-[1-9]\d{0,9}|[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12})$"
)


def is_plain_http_url(value: str) -> bool:
    """A plain ``http(s)`` URL: a host, no surrounding whitespace, credentials, query or fragment, already in
    its normalized form (``urlunsplit(urlsplit(value)) == value``)."""
    if value != value.strip() or "?" in value or "#" in value:
        return False
    try:
        parts = urlsplit(value)
    except ValueError:
        return False
    if parts.scheme not in ("http", "https") or not parts.hostname or "@" in parts.netloc:
        return False
    return urlunsplit(parts) == value


class IssueCommentTarget(StrictModel):
    """One BugClone comment (created or updated in place) on an issue / ticket."""

    kind: Literal["issue_comment"] = "issue_comment"
    provider: Literal["github", "gitlab", "jira", "linear"]
    container: str | None = Field(default=None, description="GitHub owner/repo or GitLab project path")
    item: str = Field(description="Issue number (GitHub), IID (GitLab), key (Jira) or identifier (Linear)")

    @model_validator(mode="after")
    def _check(self) -> IssueCommentTarget:
        if self.provider in ("github", "gitlab"):
            pattern = GITHUB_REPO_RE if self.provider == "github" else GITLAB_PATH_RE
            if not self.container or not re.match(pattern, self.container):
                raise ValueError(f"{self.provider} comment target needs a valid repository/project path")
            if not self.item.isdigit() or int(self.item) < 1:
                raise ValueError(f"{self.provider} issue number must be a positive integer")
        elif self.provider == "jira":
            if self.container is not None or not JIRA_KEY_RE.match(self.item):
                raise ValueError("jira comment target needs an issue key like ABC-123 and no container")
        elif self.container is not None or not LINEAR_ID_RE.match(self.item):
            raise ValueError("linear comment target needs an identifier like ENG-123 and no container")
        return self


class CheckRunTarget(StrictModel):
    """A GitHub check run on a commit."""

    kind: Literal["check_run"] = "check_run"
    provider: Literal["github"] = "github"
    repo: str = Field(pattern=GITHUB_REPO_RE)
    head_sha: str = Field(pattern=r"^[0-9a-f]{40}$")
    name: str = Field(default="BugClone", min_length=1, max_length=100)
    conclusion: Literal["success", "failure", "neutral", "action_required", "skipped"] = "neutral"
    details_url: str | None = Field(default=None, max_length=2048)

    @field_validator("details_url")
    @classmethod
    def _safe_details_url(cls, value: str | None) -> str | None:
        if value is None:
            return None
        if not is_plain_http_url(value):
            raise ValueError("details_url must be a plain http(s) URL without credentials, query or fragment")
        return value


class ChatMessageTarget(StrictModel):
    """A Slack message (channel id for ``chat.postMessage``; none means the incoming webhook)."""

    kind: Literal["chat_message"] = "chat_message"
    provider: Literal["slack"] = "slack"
    channel: str | None = Field(
        default=None,
        pattern=r"^[A-Z0-9]{6,20}$",
        description="Channel id for chat.postMessage; None = incoming webhook",
    )


#: The targets a run report can be published to (pull requests come only from fix proposals).
PublishableTarget = Annotated[IssueCommentTarget | CheckRunTarget | ChatMessageTarget, Field(discriminator="kind")]
