# SPDX-License-Identifier: Apache-2.0
"""Visual comparison of two stored screenshots of a case (Master §8.2 step 4, FR-16).

Deterministic pixel comparison through ``bugclone_media.compare_images`` at identical dimensions (never
resized), optional normalized mask boxes, per-channel threshold. The diff image is stored as a derived,
PUBLISHED artifact with the strictest classification of its inputs and linked to the case."""

from __future__ import annotations

import asyncio
import contextlib
import tempfile
from collections.abc import Iterator, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from bugclone_api.db.models import Artifact, Case, CaseArtifact
from bugclone_api.ports import Ports
from bugclone_api.services import artifacts
from bugclone_api.services.artifacts import to_ref
from bugclone_domain.enums import ArtifactRole, ArtifactStatus, DataClassification
from bugclone_domain.errors import BackendUnavailableError, NotFoundError, ValidationFailedError
from bugclone_domain.ids import new_id
from bugclone_domain.models.api import VisualComparisonOut
from bugclone_domain.models.policy import ProjectPolicy

COMPARABLE_STATUSES = frozenset({ArtifactStatus.VALIDATED, ArtifactStatus.PUBLISHED})
MAX_IMAGE_BYTES = 64 * 1024 * 1024
MAX_MASKS = 32
CLASSIFICATION_RANK = {
    DataClassification.PUBLIC_FIXTURE: 0,
    DataClassification.PROJECT_SANITIZED: 1,
    DataClassification.PROJECT_RESTRICTED: 2,
    DataClassification.SECRET_REF: 3,
}

Box = tuple[float, float, float, float]


def parse_masks(values: Sequence[str]) -> list[Box]:
    """``x0,y0,x1,y1`` boxes normalized to [0..1] (422 otherwise)."""
    if len(values) > MAX_MASKS:
        raise ValidationFailedError("too many mask boxes", details={"max": MAX_MASKS})
    boxes: list[Box] = []
    for raw in values:
        parts = raw.split(",")
        try:
            x0, y0, x1, y1 = (float(p) for p in parts)
        except ValueError:
            raise ValidationFailedError("mask must be four comma-separated numbers x0,y0,x1,y1") from None
        if not all(0.0 <= v <= 1.0 for v in (x0, y0, x1, y1)) or x0 >= x1 or y0 >= y1:
            raise ValidationFailedError("mask boxes must be normalized to [0..1] with x0 < x1 and y0 < y1")
        boxes.append((x0, y0, x1, y1))
    return boxes


async def _linked(session: AsyncSession, case_id: str, artifact_id: str) -> Artifact:
    row = (
        await session.execute(
            select(Artifact)
            .join(CaseArtifact, CaseArtifact.artifact_id == Artifact.id)
            .where(CaseArtifact.case_id == case_id, Artifact.id == artifact_id)
            .limit(1)
        )
    ).scalar_one_or_none()
    if row is None:
        raise NotFoundError("artifact not found")
    return row


async def _latest(
    session: AsyncSession, case_id: str, role: ArtifactRole, *, exclude: str | None = None
) -> Artifact | None:
    stmt = (
        select(Artifact)
        .join(CaseArtifact, CaseArtifact.artifact_id == Artifact.id)
        .where(
            CaseArtifact.case_id == case_id,
            CaseArtifact.role == role,
            Artifact.status.in_(COMPARABLE_STATUSES),
            Artifact.media_type.like("image/%"),
        )
        .order_by(CaseArtifact.created_at.desc(), Artifact.id.desc())
    )
    if exclude is not None:
        stmt = stmt.where(Artifact.id != exclude)
    return (await session.execute(stmt.limit(1))).scalars().first()


async def select_pair(
    session: AsyncSession, case: Case, expected_id: str | None, actual_id: str | None
) -> tuple[Artifact | None, Artifact | None]:
    expected = (
        await _linked(session, case.id, expected_id)
        if expected_id
        else await _latest(session, case.id, ArtifactRole.REFERENCE_SCREENSHOT)
    )
    actual = (
        await _linked(session, case.id, actual_id)
        if actual_id
        else await _latest(
            session, case.id, ArtifactRole.SCREENSHOT, exclude=expected.id if expected is not None else None
        )
    )
    return expected, actual


@dataclass(frozen=True)
class Comparison:
    out: VisualComparisonOut
    diff: Artifact | None


@contextlib.contextmanager
def _scratch(tmp_root: Path) -> Iterator[Path]:
    tmp_root.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(prefix="vis-", dir=tmp_root) as name:
        yield Path(name)


async def _materialize(ports: Ports, artifact: Artifact, target: Path) -> Path:
    store = artifacts.require_store(ports)
    ref = to_ref(artifact)
    local = store.local_path(ref)
    if local is not None and local.is_file():
        return local
    data = await store.read_bytes(ref)
    await asyncio.to_thread(target.write_bytes, data)
    return target


def _unusable(artifact: Artifact) -> str | None:
    if artifact.status not in COMPARABLE_STATUSES:
        return f"artifact {artifact.id} is {artifact.status.value}"
    if not (artifact.media_type or "").startswith("image/"):
        return f"artifact {artifact.id} is not an image"
    if artifact.bytes > MAX_IMAGE_BYTES:
        return f"artifact {artifact.id} exceeds the comparison size limit"
    return None


async def compare(
    session: AsyncSession,
    *,
    ports: Ports,
    case: Case,
    policy: ProjectPolicy,
    expected: Artifact | None,
    actual: Artifact | None,
    masks: Sequence[Box],
    threshold: int,
    created_by: str,
    tmp_root: Path,
) -> Comparison:
    base = VisualComparisonOut(
        case_id=case.id,
        expected_artifact_id=expected.id if expected is not None else None,
        actual_artifact_id=actual.id if actual is not None else None,
    )
    notes: list[str] = []
    if expected is None:
        notes.append("no expected screenshot: attach a reference_screenshot to the case or pass ?expected=")
    if actual is None:
        notes.append("no actual screenshot: attach a screenshot to the case or pass ?actual=")
    for artifact in (expected, actual):
        problem = _unusable(artifact) if artifact is not None else None
        if problem:
            notes.append(problem)
    if notes or expected is None or actual is None:
        return Comparison(base.model_copy(update={"notes": notes, "conclusion": "INCONCLUSIVE"}), None)
    if expected.id == actual.id:
        return Comparison(
            base.model_copy(update={"conclusion": "SAME", "pixel_diff_ratio": 0.0, "notes": ["same artifact"]}), None
        )
    try:
        from bugclone_media import compare_images
    except ImportError as exc:  # pragma: no cover - hard dependency of the API package
        raise BackendUnavailableError(
            "image comparison is unavailable", details={"remediation": "install bugclone-media (uv sync)"}
        ) from exc

    with _scratch(tmp_root) as scratch:
        expected_path = await _materialize(ports, expected, scratch / "expected.img")
        actual_path = await _materialize(ports, actual, scratch / "actual.img")
        diff_path = scratch / "diff.png"
        try:
            result: dict[str, Any] = await asyncio.to_thread(
                compare_images,
                expected_path,
                actual_path,
                mask=list(masks),
                out_diff=diff_path,
                threshold=threshold,
                limits=policy.uploads,
            )
        except (ValueError, OSError) as exc:
            reason = type(exc).__name__
            return Comparison(
                base.model_copy(
                    update={"conclusion": "INCONCLUSIVE", "notes": [f"images could not be compared ({reason})"]}
                ),
                None,
            )
        diff_bytes = await asyncio.to_thread(diff_path.read_bytes) if diff_path.is_file() else None

    if not result.get("comparable"):
        return Comparison(
            base.model_copy(
                update={
                    "conclusion": "INCONCLUSIVE",
                    "notes": [
                        "screenshots have different dimensions and are never resized: "
                        f"expected {result.get('expected_size')}, actual {result.get('actual_size')}"
                    ],
                }
            ),
            None,
        )
    ratio = float(result.get("diff_ratio", 0.0))
    regions = [
        {"box": list(region), "unit": "normalized"} if not isinstance(region, dict) else region
        for region in result.get("regions", [])
    ]
    notes = [
        f"threshold {threshold}, {int(result.get('differing_pixels', 0))} of "
        f"{int(result.get('compared_pixels', 0))} compared pixels differ",
    ]
    if masks:
        notes.append(f"{len(masks)} masked box(es) excluded ({int(result.get('masked_pixels', 0))} pixels)")
    diff: Artifact | None = None
    if diff_bytes is not None and not result.get("identical"):
        classification = max(
            (expected.classification, actual.classification), key=lambda c: CLASSIFICATION_RANK.get(c, 3)
        )
        if classification == DataClassification.PUBLIC_FIXTURE:
            classification = DataClassification.PROJECT_SANITIZED
        diff = await artifacts.store_internal(
            session,
            ports=ports,
            project_id=case.project_id,
            data=diff_bytes,
            media_type="image/png",
            classification=classification,
            # Not SCREENSHOT: a diff must never be picked as the "actual" side of a later comparison.
            role=ArtifactRole.OTHER,
            created_by=created_by,
            original_name="visual-diff.png",
        )
        diff.validation = {
            **(diff.validation or {}),
            "derived_from": [expected.id, actual.id],
            "kind": "visual_diff",
        }
        await _link(session, case.id, diff.id, created_by)
    out = base.model_copy(
        update={
            "diff_artifact_id": diff.id if diff is not None else None,
            "viewport": (int(result["width"]), int(result["height"])),
            "pixel_diff_ratio": ratio,
            "regions": regions,
            "conclusion": "SAME" if result.get("identical") else "DIFFERENT",
            "notes": notes,
        }
    )
    return Comparison(out, diff)


async def _link(session: AsyncSession, case_id: str, artifact_id: str, attached_by: str) -> None:
    existing = (
        await session.execute(
            select(CaseArtifact.id).where(
                CaseArtifact.case_id == case_id,
                CaseArtifact.artifact_id == artifact_id,
                CaseArtifact.role == ArtifactRole.OTHER,
            )
        )
    ).first()
    if existing is None:
        session.add(
            CaseArtifact(
                id=new_id(),
                case_id=case_id,
                artifact_id=artifact_id,
                role=ArtifactRole.OTHER,
                locator={"kind": "visual_diff"},
                attached_by=attached_by,
            )
        )
        await session.flush()
