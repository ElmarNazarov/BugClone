"""Approval-gated, redacted outbound publishing (spec §9.4, §12.1, FR-42, FP-17, FP-21, FP-22).

Flow::

    preview = publisher.prepare(project_id=..., target=..., document=report_doc, idempotency_key=...)
    # API stores preview, creates an approval request with preview.approval_scope(); a human reviews
    # the sanitized preview.payload and approves the exact spec_hash.
    receipt = await publisher.publish(preview, approval=approval, client=github_client)

Guarantees:

* every text field is sanitized by the injected :class:`Redactor` in ``prepare``; ``publish``
  re-scans the exact payload and refuses anything that is not a redaction fixed point;
* the approval must be APPROVED, unexpired, of the right type (PUBLISH_ISSUE for comments,
  check runs and chat messages; CREATE_PULL_REQUEST for pull requests), bound to the same
  project/case/run, action, destination and the payload ``spec_hash``;
* single-use approvals are consumed exactly once; replays with the same idempotency key return the
  stored receipt without a second side effect;
* provider clients only send when handed a :class:`PublishAuthorization` minted by the Publisher.
"""

from __future__ import annotations

import asyncio
import hashlib
import hmac
import re
import secrets
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import UTC, datetime
from typing import Annotated, Any, Literal, Protocol, runtime_checkable

from pydantic import Field, field_validator, model_validator

from bugclone_domain.canonical import content_hash, sha256_hex
from bugclone_domain.enums import ApprovalType, ErrorCode
from bugclone_domain.models.approvals import ApprovalScope
from bugclone_domain.models.common import StrictModel
from bugclone_integrations.approvals import (
    ApprovalLedger,
    ApprovalLike,
    InMemoryApprovalLedger,
    is_single_use,
    validate_approval,
)
from bugclone_integrations.errors import (
    IntegrationAuthError,
    IntegrationConflictError,
    IntegrationNotFoundError,
    IntegrationPolicyError,
    IntegrationScopeError,
    IntegrationValidationError,
    PublishApprovalError,
    PublishBlockedError,
    RateLimitedError,
    UnsupportedOperationError,
)
from bugclone_integrations.models import DeliveryResult
from bugclone_integrations.redaction import (
    HARD_SECRET_KINDS,
    DefaultRedactor,
    RedactionFinding,
    Redactor,
    merge_findings,
)
from bugclone_integrations.rendering import (
    ReportDocument,
    render_adf,
    render_markdown,
    render_slack,
    safe_http_url,
    sanitize_document,
)

GITHUB_REPO_RE = r"^[A-Za-z0-9_.\-]+/[A-Za-z0-9_.\-]+$"
GITLAB_PATH_RE = r"^[A-Za-z0-9_.\-]+(?:/[A-Za-z0-9_.\-]+){1,20}$"
JIRA_KEY_RE = re.compile(r"^[A-Z][A-Z0-9_]{0,30}-[1-9]\d{0,9}$")
LINEAR_ID_RE = re.compile(
    r"^(?:[A-Z][A-Z0-9]{0,9}-[1-9]\d{0,9}|[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12})$"
)
_GIT_REF_RE = re.compile(
    r"^(?!-)(?!/)(?!.*\.\.)(?!.*//)(?!.*@\{)(?!.*/$)(?!.*\.lock$)(?!.*\.$)[A-Za-z0-9._/\-]{1,200}$"
)
DENIED_PATH_PREFIXES = (".git/", ".github/workflows/")
MAX_PR_FILES = 100
MAX_PR_FILE_BYTES = 1024 * 1024
MAX_PR_TOTAL_BYTES = 5 * 1024 * 1024


# ------------------------------------------------------------------------------------------ targets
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
        if safe_http_url(value) != value or "?" in value or "#" in value:
            raise ValueError("details_url must be a plain http(s) URL without credentials, query or fragment")
        return value


class ChatMessageTarget(StrictModel):
    kind: Literal["chat_message"] = "chat_message"
    provider: Literal["slack"] = "slack"
    channel: str | None = Field(
        default=None,
        pattern=r"^[A-Z0-9]{6,20}$",
        description="Channel id for chat.postMessage; None = incoming webhook",
    )


class PullRequestTarget(StrictModel):
    kind: Literal["pull_request"] = "pull_request"
    provider: Literal["github"] = "github"
    repo: str = Field(pattern=GITHUB_REPO_RE)
    base: str
    head_branch: str
    draft: Literal[True] = Field(default=True, description="Fix proposals are always opened as draft pull requests")

    @model_validator(mode="after")
    def _check(self) -> PullRequestTarget:
        for name in (self.base, self.head_branch):
            if not _GIT_REF_RE.match(name):
                raise ValueError("invalid git branch name")
        if self.base == self.head_branch:
            raise ValueError("head branch must differ from base branch")
        return self


PublishTarget = Annotated[
    IssueCommentTarget | CheckRunTarget | ChatMessageTarget | PullRequestTarget,
    Field(discriminator="kind"),
]

ACTION_BY_KIND: dict[str, str] = {
    "issue_comment": "publish_issue_comment",
    "check_run": "publish_check_run",
    "chat_message": "publish_chat_message",
    "pull_request": "create_pull_request",
}
APPROVAL_BY_KIND: dict[str, ApprovalType] = {
    "issue_comment": ApprovalType.PUBLISH_ISSUE,
    "check_run": ApprovalType.PUBLISH_ISSUE,
    "chat_message": ApprovalType.PUBLISH_ISSUE,
    "pull_request": ApprovalType.CREATE_PULL_REQUEST,
}

TargetLike = IssueCommentTarget | CheckRunTarget | ChatMessageTarget | PullRequestTarget


def destination_of(target: TargetLike) -> str:
    if isinstance(target, IssueCommentTarget):
        if target.container:
            return f"{target.provider}:{target.container}#{target.item}"
        return f"{target.provider}:{target.item}"
    if isinstance(target, CheckRunTarget):
        return f"github:{target.repo}@{target.head_sha}:check-run:{target.name}"
    if isinstance(target, ChatMessageTarget):
        return f"slack:{target.channel or 'incoming-webhook'}"
    return f"github:{target.repo}:pull:{target.base}<-{target.head_branch}"


def action_of(target: TargetLike) -> str:
    return ACTION_BY_KIND[target.kind]


# ------------------------------------------------------------------------------- PR proposals
class FileChange(StrictModel):
    path: str = Field(min_length=1, max_length=400)
    content: str | None = Field(default=None, description="New full file content; None deletes the file")
    mode: Literal["100644", "100755"] = "100644"

    @field_validator("path")
    @classmethod
    def _safe_path(cls, value: str) -> str:
        if "\\" in value or value.startswith("/") or "\x00" in value:
            raise ValueError("file path must be a relative POSIX path")
        segments = value.split("/")
        if any(seg in ("", ".", "..") for seg in segments):
            raise ValueError("file path must not contain empty, '.' or '..' segments")
        lowered = value.lower()
        if lowered == ".git" or lowered.startswith(DENIED_PATH_PREFIXES):
            raise ValueError("changes to .git/ or CI workflow definitions are not allowed in fix proposals")
        return value


class PullRequestProposal(StrictModel):
    """A reviewed fix proposal turned into a draft pull request (FP-17). Never merged by BugClone."""

    title: str = Field(min_length=1, max_length=250)
    body: ReportDocument
    commit_message: str = Field(default="Apply BugClone fix proposal", min_length=1, max_length=2000)
    files: list[FileChange] = Field(default_factory=list, max_length=MAX_PR_FILES)

    @model_validator(mode="after")
    def _limits(self) -> PullRequestProposal:
        paths = [f.path for f in self.files]
        if len(paths) != len(set(paths)):
            raise ValueError("duplicate file paths in proposal")
        total = 0
        for change in self.files:
            size = len((change.content or "").encode("utf-8"))
            if size > MAX_PR_FILE_BYTES:
                raise ValueError(f"file {change.path} exceeds {MAX_PR_FILE_BYTES} bytes")
            total += size
        if total > MAX_PR_TOTAL_BYTES:
            raise ValueError("proposal exceeds the total size limit")
        return self


# --------------------------------------------------------------------------------- payloads
class PublishPayload(StrictModel):
    """The exact, sanitized, rendered content that will be sent. Its hash is what humans approve."""

    target: PublishTarget
    format: Literal["markdown", "adf", "slack", "check_run", "pull_request"]
    body: dict[str, Any]
    marker: str = Field(pattern=r"^[0-9a-f]{24}$")


def payload_hash(payload: PublishPayload) -> str:
    target = payload.target
    return content_hash(
        {
            "destination": destination_of(target),
            "action": action_of(target),
            "payload": payload.model_dump(mode="json"),
        }
    )


class PublishPreview(StrictModel):
    project_id: str
    case_id: str | None = None
    run_id: str | None = None
    idempotency_key: str = Field(min_length=1, max_length=200)
    destination: str
    action: str
    approval_type: ApprovalType
    payload: PublishPayload
    spec_hash: str
    redactions: list[RedactionFinding] = Field(default_factory=list)
    materials: list[str] = Field(default_factory=list)

    def approval_scope(self) -> ApprovalScope:
        """The scope to put in the approval request a human reviews."""
        effects = {
            "issue_comment": f"Create or update one sanitized BugClone comment on {self.destination}",
            "check_run": f"Create one BugClone check run on {self.destination}",
            "chat_message": f"Post one sanitized BugClone status message to {self.destination}",
            "pull_request": f"Create a draft pull request {self.destination} (never merged by BugClone)",
        }
        return ApprovalScope(
            approval_type=self.approval_type,
            project_id=self.project_id,
            case_id=self.case_id,
            run_id=self.run_id,
            spec_hash=self.spec_hash,
            action=self.action,
            materials=list(self.materials),
            destinations=[self.destination],
            expected_effect=effects[self.payload.target.kind],
        )


class PublishReceipt(StrictModel):
    provider: str
    kind: str
    destination: str
    external_id: str
    url: str | None = None
    operation: Literal["created", "updated"]
    spec_hash: str
    approval_id: str
    idempotency_key: str
    marker: str
    published_at: datetime
    replayed: bool = False
    redactions: list[RedactionFinding] = Field(default_factory=list)


# ---------------------------------------------------------------------------- authorization
_AUTH_KEY = secrets.token_bytes(32)


@dataclass(frozen=True)
class PublishAuthorization:
    """Proof that the Publisher validated an approval for exactly this payload."""

    spec_hash: str
    approval_id: str
    _tag: str = field(repr=False)

    @classmethod
    def _mint(cls, spec_hash: str, approval_id: str) -> PublishAuthorization:
        tag = hmac.new(_AUTH_KEY, f"{spec_hash}|{approval_id}".encode(), hashlib.sha256).hexdigest()
        return cls(spec_hash=spec_hash, approval_id=approval_id, _tag=tag)

    def covers(self, payload: PublishPayload) -> bool:
        expected = hmac.new(_AUTH_KEY, f"{self.spec_hash}|{self.approval_id}".encode(), hashlib.sha256).hexdigest()
        return hmac.compare_digest(expected, self._tag) and hmac.compare_digest(payload_hash(payload), self.spec_hash)


def require_authorization(provider: str, payload: PublishPayload, authorization: object) -> None:
    """Called by provider clients before any outbound write."""
    if not isinstance(authorization, PublishAuthorization) or not authorization.covers(payload):
        raise PublishApprovalError(
            "outbound publish attempted without a Publisher authorization for this exact payload",
            provider=provider,
            operation="deliver",
            code=ErrorCode.APPROVAL_REQUIRED,
        )


@runtime_checkable
class PublishingClient(Protocol):
    provider: str

    async def deliver(
        self,
        payload: PublishPayload,
        authorization: PublishAuthorization,
        *,
        previous_external_id: str | None = None,
    ) -> DeliveryResult: ...


@runtime_checkable
class PublishReceiptStore(Protocol):
    async def get(self, destination: str, idempotency_key: str) -> PublishReceipt | None: ...

    async def find_by_marker(self, destination: str, marker: str) -> PublishReceipt | None: ...

    async def put(self, receipt: PublishReceipt) -> None: ...


class InMemoryPublishReceiptStore:
    def __init__(self) -> None:
        self._by_key: dict[tuple[str, str], PublishReceipt] = {}
        self._by_marker: dict[tuple[str, str], PublishReceipt] = {}
        self._lock = asyncio.Lock()

    async def get(self, destination: str, idempotency_key: str) -> PublishReceipt | None:
        return self._by_key.get((destination, idempotency_key))

    async def find_by_marker(self, destination: str, marker: str) -> PublishReceipt | None:
        return self._by_marker.get((destination, marker))

    async def put(self, receipt: PublishReceipt) -> None:
        async with self._lock:
            self._by_key[(receipt.destination, receipt.idempotency_key)] = receipt
            self._by_marker[(receipt.destination, receipt.marker)] = receipt


# ---------------------------------------------------------------------------------- publisher
_NOT_APPLIED_ERRORS = (
    IntegrationAuthError,
    IntegrationScopeError,
    IntegrationNotFoundError,
    IntegrationValidationError,
    IntegrationPolicyError,
    IntegrationConflictError,
    RateLimitedError,
    UnsupportedOperationError,
    PublishApprovalError,
)


def _iter_strings(value: Any) -> list[str]:
    out: list[str] = []
    stack = [value]
    while stack:
        node = stack.pop()
        if isinstance(node, str):
            out.append(node)
        elif isinstance(node, dict):
            stack.extend(node.values())
        elif isinstance(node, list | tuple):
            stack.extend(node)
    return out


class Publisher:
    """The only supported path for outbound writes to external systems."""

    def __init__(
        self,
        *,
        redactor: Redactor | None = None,
        ledger: ApprovalLedger | None = None,
        receipts: PublishReceiptStore | None = None,
        clock: Callable[[], datetime] | None = None,
    ) -> None:
        self._redactor = redactor or DefaultRedactor()
        self._ledger = ledger or InMemoryApprovalLedger()
        self._receipts = receipts or InMemoryPublishReceiptStore()
        self._clock = clock or (lambda: datetime.now(UTC))

    # ------------------------------------------------------------------ prepare
    def prepare(
        self,
        *,
        project_id: str,
        target: TargetLike,
        idempotency_key: str,
        document: ReportDocument | None = None,
        proposal: PullRequestProposal | None = None,
        case_id: str | None = None,
        run_id: str | None = None,
    ) -> PublishPreview:
        provider = target.provider
        if isinstance(target, PullRequestTarget):
            if proposal is None:
                raise IntegrationValidationError(
                    "a pull request target needs a PullRequestProposal", provider=provider, operation="prepare"
                )
        elif document is None:
            raise IntegrationValidationError("a report document is required", provider=provider, operation="prepare")
        destination = destination_of(target)
        anchor = case_id or run_id or idempotency_key
        marker = sha256_hex(f"{project_id}|{anchor}|{destination}")[:24]

        if isinstance(target, PullRequestTarget):
            assert proposal is not None
            body, findings, materials = self._render_pull_request(target, proposal, marker)
            fmt: Literal["markdown", "adf", "slack", "check_run", "pull_request"] = "pull_request"
        else:
            assert document is not None
            clean, findings, reasons = sanitize_document(document, self._redactor)
            if reasons:
                raise PublishBlockedError(
                    "report content was blocked by the redaction gate: " + "; ".join(reasons),
                    provider=provider,
                    operation="prepare",
                    details={"finding_kinds": sorted({f.kind for f in findings})},
                )
            materials = []
            body, fmt = self._render(target, clean, marker)

        payload = PublishPayload(target=target, format=fmt, body=body, marker=marker)
        self._assert_sanitized(payload)
        return PublishPreview(
            project_id=project_id,
            case_id=case_id,
            run_id=run_id,
            idempotency_key=idempotency_key,
            destination=destination,
            action=action_of(target),
            approval_type=APPROVAL_BY_KIND[target.kind],
            payload=payload,
            spec_hash=payload_hash(payload),
            redactions=findings,
            materials=materials,
        )

    def _render(
        self, target: TargetLike, doc: ReportDocument, marker: str
    ) -> tuple[dict[str, Any], Literal["markdown", "adf", "slack", "check_run", "pull_request"]]:
        if isinstance(target, IssueCommentTarget):
            if target.provider == "jira":
                return {"adf": render_adf(doc)}, "adf"
            if target.provider == "linear":
                text = render_markdown(
                    doc, marker=marker, marker_style="footer", escape_style="plain", max_chars=50_000
                )
                return {"markdown": text}, "markdown"
            return {"markdown": render_markdown(doc, marker=marker, max_chars=65_000)}, "markdown"
        if isinstance(target, CheckRunTarget):
            summary = render_markdown(doc, marker=None, max_chars=65_000)
            body: dict[str, Any] = {"title": doc.title[:255], "summary": summary}
            return body, "check_run"
        text, blocks = render_slack(doc)
        return {"text": text, "blocks": blocks}, "slack"

    def _render_pull_request(
        self, target: PullRequestTarget, proposal: PullRequestProposal, marker: str
    ) -> tuple[dict[str, Any], list[RedactionFinding], list[str]]:
        clean_body, findings, reasons = sanitize_document(proposal.body, self._redactor)
        title = self._redactor.redact(proposal.title)
        message = self._redactor.redact(proposal.commit_message)
        findings = merge_findings(findings, title.findings, message.findings)
        reasons = sorted(set(reasons) | set(title.block_reasons) | set(message.block_reasons))
        if reasons:
            raise PublishBlockedError(
                "pull request text was blocked by the redaction gate: " + "; ".join(reasons),
                provider=target.provider,
                operation="prepare",
            )
        files: list[dict[str, Any]] = []
        for change in proposal.files:
            if change.content is not None:
                scan = self._redactor.redact(change.content)
                hard = sorted(scan.kinds & HARD_SECRET_KINDS)
                if scan.blocked or hard:
                    raise PublishBlockedError(
                        "fix proposal file content contains secret material and was not published",
                        provider=target.provider,
                        operation="prepare",
                        details={"path": change.path, "finding_kinds": hard or sorted(scan.kinds)},
                    )
            files.append(
                {
                    "path": change.path,
                    "mode": change.mode,
                    "content": change.content,
                    "sha256": sha256_hex(change.content) if change.content is not None else None,
                }
            )
        body = {
            "title": title.text[:250] or "BugClone fix proposal",
            "body": render_markdown(clean_body, marker=marker, max_chars=65_000),
            "commit_message": message.text or "Apply BugClone fix proposal",
            "files": files,
        }
        materials = [f"file:{f['path']}" for f in files]
        return body, findings, materials

    def _assert_sanitized(self, payload: PublishPayload) -> None:
        """The payload text must be a fixed point of the redactor (file contents: no hard secrets)."""
        provider = payload.target.provider
        file_contents: list[str] = []
        texts: list[str]
        if payload.format == "pull_request":
            body = dict(payload.body)
            file_contents = [f.get("content") for f in body.pop("files", []) if isinstance(f.get("content"), str)]
            texts = _iter_strings(body)
        else:
            texts = _iter_strings(payload.body)
        for text in texts:
            result = self._redactor.redact(text)
            if result.blocked or result.text != text:
                raise PublishBlockedError(
                    "payload contains unsanitized content",
                    provider=provider,
                    operation="sanitize_check",
                    details={"finding_kinds": sorted(result.kinds)},
                )
        for content in file_contents:
            result = self._redactor.redact(content)
            if result.blocked or result.kinds & HARD_SECRET_KINDS:
                raise PublishBlockedError(
                    "fix proposal file content contains secret material",
                    provider=provider,
                    operation="sanitize_check",
                    details={"finding_kinds": sorted(result.kinds & HARD_SECRET_KINDS)},
                )

    # ------------------------------------------------------------------ publish
    async def publish(
        self,
        preview: PublishPreview,
        *,
        approval: ApprovalLike | None,
        client: PublishingClient,
    ) -> PublishReceipt:
        target = preview.payload.target
        provider = target.provider
        destination = destination_of(target)
        action = action_of(target)
        spec_hash = payload_hash(preview.payload)
        if spec_hash != preview.spec_hash or destination != preview.destination or action != preview.action:
            raise PublishApprovalError(
                "publish payload changed after preview; prepare and approve it again",
                provider=provider,
                operation="publish",
                code=ErrorCode.APPROVAL_SCOPE_MISMATCH,
            )
        if APPROVAL_BY_KIND[target.kind] != preview.approval_type:
            raise PublishApprovalError(
                "preview approval type does not match the target",
                provider=provider,
                operation="publish",
                code=ErrorCode.APPROVAL_SCOPE_MISMATCH,
            )
        self._assert_sanitized(preview.payload)
        if getattr(client, "provider", None) != provider:
            raise IntegrationPolicyError(
                "publishing client does not match the target provider", provider=provider, operation="publish"
            )

        existing = await self._receipts.get(destination, preview.idempotency_key)
        if existing is not None:
            if existing.spec_hash != spec_hash:
                raise IntegrationConflictError(
                    "idempotency key was already used for different content",
                    provider=provider,
                    operation="publish",
                    code=ErrorCode.IDEMPOTENCY_CONFLICT,
                )
            return existing.model_copy(update={"replayed": True})

        validate_approval(
            approval,
            provider=provider,
            required_type=preview.approval_type,
            project_id=preview.project_id,
            action=action,
            destination=destination,
            spec_hash=spec_hash,
            case_id=preview.case_id,
            run_id=preview.run_id,
            now=self._clock(),
        )
        assert approval is not None
        single_use = is_single_use(approval)
        if single_use and not await self._ledger.consume(approval.id, approval.scope_hash):
            raise PublishApprovalError(
                "approval was already consumed; request a new review",
                provider=provider,
                operation="publish",
                code=ErrorCode.APPROVAL_EXPIRED,
                details={"approval_id": approval.id},
            )
        previous = await self._receipts.find_by_marker(destination, preview.payload.marker)
        authorization = PublishAuthorization._mint(spec_hash, approval.id)
        try:
            result = await client.deliver(
                preview.payload,
                authorization,
                previous_external_id=previous.external_id if previous is not None else None,
            )
        except _NOT_APPLIED_ERRORS:
            if single_use:
                await self._ledger.release(approval.id)
            raise
        receipt = PublishReceipt(
            provider=provider,
            kind=target.kind,
            destination=destination,
            external_id=result.external_id,
            url=result.url,
            operation=result.operation,
            spec_hash=spec_hash,
            approval_id=approval.id,
            idempotency_key=preview.idempotency_key,
            marker=preview.payload.marker,
            published_at=self._clock(),
            redactions=preview.redactions,
        )
        await self._receipts.put(receipt)
        return receipt


def check_conclusion(
    verdict: str | None, fix_verdict: str | None, *, expect: Literal["defect", "fix"]
) -> Literal["success", "failure", "neutral"]:
    """Map BugClone verdicts onto a GitHub check-run conclusion for the chosen CI expectation."""
    if expect == "fix":
        if fix_verdict == "VERIFIED_ON_PATCH":
            return "success"
        if fix_verdict == "REGRESSION_FOUND":
            return "failure"
        return "neutral"
    if verdict == "VERIFIED_REPRODUCTION":
        return "success"
    if verdict == "NO_REPRODUCTION":
        return "failure"
    return "neutral"


__all__ = [
    "ACTION_BY_KIND",
    "APPROVAL_BY_KIND",
    "ChatMessageTarget",
    "CheckRunTarget",
    "FileChange",
    "InMemoryPublishReceiptStore",
    "IssueCommentTarget",
    "PublishAuthorization",
    "PublishPayload",
    "PublishPreview",
    "PublishReceipt",
    "PublishReceiptStore",
    "PublishTarget",
    "Publisher",
    "PublishingClient",
    "PullRequestProposal",
    "PullRequestTarget",
    "action_of",
    "check_conclusion",
    "destination_of",
    "payload_hash",
    "require_authorization",
]
