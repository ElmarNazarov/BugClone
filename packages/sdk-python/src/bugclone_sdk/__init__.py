# SPDX-License-Identifier: Apache-2.0
"""BugClone Python SDK (Master spec §10.3).

```python
async with BugCloneClient() as client:            # BUGCLONE_API_URL / BUGCLONE_TOKEN / {BUGCLONE_HOME}/token
    case = await client.create_case(project_id, "Overshipment", expected="shipped <= ordered")
    run = await client.start_run(case.id, data_mode="synthetic_only")
    async for event in client.events(run.id, from_sequence=0):
        ...
    report = await client.get_report(run.id)
```

``BugCloneSyncClient`` offers the same methods synchronously. Request and response DTOs are the shared
``bugclone_domain.models`` contracts; the most used by scripts are re-exported here (and from
:mod:`bugclone_sdk.models`). :mod:`bugclone_sdk.signing` verifies capsule signatures offline.
"""

from bugclone_domain.models.api import AuditExportOut, FindingReproduceOut, MeOut, WebhookAck
from bugclone_sdk._http import NO_RETRY, RetryPolicy
from bugclone_sdk.client import BugCloneClient
from bugclone_sdk.config import DEFAULT_API_URL, bugclone_home, resolve_api_url, resolve_link, resolve_token
from bugclone_sdk.errors import (
    ApprovalInvalid,
    ApprovalRequired,
    BadRequest,
    BudgetExhausted,
    BugCloneAPIError,
    Conflict,
    ConnectionFailed,
    Forbidden,
    Gone,
    IdempotencyConflict,
    InvalidResponse,
    NotFound,
    PayloadTooLarge,
    PolicyDenied,
    RateLimited,
    ServerError,
    ServerUnavailable,
    Unauthenticated,
    UnsupportedMedia,
    ValidationFailed,
    VersionConflict,
    WaitTimeout,
)
from bugclone_sdk.models import (
    AdapterValidationOut,
    CapsuleManifestOut,
    ChatMessageTarget,
    CheckRunTarget,
    ConflictResolutionCreate,
    ConflictResolutionOut,
    EvidenceConflict,
    FaultProfile,
    FixProposalRecord,
    GroundingRequest,
    GroundingResultOut,
    IntegrationPublishRequest,
    IssueCommentTarget,
    ListPage,
    ManualCorrectionCreate,
    MaskedArtifactViewOut,
    OverlayOut,
    OverlayRequest,
    PublicationOut,
    PullRequestCreate,
    RetentionRunOut,
    RunResume,
    SigningKeyOut,
    VisualTimelineOut,
)
from bugclone_sdk.signing import SignatureCheck, SignatureVerificationUnavailable, verify_capsule_signature
from bugclone_sdk.sse import SSEDecoder, SSEEvent
from bugclone_sdk.sync import BugCloneSyncClient

__all__ = [
    "DEFAULT_API_URL",
    "NO_RETRY",
    "AdapterValidationOut",
    "ApprovalInvalid",
    "ApprovalRequired",
    "AuditExportOut",
    "BadRequest",
    "BudgetExhausted",
    "BugCloneAPIError",
    "BugCloneClient",
    "BugCloneSyncClient",
    "CapsuleManifestOut",
    "ChatMessageTarget",
    "CheckRunTarget",
    "Conflict",
    "ConflictResolutionCreate",
    "ConflictResolutionOut",
    "ConnectionFailed",
    "EvidenceConflict",
    "FaultProfile",
    "FindingReproduceOut",
    "FixProposalRecord",
    "Forbidden",
    "Gone",
    "GroundingRequest",
    "GroundingResultOut",
    "IdempotencyConflict",
    "IntegrationPublishRequest",
    "InvalidResponse",
    "IssueCommentTarget",
    "ListPage",
    "ManualCorrectionCreate",
    "MaskedArtifactViewOut",
    "MeOut",
    "NotFound",
    "OverlayOut",
    "OverlayRequest",
    "PayloadTooLarge",
    "PolicyDenied",
    "PublicationOut",
    "PullRequestCreate",
    "RateLimited",
    "RetentionRunOut",
    "RetryPolicy",
    "RunResume",
    "SSEDecoder",
    "SSEEvent",
    "ServerError",
    "ServerUnavailable",
    "SignatureCheck",
    "SignatureVerificationUnavailable",
    "SigningKeyOut",
    "Unauthenticated",
    "UnsupportedMedia",
    "ValidationFailed",
    "VersionConflict",
    "VisualTimelineOut",
    "WaitTimeout",
    "WebhookAck",
    "bugclone_home",
    "resolve_api_url",
    "resolve_link",
    "resolve_token",
    "verify_capsule_signature",
]
