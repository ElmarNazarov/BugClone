# SPDX-License-Identifier: Apache-2.0
"""SDK-side helpers around the shared ``bugclone_domain`` DTOs.

Since contracts 0.11 every REST shape the SDK reads or writes is published by ``bugclone_domain.models``;
this module re-exports the ones the SDK names in its public API (so ``from bugclone_sdk import PublicationOut``
keeps working) and adds the two client-side containers the REST table does not define: :class:`ListPage`
(a ``list`` that also carries ``next_cursor``) and the :class:`PageLike` protocol that :func:`paginate`
accepts. :class:`FixProposalRecord` is the domain ``FixProposalOut`` with an ``is_final`` convenience
property; it adds no field.
"""

from __future__ import annotations

from collections.abc import Iterable, Sequence
from typing import Protocol, TypeVar, get_args

from bugclone_domain.models.api import (
    AdapterValidationOut,
    CapsuleManifestOut,
    ConflictResolutionCreate,
    ConflictResolutionOut,
    FindingReproduceOut,
    FixProposalOut,
    GroundingRequest,
    GroundingResultOut,
    IntegrationPublishRequest,
    ManualCorrectionCreate,
    MaskedArtifactViewOut,
    OverlayOut,
    OverlayRequest,
    PublicationOut,
    PullRequestCreate,
    RetentionRunCreate,
    RetentionRunOut,
    RunResume,
    SigningKeyOut,
    VisualCompareRequest,
    VisualTimelineOut,
)
from bugclone_domain.models.evidence import ConflictResolution, ConflictTrust, EvidenceConflict
from bugclone_domain.models.faults import FaultProfile
from bugclone_domain.models.integrations import (
    ChatMessageTarget,
    CheckRunTarget,
    IssueCommentTarget,
    PublishableTarget,
)

T_co = TypeVar("T_co", covariant=True)

#: Every fix proposal state of the domain contract, in lifecycle order (``PENDING`` while queued).
FIX_PROPOSAL_STATUSES: tuple[str, ...] = tuple(get_args(FixProposalOut.model_fields["status"].annotation))
#: The states a proposal does not leave on its own (everything but ``PENDING``).
FIX_PROPOSAL_FINAL = frozenset(s for s in FIX_PROPOSAL_STATUSES if s != "PENDING")

#: Former SDK name of the domain's ``PublishableTarget`` union (kept for existing imports).
PublishTarget = PublishableTarget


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


class FixProposalRecord(FixProposalOut):
    """The domain ``FixProposalOut`` (``/fix-proposals`` responses) with an ``is_final`` property."""

    @property
    def is_final(self) -> bool:
        return self.status in FIX_PROPOSAL_FINAL


__all__ = [
    "FIX_PROPOSAL_FINAL",
    "FIX_PROPOSAL_STATUSES",
    "AdapterValidationOut",
    "CapsuleManifestOut",
    "ChatMessageTarget",
    "CheckRunTarget",
    "ConflictResolution",
    "ConflictResolutionCreate",
    "ConflictResolutionOut",
    "ConflictTrust",
    "EvidenceConflict",
    "FaultProfile",
    "FindingReproduceOut",
    "FixProposalRecord",
    "GroundingRequest",
    "GroundingResultOut",
    "IntegrationPublishRequest",
    "IssueCommentTarget",
    "ListPage",
    "ManualCorrectionCreate",
    "MaskedArtifactViewOut",
    "OverlayOut",
    "OverlayRequest",
    "PageLike",
    "PublicationOut",
    "PublishTarget",
    "PublishableTarget",
    "PullRequestCreate",
    "RetentionRunCreate",
    "RetentionRunOut",
    "RunResume",
    "SigningKeyOut",
    "VisualCompareRequest",
    "VisualTimelineOut",
]
