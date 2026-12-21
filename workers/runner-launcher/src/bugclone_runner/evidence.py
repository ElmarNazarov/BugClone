# SPDX-License-Identifier: Apache-2.0
"""Where verified executor evidence (browser screenshots) is stored.

The browser runner writes screenshots into ``/out/artifacts``; the launcher copies them out, checks
each declared sha256 and hands the bytes to an :data:`ArtifactSink`. The returned reference
replaces the runner-local name in ``UiObservation.screenshot_ref`` and is listed in
``ExecutionReceipt.evidence_refs``. Without a sink the reference is the content digest
(``sha256:<hex>``) and the bytes stay in the sandbox directory until cleanup.
"""

from __future__ import annotations

from collections.abc import Awaitable, Callable
from typing import Any

from bugclone_domain.enums import DataClassification

# (project_id, artifact name, bytes, media type) -> stored reference
ArtifactSink = Callable[[str, str, bytes, str], Awaitable[str]]

ARTIFACT_REF_PREFIX = "artifact:"


def artifact_store_sink(
    store: Any, *, classification: DataClassification = DataClassification.PROJECT_SANITIZED
) -> ArtifactSink:
    """Adapt a ``bugclone_artifacts`` store (``make_store(settings)``) to an :data:`ArtifactSink`.

    Screenshots of a sandbox only show synthetic data, so they are stored as trusted internal
    outputs (``put_bytes``: quarantine + publish) and referenced as ``artifact:<artifact_id>``.
    """

    async def sink(project_id: str, name: str, data: bytes, media_type: str) -> str:
        ref = await store.put_bytes(project_id, data, media_type, classification)
        return f"{ARTIFACT_REF_PREFIX}{ref.artifact_id}"

    return sink
