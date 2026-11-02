"""Visual comparison of two screenshots of a case (FR-16, Master §8.2 step 4)."""

from __future__ import annotations

from fastapi import APIRouter, Depends, Query

from bugclone_api.auth import Ctx, get_ctx
from bugclone_api.services import access, visual
from bugclone_domain.enums import Scope
from bugclone_domain.models.api import VisualComparisonOut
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
