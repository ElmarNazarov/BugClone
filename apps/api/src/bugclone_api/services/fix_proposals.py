"""Fix proposals (FP-17): review-only patch suggestions for a reproduced case.

The API queues ``fix_proposal.generate``; the generator (orchestrator side) reports back with
:func:`record_result`, which stores the unified diff and the proposed file contents as derived artifacts.
Nothing is ever applied automatically: a draft pull request is only opened through an approval-gated
``CREATE_PULL_REQUEST`` publication (:func:`request_pull_request`)."""

from __future__ import annotations

import json
from typing import Any, Literal, cast

from pydantic import Field, model_validator
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from bugclone_api.db.models import Artifact, Case, FixProposal, Project, Run
from bugclone_api.errors import IdempotencyConflictError
from bugclone_api.ports import Ports
from bugclone_api.services import artifacts, integrations, outbox
from bugclone_api.services._common import sanitize_text, utcnow
from bugclone_domain.canonical import content_hash
from bugclone_domain.enums import ArtifactRole, DataClassification, RunStatus
from bugclone_domain.errors import ConflictError, NotFoundError, ValidationFailedError
from bugclone_domain.ids import new_id
from bugclone_domain.models.api import FixProposalCreate
from bugclone_domain.models.common import LenientModel, StrictModel
from bugclone_integrations import FileChange, PullRequestProposal, PullRequestTarget, report_document_from_text

GENERATE_EVENT = "fix_proposal.generate"
PENDING = "PENDING"
PROPOSED = "PROPOSED"
NEEDS_INPUT = "NEEDS_INPUT"
REJECTED = "REJECTED"
FAILED = "FAILED"
FINAL = frozenset({PROPOSED, NEEDS_INPUT, REJECTED, FAILED})
MAX_DIFF_BYTES = 2 * 1024 * 1024
MAX_RATIONALE_CHARS = 20_000

FixProposalStatus = Literal["PENDING", "PROPOSED", "NEEDS_INPUT", "REJECTED", "FAILED"]


class FixProposalRecordOut(LenientModel):
    """``FixProposalOut`` plus the queue states PENDING / FAILED (contract gap: the shared DTO lacks them)."""

    id: str
    case_id: str
    run_id: str
    status: FixProposalStatus
    diff_artifact_id: str | None = None
    files_artifact_id: str | None = None
    rationale: str = ""
    evidence_refs: list[str] = Field(default_factory=list)
    requires_approval_for_pr: bool = True
    max_context_files: int = 5
    created_at: Any = None
    finished_at: Any = None


class FixProposalResult(StrictModel):
    """What the generator reports (worker side)."""

    status: Literal["PROPOSED", "NEEDS_INPUT", "FAILED"]
    diff: str | None = Field(default=None, description="Unified diff (review artifact)")
    files: list[FileChange] = Field(default_factory=list, description="Proposed full file contents")
    rationale: str = Field(default="", max_length=MAX_RATIONALE_CHARS)
    evidence_refs: list[str] = Field(default_factory=list, max_length=200)


class PullRequestCreate(StrictModel):
    """``POST /fix-proposals/{id}/pull-request`` (contract gap: no shared DTO)."""

    repo: str
    base: str
    head_branch: str
    title: str | None = Field(default=None, max_length=250)
    idempotency_key: str = Field(min_length=1, max_length=200)

    @model_validator(mode="after")
    def _valid_target(self) -> PullRequestCreate:
        PullRequestTarget(repo=self.repo, base=self.base, head_branch=self.head_branch)
        return self

    def target(self) -> PullRequestTarget:
        return PullRequestTarget(repo=self.repo, base=self.base, head_branch=self.head_branch)


def record_out(row: FixProposal) -> FixProposalRecordOut:
    params = row.parameters or {}
    return FixProposalRecordOut(
        id=row.id,
        case_id=row.case_id,
        run_id=row.run_id,
        status=cast(FixProposalStatus, row.status),
        diff_artifact_id=row.diff_artifact_id,
        files_artifact_id=params.get("files_artifact_id"),
        rationale=row.rationale,
        evidence_refs=list(row.evidence_refs or []),
        requires_approval_for_pr=row.requires_approval_for_pr,
        max_context_files=int(params.get("max_context_files", 5)),
        created_at=row.created_at,
        finished_at=row.finished_at,
    )


async def create(
    session: AsyncSession, *, project: Project, case: Case, created_by: str, request: FixProposalCreate
) -> tuple[FixProposal, bool]:
    req_hash = content_hash({"case_id": case.id, **request.model_dump(mode="json", exclude={"idempotency_key"})})
    existing = (
        await session.execute(
            select(FixProposal).where(
                FixProposal.project_id == project.id, FixProposal.idempotency_key == request.idempotency_key
            )
        )
    ).scalar_one_or_none()
    if existing is not None:
        if existing.request_hash == req_hash:
            return existing, False
        raise IdempotencyConflictError(
            "idempotency key was already used for a different fix proposal", details={"fix_proposal_id": existing.id}
        )
    run = await session.get(Run, request.run_id)
    if run is None or run.case_id != case.id:
        raise NotFoundError("run not found")
    if run.status != RunStatus.COMPLETED:
        raise ConflictError("fix proposals need a completed run of the case", details={"status": run.status.value})
    proposal = FixProposal(
        id=new_id(),
        project_id=project.id,
        case_id=case.id,
        run_id=run.id,
        status=PENDING,
        rationale="",
        evidence_refs=[],
        requires_approval_for_pr=True,
        idempotency_key=request.idempotency_key,
        request_hash=req_hash,
        parameters={"max_context_files": request.max_context_files},
        created_by=created_by,
    )
    session.add(proposal)
    await session.flush()
    await outbox.add(
        session,
        event_type=GENERATE_EVENT,
        aggregate_type="fix_proposal",
        aggregate_id=proposal.id,
        project_id=project.id,
        payload={
            "fix_proposal_id": proposal.id,
            "project_id": project.id,
            "case_id": case.id,
            "run_id": run.id,
            "max_context_files": request.max_context_files,
        },
    )
    return proposal, True


async def get(session: AsyncSession, proposal_id: str) -> FixProposal:
    row = await session.get(FixProposal, proposal_id)
    if row is None:
        raise NotFoundError("fix proposal not found")
    return row


async def reject(session: AsyncSession, row: FixProposal) -> FixProposal:
    if row.status not in (PROPOSED, NEEDS_INPUT):
        raise ConflictError("only a proposed fix can be rejected", details={"status": row.status})
    row.status = REJECTED
    row.finished_at = row.finished_at or utcnow()
    await session.flush()
    return row


async def record_result(
    session: AsyncSession, *, ports: Ports, proposal_id: str, result: FixProposalResult, created_by: str
) -> FixProposal:
    """Worker: store the generated proposal (idempotent: a finished proposal is returned unchanged)."""
    row = await get(session, proposal_id)
    if row.status != PENDING:
        return row
    if result.status == PROPOSED and not (result.diff and result.diff.strip()):
        raise ValidationFailedError("a PROPOSED fix needs a non-empty diff")
    if result.diff is not None and len(result.diff.encode("utf-8")) > MAX_DIFF_BYTES:
        raise ValidationFailedError("diff is too large", details={"max_bytes": MAX_DIFF_BYTES})
    params = dict(row.parameters or {})
    if result.diff and result.diff.strip():
        diff = await artifacts.store_internal(
            session,
            ports=ports,
            project_id=row.project_id,
            data=result.diff.encode("utf-8"),
            media_type="text/x-diff",
            classification=DataClassification.PROJECT_RESTRICTED,
            role=ArtifactRole.PATCH,
            created_by=created_by,
            original_name=f"fix-proposal-{row.id}.diff",
        )
        row.diff_artifact_id = diff.id
    if result.files:
        files = await artifacts.store_internal(
            session,
            ports=ports,
            project_id=row.project_id,
            data=json.dumps(
                [f.model_dump(mode="json") for f in result.files], sort_keys=True, ensure_ascii=False
            ).encode("utf-8"),
            media_type="application/json",
            classification=DataClassification.PROJECT_RESTRICTED,
            role=ArtifactRole.PATCH,
            created_by=created_by,
            original_name=f"fix-proposal-{row.id}.files.json",
        )
        params["files_artifact_id"] = files.id
    row.parameters = params
    row.status = result.status
    row.rationale = sanitize_text(result.rationale, max_len=MAX_RATIONALE_CHARS)
    row.evidence_refs = [str(ref)[:300] for ref in result.evidence_refs]
    row.finished_at = utcnow()
    await session.flush()
    return row


async def request_pull_request(
    session: AsyncSession,
    *,
    ports: Ports,
    row: FixProposal,
    body: PullRequestCreate,
    requested_by: str,
    ttl_seconds: int,
) -> integrations.PublicationRequest:
    """Turn a PROPOSED fix into a pending ``CREATE_PULL_REQUEST`` approval (draft PR, never merged)."""
    if row.status != PROPOSED:
        raise ConflictError("only a PROPOSED fix can become a pull request", details={"status": row.status})
    files_artifact_id = (row.parameters or {}).get("files_artifact_id")
    if not files_artifact_id:
        raise ConflictError("the proposal has no file contents to open a pull request with")
    files_artifact = await session.get(Artifact, files_artifact_id)
    if files_artifact is None or files_artifact.project_id != row.project_id:
        raise NotFoundError("fix proposal files not found")
    raw = await artifacts.require_store(ports).read_bytes(artifacts.to_ref(files_artifact))
    try:
        files = [FileChange.model_validate(item) for item in json.loads(raw.decode("utf-8"))]
    except (ValueError, TypeError) as exc:
        raise ValidationFailedError("stored fix proposal files are unreadable") from exc
    target = body.target()
    paragraphs = [row.rationale or "BugClone fix proposal.", f"Fix proposal {row.id} for case {row.case_id}."]
    proposal = PullRequestProposal(
        title=body.title or f"BugClone fix proposal for case {row.case_id}",
        body=report_document_from_text("BugClone fix proposal", *paragraphs),
        files=files,
    )
    return await integrations.request_publication(
        session,
        project_id=row.project_id,
        requested_by=requested_by,
        target=target,
        idempotency_key=body.idempotency_key,
        ttl_seconds=ttl_seconds,
        proposal=proposal,
        case_id=row.case_id,
        run_id=row.run_id,
        subject_ref=f"fix_proposal:{row.id}",
    )
