# SPDX-License-Identifier: Apache-2.0
"""Local integration DTOs (normalized across providers).

Shared contracts (``CaseCreate``, ``IntegrationConfig``, ``IntegrationOut``, ``Observation``,
``ApprovalScope``) come from :mod:`bugclone_domain`; the models below have no shared equivalent yet
and are listed under "Contract gaps" in the package README.
"""

from __future__ import annotations

from datetime import datetime
from typing import Literal

from pydantic import Field

from bugclone_domain.models.api import CaseCreate
from bugclone_domain.models.common import StrictModel
from bugclone_integrations.redaction import RedactionFinding

EvidenceKind = Literal[
    "attachment",
    "commit",
    "branch",
    "pull_request",
    "issue",
    "trace",
    "sentry_event",
    "external_link",
]


class EvidenceLink(StrictModel):
    """A pointer to evidence found in an external issue. Nothing is downloaded on import.

    ``fetchable`` is true only for attachments hosted by the provider itself; arbitrary URLs found
    in issue text are recorded for humans but never fetched (spec §12.1, TH-04).
    """

    kind: EvidenceKind
    label: str = Field(default="", max_length=300)
    url: str | None = Field(default=None, max_length=2048, description="Sanitized: no user-info, query or fragment")
    host: str | None = None
    ref: str | None = Field(default=None, max_length=255, description="Commit SHA, branch, PR number, trace id ...")
    media_type: str | None = None
    size_bytes: int | None = Field(default=None, ge=0)
    provider_attachment_id: str | None = None
    fetchable: bool = False
    downloaded: bool = False
    download_requires_approval: bool = True


class ImportedComment(StrictModel):
    external_id: str
    body_sanitized: str = Field(max_length=20_000)
    created_at: datetime | None = None


class ExternalIssue(StrictModel):
    """Sanitized, provider-neutral view of an external issue / ticket / Sentry issue."""

    provider: str
    external_id: str
    key: str = Field(description="Human key, e.g. acme/shop#42, group/app#7, ENG-12")
    url: str | None = None
    title_sanitized: str = Field(max_length=1000)
    body_sanitized: str = Field(default="", max_length=200_000)
    state: str | None = None
    labels: list[str] = Field(default_factory=list)
    created_at: datetime | None = None
    updated_at: datetime | None = None
    is_pull_request: bool = False
    comments: list[ImportedComment] = Field(default_factory=list)
    evidence: list[EvidenceLink] = Field(default_factory=list)
    redactions: list[RedactionFinding] = Field(default_factory=list)
    repository: str | None = Field(default=None, description="Repository / project path when applicable")


class ImportProvenance(StrictModel):
    provider: str
    external_id: str
    key: str
    url: str | None = None
    imported_at: datetime
    content_hash: str = Field(description="sha256: of the sanitized import, for change detection")


class SourceHint(StrictModel):
    """Repository and commit references mentioned in an issue (never fetched automatically)."""

    provider: str
    repository: str | None = None
    commits: list[str] = Field(default_factory=list)
    branches: list[str] = Field(default_factory=list)


class CaseDraft(StrictModel):
    """Result of an issue import: a ``CaseCreate`` draft plus evidence links and provenance.

    Issue text is untrusted input (TH-01): it is sanitized and stored as description only; it is
    never interpreted as instructions or commands.
    """

    case: CaseCreate
    provenance: ImportProvenance
    evidence: list[EvidenceLink] = Field(default_factory=list)
    source_hint: SourceHint | None = None
    redactions: list[RedactionFinding] = Field(default_factory=list)
    untrusted_text: bool = True
    notes: list[str] = Field(default_factory=list)


class DeliveryResult(StrictModel):
    """What a provider returned for an approved outbound publish."""

    external_id: str
    url: str | None = None
    operation: Literal["created", "updated"] = "created"


class FetchedAttachment(StrictModel):
    """Bytes of an approved attachment download, to be handed to the artifact quarantine."""

    url: str
    sha256: str
    size_bytes: int
    media_type: str | None = None
    filename: str | None = None
    content: bytes = Field(repr=False)


__all__ = [
    "CaseDraft",
    "DeliveryResult",
    "EvidenceKind",
    "EvidenceLink",
    "ExternalIssue",
    "FetchedAttachment",
    "ImportProvenance",
    "ImportedComment",
    "SourceHint",
]
