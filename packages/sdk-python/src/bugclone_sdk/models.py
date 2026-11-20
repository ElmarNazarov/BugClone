"""Client-side models for REST shapes that ``bugclone_domain.models.api`` does not publish yet.

These mirror what the API actually serves (``apps/api`` routers) and are deliberately tolerant:
responses are ``LenientModel`` (unknown fields ignored, open strings where the API may add states),
requests are ``StrictModel`` and the server validates them again. Each one is listed under
"Contract gaps" in the package README and should be replaced by the shared DTO once the domain
publishes it.
"""

from __future__ import annotations

from collections.abc import Iterable, Sequence
from datetime import datetime
from typing import Annotated, Any, Literal, Protocol, TypeVar

from pydantic import Field

from bugclone_domain.models.api import AdapterOut, FixProposalOut
from bugclone_domain.models.capsule import CapsuleManifest
from bugclone_domain.models.common import LenientModel, StrictModel
from bugclone_domain.models.platform import CapabilityReport

T_co = TypeVar("T_co", covariant=True)

#: Fix proposal states served by ``/fix-proposals`` (``PENDING`` while queued, ``FAILED`` when the
#: generator failed). Kept open: the API may add states, and the domain DTO lacks the queue states.
FIX_PROPOSAL_STATUSES = ("PENDING", "PROPOSED", "NEEDS_INPUT", "REJECTED", "FAILED")
FIX_PROPOSAL_FINAL = frozenset({"PROPOSED", "NEEDS_INPUT", "REJECTED", "FAILED"})


class PageLike(Protocol[T_co]):
    """Anything with ``items`` and ``next_cursor``: ``Page[T]`` or :class:`ListPage`."""

    @property
    def items(self) -> Sequence[T_co]: ...

    @property
    def next_cursor(self) -> str | None: ...


class ListPage[T](list[T]):
    """A plain ``list`` of one page that also carries the server's ``next_cursor``.

    Used by list methods that historically returned ``list[T]`` (members, tokens, case artifacts, case
    approvals, run events) now that the API pages them: existing callers keep iterating a list, new
    callers read ``next_cursor`` or hand the method to ``paginate``.
    """

    def __init__(self, items: Iterable[T] = (), next_cursor: str | None = None) -> None:
        super().__init__(items)
        self.next_cursor: str | None = next_cursor

    @property
    def items(self) -> list[T]:
        return list(self)

    def __repr__(self) -> str:
        return f"ListPage({list.__repr__(self)}, next_cursor={self.next_cursor!r})"


class CapsuleManifestOut(LenientModel):
    """``GET /capsules/{id}/manifest``: the manifest (paths, hashes, verdict, privacy gate) and its hash."""

    manifest_hash: str | None = None
    manifest: CapsuleManifest


class FixProposalRecord(FixProposalOut):
    """``/fix-proposals`` responses: the shared ``FixProposalOut`` plus the queue fields the API serves.

    ``status`` is an open string (``PENDING``, ``PROPOSED``, ``NEEDS_INPUT``, ``REJECTED``, ``FAILED``): the
    domain literal lacks the queue states, and a strict literal would make every queued proposal undecodable.
    """

    status: str  # type: ignore[assignment]
    files_artifact_id: str | None = None
    max_context_files: int = 5
    created_at: datetime | None = None
    finished_at: datetime | None = None

    @property
    def is_final(self) -> bool:
        return self.status in FIX_PROPOSAL_FINAL


class PullRequestCreate(StrictModel):
    """``POST /fix-proposals/{id}/pull-request``: a draft PR target (opened only after a human approval)."""

    repo: str = Field(min_length=3, max_length=200, description="GitHub owner/repo")
    base: str = Field(min_length=1, max_length=250)
    head_branch: str = Field(min_length=1, max_length=250)
    title: str | None = Field(default=None, max_length=250)
    idempotency_key: str = Field(min_length=1, max_length=200)


class IssueCommentTarget(StrictModel):
    """One BugClone comment on an issue or ticket (GitHub, GitLab, Jira, Linear)."""

    kind: Literal["issue_comment"] = "issue_comment"
    provider: Literal["github", "gitlab", "jira", "linear"]
    container: str | None = Field(default=None, description="GitHub owner/repo or GitLab project path")
    item: str = Field(min_length=1, description="Issue number, IID, key or identifier")


class CheckRunTarget(StrictModel):
    """A GitHub check run on a commit."""

    kind: Literal["check_run"] = "check_run"
    provider: Literal["github"] = "github"
    repo: str
    head_sha: str = Field(pattern=r"^[0-9a-f]{40}$")
    name: str = Field(default="BugClone", min_length=1, max_length=100)
    conclusion: Literal["success", "failure", "neutral", "action_required", "skipped"] = "neutral"
    details_url: str | None = Field(default=None, max_length=2048)


class ChatMessageTarget(StrictModel):
    """A Slack message (channel id for ``chat.postMessage``; none means the incoming webhook)."""

    kind: Literal["chat_message"] = "chat_message"
    provider: Literal["slack"] = "slack"
    channel: str | None = Field(default=None, pattern=r"^[A-Z0-9]{6,20}$")


PublishTarget = Annotated[IssueCommentTarget | CheckRunTarget | ChatMessageTarget, Field(discriminator="kind")]


class IntegrationPublishRequest(StrictModel):
    """``POST /projects/{id}/integrations/{provider}/publish``: publish a terminal run's sanitized report."""

    run_id: str
    target: PublishTarget
    capsule_id: str | None = None
    idempotency_key: str = Field(min_length=1, max_length=200)


class PublicationOut(LenientModel):
    """An outbound publication (report comment, check run, chat message or draft PR) and its state."""

    id: str
    project_id: str
    provider: str
    kind: str
    destination: str
    status: str
    approval_id: str | None = None
    spec_hash: str
    case_id: str | None = None
    run_id: str | None = None
    subject_ref: str | None = None
    receipt: dict[str, Any] | None = None
    error: str | None = None
    created_at: datetime
    published_at: datetime | None = None


class AdapterValidationOut(AdapterOut):
    """``POST /adapters/validate``: ``AdapterOut`` plus the trust evidence and a pending ``approval_id``.

    ``approval_id`` is set (HTTP 202) when an allow-listed but unpinned adapter needs an ``INSTALL_ADAPTER``
    approval for the project; a human decides it.
    """

    distribution: str | None = None
    distribution_version: str | None = None
    trust_verdict: str | None = None
    trust_reason: str | None = None
    approval_id: str | None = None
    problems: list[str] = Field(default_factory=list)
    reports: list[CapabilityReport] = Field(default_factory=list)


__all__ = [
    "FIX_PROPOSAL_FINAL",
    "FIX_PROPOSAL_STATUSES",
    "AdapterValidationOut",
    "CapsuleManifestOut",
    "ChatMessageTarget",
    "CheckRunTarget",
    "FixProposalRecord",
    "IntegrationPublishRequest",
    "IssueCommentTarget",
    "ListPage",
    "PageLike",
    "PublicationOut",
    "PublishTarget",
    "PullRequestCreate",
]
