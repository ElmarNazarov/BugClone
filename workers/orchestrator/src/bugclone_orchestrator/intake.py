# SPDX-License-Identifier: Apache-2.0
"""Visual intake: the case's screenshots, references, videos and DOM snapshots as one visual timeline
(FP-09, FT-06, FR-08).

At intake (``case.analyze`` and a run's ingest) the validated visual evidence of a case goes through
``bugclone_media.build_visual_timeline``: frames in time order, OCR lines with boxes, DOM correlation,
expected/actual differences. ``bugclone_media.timeline_observations`` turns it into domain observations
with locators, which are stored with the analysis and feed its evidence-conflict detection.

Manual reviews win: an artifact whose visual observations are already stored (automatic or reviewed
through the visual laboratory) is not run through automatic OCR again, so a confirmed, corrected or
rejected line is never shadowed by a fresh automatic reading of the same region. Missing tools
(tesseract, ffmpeg) are reported as warnings by the media worker; nothing is guessed.
"""

from __future__ import annotations

import asyncio
import contextlib
import mimetypes
import shutil
from collections.abc import Iterable, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from bugclone_domain.enums import ArtifactRole
from bugclone_domain.ids import new_id
from bugclone_domain.models.evidence import Observation
from bugclone_domain.models.policy import UploadLimits
from bugclone_orchestrator.logs import get_logger

log = get_logger("intake")

VISUAL_ROLES = frozenset(
    {ArtifactRole.SCREENSHOT, ArtifactRole.REFERENCE_SCREENSHOT, ArtifactRole.VIDEO, ArtifactRole.DOM_SNAPSHOT}
)
FRAME_ROLES = VISUAL_ROLES - {ArtifactRole.DOM_SNAPSHOT}
VISUAL_TYPES = frozenset({"visual_ocr_text", "visual_difference"})
MAX_GROUNDED_TEXTS = 4


@dataclass(frozen=True)
class VisualEvidence:
    artifact_id: str
    role: ArtifactRole
    media_type: str
    ref: Any


def is_visual(observation: Observation) -> bool:
    return str((observation.data or {}).get("type") or "") in VISUAL_TYPES


def covered_artifacts(stored: Iterable[Observation]) -> set[str]:
    """Artifacts whose visual observations are already stored (and possibly reviewed)."""
    return {o.source_artifact_id for o in stored if o.source_artifact_id and is_visual(o)}


def _suffix(media_type: str) -> str:
    guessed = mimetypes.guess_extension(media_type.split(";", 1)[0].strip()) or ""
    return guessed if len(guessed) <= 6 else ""


async def visual_observations(
    ctx: Any,
    *,
    case_id: str,
    evidence: Sequence[VisualEvidence],
    stored: Iterable[Observation],
    limits: UploadLimits | None,
    texts: Iterable[str] = (),
    canaries: Iterable[str] = (),
) -> tuple[list[Observation], list[str]]:
    """New visual observations of the case and the timeline's notes (as analysis warnings)."""
    visual = [e for e in evidence if ArtifactRole(e.role) in VISUAL_ROLES]
    covered = covered_artifacts(stored)
    pending = [e for e in visual if ArtifactRole(e.role) in FRAME_ROLES and e.artifact_id not in covered]
    if not pending:
        return [], []
    try:
        import bugclone_media
    except ImportError:
        return [], ["visual timeline skipped: bugclone_media is not installed"]
    build = getattr(bugclone_media, "build_visual_timeline", None)
    export = getattr(bugclone_media, "timeline_observations", None)
    visual_input = getattr(bugclone_media, "VisualInput", None)
    if build is None or export is None or visual_input is None:
        return [], ["visual timeline skipped: this bugclone_media has no visual laboratory"]
    work = Path(ctx.home) / "tmp" / f"visual-{new_id()}"
    inputs_dir = work / "in"
    inputs_dir.mkdir(parents=True, exist_ok=True)
    try:
        inputs = []
        for item in visual:
            path = inputs_dir / f"{item.artifact_id}{_suffix(item.media_type)}"
            await ctx.artifacts.copy_to_path(item.ref, path)
            inputs.append(
                visual_input(artifact_id=item.artifact_id, role=item.role, path=path, media_type=item.media_type)
            )
        grounded = [t.strip()[:200] for t in texts if t and t.strip()][:MAX_GROUNDED_TEXTS]
        timeline = await asyncio.to_thread(
            build,
            case_id=case_id,
            inputs=inputs,
            out_dir=work / "out",
            expected_texts=grounded,
            limits=limits,
            canaries=tuple(canaries),
            render=False,
        )
        exported: list[Observation] = list(export(timeline))
    except Exception as exc:  # the visual timeline never blocks the analysis
        log.info("visual timeline failed", extra={"case_id": case_id, "error": type(exc).__name__})
        return [], [f"visual timeline failed ({type(exc).__name__}); the analysis used the other evidence"]
    finally:
        with contextlib.suppress(OSError):
            shutil.rmtree(work, ignore_errors=True)
    fresh = [o for o in exported if o.source_artifact_id not in covered]
    warnings = [f"visual timeline: {note}"[:500] for note in getattr(timeline, "notes", [])]
    return fresh, warnings
