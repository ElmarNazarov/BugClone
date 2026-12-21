# SPDX-License-Identifier: Apache-2.0
"""Visual comparison of two screenshots of a case (FR-16, Master §8.2 step 4) and the visual laboratory
(FP-09): the case's visual timeline, grounding, manual OCR corrections and overlays."""

from __future__ import annotations

from collections.abc import Iterable

from fastapi import APIRouter, Depends, Query

from bugclone_api.auth import Ctx, get_ctx
from bugclone_api.db.models import Case, VisualTimelineRecord
from bugclone_api.services import access, visual, visual_lab
from bugclone_domain.enums import ProjectStatus, Scope
from bugclone_domain.errors import ForbiddenError
from bugclone_domain.models.api import (
    GroundingRequest,
    GroundingResultOut,
    ManualCorrectionCreate,
    OverlayOut,
    OverlayRequest,
    VisualComparisonOut,
    VisualTimelineOut,
)
from bugclone_domain.models.policy import ProjectPolicy

router = APIRouter(tags=["cases"])


@router.get("/cases/{case_id}/visual-comparison", response_model=VisualComparisonOut)
async def visual_comparison(
    case_id: str,
    expected: str | None = Query(None, max_length=64, description="Default: latest reference_screenshot"),
    actual: str | None = Query(None, max_length=64, description="Default: latest screenshot"),
    mask: list[str] = Query(default_factory=list, description="Normalized box x0,y0,x1,y1; repeatable"),
    threshold: int = Query(0, ge=0, le=255, description="Per-channel tolerance"),
    ctx: Ctx = Depends(get_ctx),
) -> VisualComparisonOut:
    """Any project member with ``artifact:read`` (restricted screenshots also need ``artifact:restricted-read``).

    Never resizes: different dimensions answer ``INCONCLUSIVE``. A differing pair stores the diff image as a
    derived artifact (content-addressed, so repeating the call does not duplicate it) linked to the case.
    """
    case, project_access = await access.require_case(
        ctx.session, ctx.principal, case_id, Scope.ARTIFACT_READ, for_write=True
    )
    masks = visual.parse_masks(mask)
    expected_artifact, actual_artifact = await visual.select_pair(ctx.session, case, expected, actual)
    for artifact in (expected_artifact, actual_artifact):
        if artifact is not None:
            await access.require_artifact(ctx.session, ctx.principal, artifact.id, content=True)
    result = await visual.compare(
        ctx.session,
        ports=ctx.state.ports,
        case=case,
        policy=ProjectPolicy.model_validate(project_access.project.policy),
        expected=expected_artifact,
        actual=actual_artifact,
        masks=masks,
        threshold=threshold,
        created_by=ctx.principal.id,
        tmp_root=ctx.settings.tmp_dir,
    )
    await ctx.audit(
        "case.visual_compare",
        project_id=case.project_id,
        subject_ref=f"case:{case.id}",
        metadata={
            "expected_artifact_id": result.out.expected_artifact_id,
            "actual_artifact_id": result.out.actual_artifact_id,
            "diff_artifact_id": result.out.diff_artifact_id,
            "conclusion": result.out.conclusion,
            "masks": len(masks),
        },
    )
    await ctx.commit()
    return result.out


# ------------------------------------------------------------------------------ visual laboratory (FP-09)
async def _require_content(ctx: Ctx, artifact_ids: Iterable[str]) -> None:
    """The timeline shows the content of its evidence: restricted evidence needs ``artifact:restricted-read``."""
    for artifact_id in dict.fromkeys(artifact_ids):
        await access.require_artifact(ctx.session, ctx.principal, artifact_id, content=True)


async def _lab(ctx: Ctx, case_id: str, scope: Scope, *, for_write: bool) -> tuple[Case, ProjectPolicy, bool]:
    case, project_access = await access.require_case(ctx.session, ctx.principal, case_id, scope, for_write=for_write)
    can_write = project_access.has(Scope.CASE_WRITE) and project_access.project.status == ProjectStatus.ACTIVE
    return case, ProjectPolicy.model_validate(project_access.project.policy), can_write


async def _ready_record(ctx: Ctx, case: Case) -> VisualTimelineRecord | None:
    record = await visual_lab.get_record(ctx.session, case.id)
    await _require_content(ctx, visual_lab.shown_artifact_ids(visual_lab.timeline_of(record)))
    return record


@router.get("/cases/{case_id}/visual-timeline", response_model=VisualTimelineOut)
async def get_visual_timeline(case_id: str, ctx: Ctx = Depends(get_ctx)) -> VisualTimelineOut:
    """The case's visual timeline (FP-09). Needs ``artifact:read`` (restricted evidence also
    ``artifact:restricted-read``).

    When the case's validated screenshots, reference screenshots, videos or DOM snapshots differ from the
    evidence of the stored timeline, a build is queued (outbox ``case.visual_timeline.build``, run by the
    worker, which carries tesseract and ffmpeg) and the answer is ``PENDING`` with the previous timeline, if
    any. ``NOT_BUILT``: no visual evidence. ``FAILED``: ``reason`` says why. Image and diff files are served
    through the ``*artifact_id`` fields; ``*_path`` fields carry file names only.
    """
    case, _, _ = await _lab(ctx, case_id, Scope.ARTIFACT_READ, for_write=True)
    sources = await visual_lab.visual_sources(ctx.session, case.id)
    await _require_content(ctx, [a.id for a in sources])
    record = await _ready_record(ctx, case)
    record, queued = await visual_lab.ensure_requested(
        ctx.session, case=case, sources=sources, requested_by=ctx.principal.id
    )
    if queued:
        await ctx.audit(
            "case.visual_timeline.requested",
            project_id=case.project_id,
            subject_ref=f"case:{case.id}",
            metadata={"sources": len(sources)},
        )
        await ctx.commit()
    return visual_lab.to_out(case.id, record)


@router.post("/cases/{case_id}/visual-timeline/ground", response_model=GroundingResultOut)
async def ground_visual_timeline(
    case_id: str, body: GroundingRequest, ctx: Ctx = Depends(get_ctx)
) -> GroundingResultOut:
    """Locate an expected text and/or a DOM selector on the timeline's frames (``artifact:read``).

    ``BLOCKED`` when no frame could be OCR-ed (tool missing on the worker). Callers with ``case:write`` on an
    active project also record the query on the timeline (``recorded: true``), so overlays and rebuilds show
    it. 409 while the timeline is not built; 404 for an unknown ``frame_id``.
    """
    case, _, can_write = await _lab(ctx, case_id, Scope.ARTIFACT_READ, for_write=False)
    record = await _ready_record(ctx, case)
    out = await visual_lab.ground(
        ctx.session,
        ports=ctx.state.ports,
        case=case,
        record=record,
        body=body,
        record_it=can_write,
        created_by=ctx.principal.id,
    )
    if out.recorded:
        await ctx.audit(
            "case.visual_timeline.ground",
            project_id=case.project_id,
            subject_ref=f"case:{case.id}",
            metadata={"status": out.status, "matches": len(out.matches), "selector": out.query.selector is not None},
        )
        await ctx.commit()
    return out


@router.post("/cases/{case_id}/visual-timeline/corrections", response_model=VisualTimelineOut)
async def correct_visual_timeline(
    case_id: str, body: ManualCorrectionCreate, ctx: Ctx = Depends(get_ctx)
) -> VisualTimelineOut:
    """A human reviews one OCR line: ``confirm`` / ``reject`` / ``replace_text`` / ``set_bbox`` (FP-09).

    Needs ``case:write`` and a human caller (the author); service principals and agents get 403. The
    overlays are re-rendered, the reviewed observations are stored for the next analysis, and replaced text
    goes through the privacy redactor. Replaying the same ``idempotency_key`` returns the timeline unchanged;
    reusing it for a different correction is 409. 404 for an unknown observation.
    """
    case, policy, _ = await _lab(ctx, case_id, Scope.CASE_WRITE, for_write=True)
    if not ctx.principal.is_human:
        raise ForbiddenError("only a human can correct OCR observations")
    record = await _ready_record(ctx, case)
    record, created = await visual_lab.correct(
        ctx.session,
        ports=ctx.state.ports,
        case=case,
        record=record,
        body=body,
        author=ctx.principal.id,
        policy=policy,
        redactor=ctx.state.ports.redact_text,
        tmp_root=ctx.settings.tmp_dir,
    )
    if created:
        await ctx.audit(
            "case.visual_timeline.correct",
            project_id=case.project_id,
            subject_ref=f"case:{case.id}",
            metadata={"observation_id": body.observation_id, "action": body.action},
        )
        await ctx.commit()
    return visual_lab.to_out(case.id, record)


@router.post("/cases/{case_id}/visual-timeline/overlays", response_model=OverlayOut)
async def render_visual_overlays(case_id: str, body: OverlayRequest, ctx: Ctx = Depends(get_ctx)) -> OverlayOut:
    """Render overlays (OCR boxes, grounded regions, differences, grey masks) of the requested frames (empty =
    every frame, at most 50), optionally after a new expected/actual comparison with masks (``artifact:read``).

    Overlay and diff PNGs are stored as derived artifacts with the strictest classification of their
    sources and linked to the case. Frames of different sizes are never resized (``comparable: false``).
    Replaying an ``idempotency_key`` returns the first answer; reusing it for another request is 409.
    """
    case, policy, _ = await _lab(ctx, case_id, Scope.ARTIFACT_READ, for_write=True)
    record = await _ready_record(ctx, case)
    out, created = await visual_lab.overlays(
        ctx.session,
        ports=ctx.state.ports,
        case=case,
        record=record,
        body=body,
        policy=policy,
        created_by=ctx.principal.id,
        tmp_root=ctx.settings.tmp_dir,
    )
    if created:
        await ctx.audit(
            "case.visual_timeline.overlays",
            project_id=case.project_id,
            subject_ref=f"case:{case.id}",
            metadata={
                "overlays": len(out.overlays),
                "differences": len(out.differences),
                "compare": body.compare is not None,
            },
        )
        await ctx.commit()
    return out
