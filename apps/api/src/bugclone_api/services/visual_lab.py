# SPDX-License-Identifier: Apache-2.0
"""Visual laboratory over a case's stored evidence (FP-09; contracts 0.11 §5).

The timeline is built from the case's validated visual artifacts (screenshots, reference screenshots,
videos, DOM snapshots) by ``bugclone_media.build_visual_timeline``. OCR and keyframe extraction need
tesseract and ffmpeg, which the worker image carries and the API image does not, so the build is the
``case.visual_timeline.build`` outbox job (handler in :mod:`bugclone_api.worker_handlers`, run by the
orchestrator worker). ``GET /cases/{id}/visual-timeline`` queues it whenever the case's visual evidence
differs from the evidence the stored timeline was built from, and answers ``PENDING`` until it is done.
A missing tool is never simulated: the timeline then carries ``BLOCKED`` capability entries.

Steps that need only Pillow run in the API on the stored timeline: grounding (``ground``), manual
corrections (``apply_corrections`` then ``refresh_overlays``), expected/actual comparison
(``compare_frames``) and overlays (``render_overlay``). Frame images are copied from the artifact store
into a scratch directory for those steps. Every PNG produced (keyframe, overlay, diff) is stored as a
derived ``other`` artifact with the strictest classification of its sources (never ``public_fixture``) and
linked to the case; the stored document and the responses carry only file names in ``image_path`` /
``path`` / ``diff_image_path``.

The timeline's observations are stored as case observations (same deterministic ids, updated in place), so
the next analysis sees OCR text with its human reviews. OCR text is never confirmed by a tool, and a visual
difference is evidence, never a verdict (DT-07).
"""

from __future__ import annotations

import asyncio
import contextlib
import importlib
import logging
import tempfile
from collections.abc import Iterator, Sequence
from dataclasses import dataclass, field
from pathlib import Path
from types import ModuleType
from typing import Any, Literal, cast

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from bugclone_api.db.models import Artifact, Case, CaseArtifact, Observation, Project, VisualTimelineRecord
from bugclone_api.errors import IdempotencyConflictError
from bugclone_api.ports import Ports, TextRedactor
from bugclone_api.services import artifacts, outbox
from bugclone_api.services._common import sanitize_text
from bugclone_api.services.artifacts import to_ref
from bugclone_domain.canonical import canonical_json, content_hash
from bugclone_domain.enums import ArtifactRole, ArtifactStatus, DataClassification
from bugclone_domain.errors import BackendUnavailableError, ConflictError, NotFoundError, ValidationFailedError
from bugclone_domain.ids import new_id
from bugclone_domain.models.api import (
    GroundingRequest,
    GroundingResultOut,
    ManualCorrectionCreate,
    OverlayOut,
    OverlayRequest,
    VisualTimelineOut,
)
from bugclone_domain.models.policy import ProjectPolicy, UploadLimits
from bugclone_domain.models.visual import (
    GroundingQuery,
    ManualCorrection,
    NormalizedBox,
    Overlay,
    TimelineFrame,
    VisualDifference,
    VisualTimeline,
)

log = logging.getLogger(__name__)

BUILD_EVENT = "case.visual_timeline.build"
Status = Literal["NOT_BUILT", "PENDING", "READY", "FAILED"]
NOT_BUILT: Status = "NOT_BUILT"
PENDING: Status = "PENDING"
READY: Status = "READY"
FAILED: Status = "FAILED"
VISUAL_ROLES = (
    ArtifactRole.SCREENSHOT,
    ArtifactRole.REFERENCE_SCREENSHOT,
    ArtifactRole.VIDEO,
    ArtifactRole.DOM_SNAPSHOT,
)
USABLE_STATUSES = (ArtifactStatus.VALIDATED, ArtifactStatus.PUBLISHED)
MAX_SOURCES = 60
MAX_BUILD_ATTEMPTS = 3
MAX_GROUNDINGS = 50
MAX_OVERLAYS_PER_REQUEST = 50
MAX_REMEMBERED_REQUESTS = 200
CLASSIFICATION_RANK = {
    DataClassification.PUBLIC_FIXTURE: 0,
    DataClassification.PROJECT_SANITIZED: 1,
    DataClassification.PROJECT_RESTRICTED: 2,
    DataClassification.SECRET_REF: 3,
}
LEGEND = {
    "ocr": "blue: OCR line",
    "grounding": "green: grounded region",
    "difference": "red: expected/actual difference",
    "mask": "grey: masked dynamic region",
    "manual": "magenta: manually reviewed",
}
_EXTENSIONS = {
    "image/png": ".png",
    "image/jpeg": ".jpg",
    "image/webp": ".webp",
    "image/gif": ".gif",
    "video/mp4": ".mp4",
    "video/webm": ".webm",
    "video/quicktime": ".mov",
    "text/html": ".html",
    "text/plain": ".txt",
}

Box = tuple[float, float, float, float]


def media() -> ModuleType:
    """``bugclone_media`` (a dependency of the API package; imported lazily like the comparison route)."""
    try:
        return importlib.import_module("bugclone_media")
    except ImportError as exc:  # pragma: no cover - hard dependency of the API package
        raise BackendUnavailableError(
            "the visual laboratory is unavailable", details={"remediation": "install bugclone-media (uv sync)"}
        ) from exc


# ------------------------------------------------------------------------------------------ evidence
async def visual_sources(session: AsyncSession, case_id: str) -> list[Artifact]:
    """Validated visual artifacts linked to the case, in link order (at most ``MAX_SOURCES``)."""
    rows = (
        await session.execute(
            select(Artifact)
            .join(CaseArtifact, CaseArtifact.artifact_id == Artifact.id)
            .where(
                CaseArtifact.case_id == case_id,
                Artifact.role.in_(VISUAL_ROLES),
                Artifact.status.in_(USABLE_STATUSES),
            )
            .order_by(CaseArtifact.created_at, CaseArtifact.id)
        )
    ).scalars()
    seen: dict[str, Artifact] = {}
    for artifact in rows:
        seen.setdefault(artifact.id, artifact)
    return list(seen.values())[:MAX_SOURCES]


def evidence_key(sources: Sequence[Artifact]) -> str:
    key: str = content_hash(sorted([a.id, a.role.value, a.sha256] for a in sources))
    return key


async def get_record(session: AsyncSession, case_id: str) -> VisualTimelineRecord | None:
    return (
        await session.execute(select(VisualTimelineRecord).where(VisualTimelineRecord.case_id == case_id))
    ).scalar_one_or_none()


async def ensure_requested(
    session: AsyncSession, *, case: Case, sources: Sequence[Artifact], requested_by: str
) -> tuple[VisualTimelineRecord | None, bool]:
    """Queue a build when ``sources`` differ from the stored timeline's evidence, or re-queue a ``FAILED`` build
    of the same evidence (at most ``MAX_BUILD_ATTEMPTS`` builds per evidence set); ``(record, queued)``.

    Without visual evidence nothing is created (``NOT_BUILT``); an earlier timeline is kept as it was."""
    record = await get_record(session, case.id)
    if not sources:
        return record, False
    key = evidence_key(sources)
    if record is not None and record.evidence_key == key:
        if record.status != FAILED or record.attempts >= MAX_BUILD_ATTEMPTS:
            return record, False
        record.attempts += 1
        record.status = PENDING
        record.reason = None
    elif record is None:
        record = VisualTimelineRecord(
            id=new_id(),
            case_id=case.id,
            project_id=case.project_id,
            status=PENDING,
            evidence_key=key,
            attempts=1,
            requests={},
            requested_by=requested_by,
        )
        session.add(record)
    else:
        record.status = PENDING
        record.evidence_key = key
        record.reason = None
        record.attempts = 1
        record.requested_by = requested_by
    await session.flush()
    await outbox.add(
        session,
        event_type=BUILD_EVENT,
        aggregate_type="case",
        aggregate_id=case.id,
        dedup_key=f"{BUILD_EVENT}:{case.id}:{key}:{record.attempts}",
        project_id=case.project_id,
        payload={"case_id": case.id, "evidence_key": key},
    )
    return record, True


async def save(
    session: AsyncSession,
    *,
    ports: Ports,
    case: Case,
    record: VisualTimelineRecord,
    timeline: VisualTimeline,
    created_by: str,
) -> None:
    """Store the document on the record and as a derived JSON artifact (``timeline_artifact_id``).

    The artifact takes the strictest classification of the evidence the timeline shows."""
    document = public(timeline).model_dump(mode="json")
    record.timeline = document
    shown = [a for a in [await session.get(Artifact, i) for i in shown_artifact_ids(timeline)] if a is not None]
    stored = await store_png(
        session, ports=ports, case=case, data=canonical_json(document).encode("utf-8"), kind="visual_timeline",
        sources=shown, created_by=created_by, name="visual-timeline.json", media_type="application/json",
    )  # fmt: skip
    record.timeline_artifact_id = stored.id


def timeline_of(record: VisualTimelineRecord | None) -> VisualTimeline | None:
    if record is None or not record.timeline:
        return None
    return VisualTimeline.model_validate(record.timeline)


def to_out(case_id: str, record: VisualTimelineRecord | None) -> VisualTimelineOut:
    if record is None:
        return VisualTimelineOut(
            case_id=case_id,
            status=NOT_BUILT,
            reason="the case has no validated screenshot, reference screenshot, video or DOM snapshot",
        )
    reason = record.reason
    if record.status == PENDING and reason is None:
        reason = f"build queued ({BUILD_EVENT}); it runs on the worker, which carries the OCR and video tools"
    return VisualTimelineOut(
        case_id=case_id,
        status=cast(Status, record.status),
        timeline=timeline_of(record),
        timeline_artifact_id=record.timeline_artifact_id,
        reason=reason,
        updated_at=record.updated_at,
    )


def shown_artifact_ids(timeline: VisualTimeline | None) -> list[str]:
    """Evidence artifacts whose content the timeline shows (frame sources and the DOM snapshot)."""
    if timeline is None:
        return []
    ids = [frame.artifact_id for frame in timeline.frames]
    if timeline.dom_artifact_id:
        ids.append(timeline.dom_artifact_id)
    return list(dict.fromkeys(ids))


# ------------------------------------------------------------------------------------------ files
@contextlib.contextmanager
def scratch(tmp_root: Path) -> Iterator[Path]:
    tmp_root.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(prefix="vl-", dir=tmp_root) as name:
        yield Path(name)


def _file_name(value: str | None) -> str | None:
    return Path(value).name if value else value


def public(timeline: VisualTimeline) -> VisualTimeline:
    """The document without worker-local directories (file names only)."""
    out = timeline.model_copy(deep=True)
    for frame in out.frames:
        frame.image_path = Path(frame.image_path).name
    for overlay in out.overlays:
        overlay.path = Path(overlay.path).name
    for diff in out.differences:
        diff.diff_image_path = _file_name(diff.diff_image_path)
    return out


async def _read(ports: Ports, artifact: Artifact) -> bytes:
    data: bytes = await artifacts.require_store(ports).read_bytes(to_ref(artifact))
    return data


def strictest(sources: Sequence[Artifact]) -> DataClassification:
    """Classification of a rendering of ``sources``: the strictest source, never ``public_fixture``."""
    classification = max(
        (a.classification for a in sources),
        key=lambda c: CLASSIFICATION_RANK.get(c, 3),
        default=DataClassification.PROJECT_SANITIZED,
    )
    if classification == DataClassification.PUBLIC_FIXTURE:
        return DataClassification.PROJECT_SANITIZED
    return classification


async def _link(session: AsyncSession, case_id: str, artifact_id: str, attached_by: str, kind: str) -> None:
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
                locator={"kind": kind},
                attached_by=attached_by,
            )
        )
        await session.flush()


async def store_png(
    session: AsyncSession,
    *,
    ports: Ports,
    case: Case,
    data: bytes,
    kind: str,
    sources: Sequence[Artifact],
    created_by: str,
    name: str,
    media_type: str = "image/png",
) -> Artifact:
    """A derived file (PNG rendering, timeline JSON) as a PUBLISHED ``other`` artifact linked to the case
    (content-addressed: repeating a step does not duplicate it).

    Never a visual role, so a rendering is never taken as evidence by a later build or comparison."""
    stored = await artifacts.store_internal(
        session,
        ports=ports,
        project_id=case.project_id,
        data=data,
        media_type=media_type,
        classification=strictest(sources),
        role=ArtifactRole.OTHER,
        created_by=created_by,
        original_name=name,
    )
    stored.validation = {**(stored.validation or {}), "derived_from": [a.id for a in sources], "kind": kind}
    await _link(session, case.id, stored.id, created_by, kind)
    return stored


async def frame_artifacts(session: AsyncSession, frame: TimelineFrame) -> tuple[Artifact, Artifact]:
    """``(stored image, evidence artifact)`` of a frame (the same artifact for a screenshot)."""
    evidence = await session.get(Artifact, frame.artifact_id)
    image = await session.get(Artifact, frame.image_artifact_id or frame.artifact_id)
    if evidence is None or image is None or image.status not in USABLE_STATUSES:
        raise ConflictError(
            "a frame image of the visual timeline is no longer available; attach the evidence again to rebuild",
            details={"frame_id": frame.id},
        )
    return image, evidence


async def materialize(
    session: AsyncSession, ports: Ports, timeline: VisualTimeline, frame_ids: Sequence[str], root: Path
) -> VisualTimeline:
    """A working copy whose listed frames point at local copies of their stored images."""
    work = timeline.model_copy(deep=True)
    wanted = set(frame_ids)
    for index, frame in enumerate(work.frames):
        if frame.id not in wanted:
            continue
        image, _ = await frame_artifacts(session, frame)
        target = root / "frames" / f"frame-{index:04d}{_EXTENSIONS.get(image.media_type, '.img')}"
        target.parent.mkdir(parents=True, exist_ok=True)
        await asyncio.to_thread(target.write_bytes, await _read(ports, image))
        frame.image_path = str(target)
    return work


def overlay_frame_ids(timeline: VisualTimeline) -> list[str]:
    """Frames ``refresh_overlays`` renders: frames with an active OCR box, a grounded region, a difference
    region or a mask (reference frames get every comparison mask)."""
    ids: set[str] = set()
    ids.update(o.frame_id for o in timeline.active_observations() if o.bbox is not None)
    ids.update(m.frame_id for g in timeline.groundings for m in g.matches)
    any_mask = False
    for diff in timeline.differences:
        if diff.regions:
            ids.add(diff.actual_frame_id)
        if diff.masks:
            any_mask = True
            ids.update((diff.expected_frame_id, diff.actual_frame_id))
    if any_mask:
        ids.update(f.id for f in timeline.frames if f.kind == "reference")
    return [f.id for f in timeline.frames if f.id in ids]


# ------------------------------------------------------------------------------------------ observations
async def persist_observations(session: AsyncSession, case_id: str, timeline: VisualTimeline) -> int:
    """Upsert the timeline's observations as case observations (deterministic ids, updated in place)."""
    count = 0
    for obs in media().timeline_observations(timeline):
        row = await session.get(Observation, obs.id)
        locator = obs.locator.model_dump(mode="json") if obs.locator is not None else None
        text = sanitize_text(obs.text_sanitized, max_len=4000)
        if row is None:
            session.add(
                Observation(
                    id=obs.id,
                    case_id=case_id,
                    run_id=None,
                    source_artifact_id=obs.source_artifact_id,
                    locator=locator,
                    fact_kind=obs.fact_kind,
                    text_sanitized=text,
                    confidence_class=obs.confidence_class,
                    extractor=obs.extractor[:100],
                    data=obs.data,
                )
            )
        elif row.case_id == case_id:
            row.locator = locator
            row.text_sanitized = text
            row.fact_kind = obs.fact_kind
            row.confidence_class = obs.confidence_class
            row.extractor = obs.extractor[:100]
            row.data = obs.data
        else:  # pragma: no cover - ids are derived from the case id
            continue
        count += 1
    await session.flush()
    return count


# ------------------------------------------------------------------------------------------ build (worker)
@dataclass
class _Rendered:
    keyframes: dict[str, bytes] = field(default_factory=dict)
    diffs: dict[str, bytes] = field(default_factory=dict)
    overlays: dict[str, bytes] = field(default_factory=dict)


def _read_file(path: str | None) -> bytes | None:
    if not path:
        return None
    file = Path(path)
    return file.read_bytes() if file.is_file() else None


def _collect(timeline: VisualTimeline) -> _Rendered:
    rendered = _Rendered()
    for frame in timeline.frames:
        if frame.kind == "keyframe" and (data := _read_file(frame.image_path)) is not None:
            rendered.keyframes[frame.id] = data
    for diff in timeline.differences:
        if (data := _read_file(diff.diff_image_path)) is not None:
            rendered.diffs[diff.id] = data
    for overlay in timeline.overlays:
        if (data := _read_file(overlay.path)) is not None:
            rendered.overlays[overlay.frame_id] = data
    return rendered


def _run_build(
    case_id: str,
    inputs: list[Any],
    out_dir: Path,
    limits: UploadLimits,
    corrections: Sequence[ManualCorrection],
    groundings: Sequence[GroundingQuery],
) -> tuple[VisualTimeline, _Rendered]:
    m = media()
    timeline: VisualTimeline = m.build_visual_timeline(
        case_id=case_id, inputs=inputs, out_dir=out_dir, limits=limits, render=False
    )
    known_frames = {f.id for f in timeline.frames}
    timeline.groundings = [
        m.ground(timeline, q) for q in groundings if q.frame_id is None or q.frame_id in known_frames
    ]
    known = {o.id for o in timeline.observations}
    kept = [c for c in corrections if c.observation_id in known]
    if len(kept) < len(corrections):
        timeline.notes.append(f"{len(corrections) - len(kept)} earlier correction(s) no longer match an OCR line")
    if kept:
        timeline = m.apply_corrections(timeline, kept)
    timeline = m.refresh_overlays(timeline, out_dir, limits=limits)
    return timeline, _collect(timeline)


async def build(database: Any, ports: Ports, *, tmp_root: Path, case_id: str, key: str) -> str:
    """Worker side of ``case.visual_timeline.build``; returns ``READY``, ``FAILED`` or ``superseded``.

    Earlier human corrections and recorded grounding queries are re-applied to the rebuilt timeline."""
    async with database.session() as session:
        record = await get_record(session, case_id)
        case = await session.get(Case, case_id)
        if record is None or case is None or record.evidence_key != key:
            return "superseded"
        sources = await visual_sources(session, case_id)
        if not sources or evidence_key(sources) != key:
            return "superseded"
        project = await session.get(Project, case.project_id)
        policy = ProjectPolicy.model_validate(project.policy if project is not None else {})
        previous = timeline_of(record)
        corrections = list(previous.corrections) if previous is not None else []
        queries = [g.query for g in previous.groundings] if previous is not None else []
        created_by = record.requested_by or case.created_by
        wanted = [(a.id, a.role, a.media_type, to_ref(a)) for a in sources]
    store = artifacts.require_store(ports)
    try:
        with scratch(tmp_root) as root:
            inputs = []
            for index, (artifact_id, role, media_type, ref) in enumerate(wanted):
                target = root / "evidence" / f"source-{index:03d}{_EXTENSIONS.get(media_type, '.bin')}"
                target.parent.mkdir(parents=True, exist_ok=True)
                await asyncio.to_thread(target.write_bytes, await store.read_bytes(ref))
                inputs.append(
                    media().VisualInput(artifact_id=artifact_id, role=role, path=target, media_type=media_type)
                )
            timeline, rendered = await asyncio.to_thread(
                _run_build, case_id, inputs, root / "out", policy.uploads, corrections, queries
            )
    except Exception as exc:  # a derived view: record why it failed instead of retrying forever
        log.warning("visual timeline build failed", extra={"case_id": case_id, "error": type(exc).__name__})
        async with database.transaction() as session:
            record = await get_record(session, case_id)
            if record is not None and record.evidence_key == key:
                left = MAX_BUILD_ATTEMPTS - record.attempts
                record.status = FAILED
                record.reason = f"visual timeline build failed ({type(exc).__name__}); " + (
                    f"reading the timeline again retries it ({left} attempt(s) left)"
                    if left > 0
                    else "no attempts left for this evidence: check the worker's media tools "
                    "(python -m bugclone_media tools); new or changed visual evidence starts a new build"
                )
        return FAILED
    async with database.transaction() as session:
        record = await get_record(session, case_id)
        case = await session.get(Case, case_id)
        if record is None or case is None or record.evidence_key != key:
            return "superseded"
        by_id = {a.id: a for a in await visual_sources(session, case_id)}
        current = timeline_of(record)
        known = {o.id for o in timeline.observations}
        late = [
            c
            for c in (current.corrections if current is not None else [])
            if c not in corrections and c.observation_id in known
        ]
        if late:
            timeline = media().apply_corrections(timeline, late)
            timeline.notes.append(
                f"{len(late)} correction(s) arrived during the build; POST overlays to refresh their images"
            )
        timeline = await _store_rendered(session, ports, case, timeline, rendered, by_id, created_by)
        await persist_observations(session, case_id, timeline)
        await save(session, ports=ports, case=case, record=record, timeline=timeline, created_by=created_by)
        record.status = READY
        record.reason = None
    return READY


async def _store_rendered(
    session: AsyncSession,
    ports: Ports,
    case: Case,
    timeline: VisualTimeline,
    rendered: _Rendered,
    by_id: dict[str, Artifact],
    created_by: str,
) -> VisualTimeline:
    timeline = timeline.model_copy(deep=True)
    frames = {f.id: f for f in timeline.frames}
    for frame in timeline.frames:
        if frame.kind != "keyframe":
            frame.image_artifact_id = frame.artifact_id
            continue
        data = rendered.keyframes.get(frame.id)
        source = by_id.get(frame.artifact_id)
        if data is not None and source is not None:
            stored = await store_png(
                session, ports=ports, case=case, data=data, kind="visual_keyframe", sources=[source],
                created_by=created_by, name=f"{Path(frame.image_path).stem}.png",
            )  # fmt: skip
            frame.image_artifact_id = stored.id
    for diff in timeline.differences:
        data = rendered.diffs.get(diff.id)
        pair = [a for a in (by_id.get(diff.expected.artifact_id), by_id.get(diff.actual.artifact_id)) if a]
        if data is not None and pair:
            stored = await store_png(
                session, ports=ports, case=case, data=data, kind="visual_diff", sources=pair,
                created_by=created_by, name="visual-diff.png",
            )  # fmt: skip
            diff.diff_artifact_id = stored.id
    for overlay in timeline.overlays:
        data = rendered.overlays.get(overlay.frame_id)
        frame = frames.get(overlay.frame_id)
        source = by_id.get(frame.artifact_id) if frame is not None else None
        if data is not None and source is not None:
            stored = await store_png(
                session, ports=ports, case=case, data=data, kind="visual_overlay", sources=[source],
                created_by=created_by, name="visual-overlay.png",
            )  # fmt: skip
            overlay.artifact_id = stored.id
    return timeline


# ------------------------------------------------------------------------------------------ API steps
def require_ready(record: VisualTimelineRecord | None) -> tuple[VisualTimelineRecord, VisualTimeline]:
    timeline = timeline_of(record)
    if record is None or timeline is None:
        raise ConflictError(
            "the visual timeline is not built yet; GET /api/v1/cases/{case_id}/visual-timeline queues the build",
            details={"status": record.status if record is not None else NOT_BUILT},
        )
    return record, timeline


def _replayed(record: VisualTimelineRecord, key: str | None, request_hash: str) -> dict[str, Any] | None:
    if key is None:
        return None
    seen = (record.requests or {}).get(key)
    if not isinstance(seen, dict):
        return None
    if seen.get("hash") != request_hash:
        raise IdempotencyConflictError("idempotency key was already used for a different visual laboratory request")
    return seen


def _remember(record: VisualTimelineRecord, key: str | None, request_hash: str, result: Any = None) -> None:
    if key is None:
        return
    requests = dict(record.requests or {})
    requests.pop(key, None)
    requests[key] = {"hash": request_hash, **({"result": result} if result is not None else {})}
    record.requests = dict(list(requests.items())[-MAX_REMEMBERED_REQUESTS:])


async def ground(
    session: AsyncSession,
    *,
    ports: Ports,
    case: Case,
    record: VisualTimelineRecord | None,
    body: GroundingRequest,
    record_it: bool,
    created_by: str,
) -> GroundingResultOut:
    """Locate a text and/or selector on the timeline; ``record_it`` appends it to the stored groundings
    (replacing an earlier identical query), so later overlays and rebuilds show it."""
    record, timeline = require_ready(record)
    if body.frame_id is not None and all(f.id != body.frame_id for f in timeline.frames):
        raise NotFoundError("frame not found in the visual timeline", details={"frame_id": body.frame_id})
    query = GroundingQuery(text=body.text, selector=body.selector, frame_id=body.frame_id)
    result = media().ground(timeline, query)
    if record_it:
        kept = [g for g in timeline.groundings if g.query != query][-(MAX_GROUNDINGS - 1) :]
        timeline.groundings = [*kept, result]
        await save(session, ports=ports, case=case, record=record, timeline=timeline, created_by=created_by)
    return GroundingResultOut(**result.model_dump(), case_id=timeline.case_id, recorded=record_it)


async def correct(
    session: AsyncSession,
    *,
    ports: Ports,
    case: Case,
    record: VisualTimelineRecord | None,
    body: ManualCorrectionCreate,
    author: str,
    policy: ProjectPolicy,
    redactor: TextRedactor,
    tmp_root: Path,
) -> tuple[VisualTimelineRecord, bool]:
    """Apply a human correction, refresh the overlays and store the reviewed observations; ``(record, created)``.

    Replaced text and the reason go through the deployment's privacy redactor first."""
    record, timeline = require_ready(record)
    request_hash = content_hash(body.model_dump(mode="json", exclude={"idempotency_key"}))
    if _replayed(record, body.idempotency_key, request_hash) is not None:
        return record, False
    if all(o.id != body.observation_id for o in timeline.observations):
        raise NotFoundError(
            "observation not found in the visual timeline", details={"observation_id": body.observation_id}
        )
    correction = ManualCorrection(
        observation_id=body.observation_id,
        action=body.action,
        author=author,
        text=redactor(body.text)[0][:4000] if body.text is not None else None,
        bbox=body.bbox,
        reason=sanitize_text(redactor(body.reason)[0], max_len=500) if body.reason else "",
    )
    m = media()
    try:
        corrected: VisualTimeline = m.apply_corrections(timeline, [correction])
    except (KeyError, ValueError) as exc:
        raise ValidationFailedError("the correction cannot be applied", details={"reason": type(exc).__name__}) from exc
    frames = {f.id: f for f in corrected.frames}
    with scratch(tmp_root) as root:
        work = await materialize(session, ports, corrected, overlay_frame_ids(corrected), root)
        refreshed: VisualTimeline = await asyncio.to_thread(m.refresh_overlays, work, root, limits=policy.uploads)
        rendered = await asyncio.to_thread(_collect, refreshed.model_copy(update={"frames": [], "differences": []}))
    overlays: list[Overlay] = []
    for overlay in refreshed.overlays:
        data = rendered.overlays.get(overlay.frame_id)
        if data is None:
            continue
        _, source = await frame_artifacts(session, frames[overlay.frame_id])
        stored = await store_png(
            session, ports=ports, case=case, data=data, kind="visual_overlay", sources=[source],
            created_by=author, name="visual-overlay.png",
        )  # fmt: skip
        overlays.append(overlay.model_copy(update={"artifact_id": stored.id}))
    corrected.overlays = overlays
    await persist_observations(session, case.id, corrected)
    await save(session, ports=ports, case=case, record=record, timeline=corrected, created_by=author)
    _remember(record, body.idempotency_key, request_hash)
    await session.flush()
    return record, True


def _overlay_boxes(timeline: VisualTimeline, frame: TimelineFrame) -> list[tuple[Box, str]]:
    boxes: list[tuple[Box, str]] = []
    for obs in timeline.active_observations():
        if obs.frame_id == frame.id and obs.bbox is not None:
            boxes.append((obs.bbox, "manual" if obs.status != "auto" else "ocr"))
    for grounding in timeline.groundings:
        boxes.extend((match.bbox, "grounding") for match in grounding.matches if match.frame_id == frame.id)
    for diff in timeline.differences:
        if diff.actual_frame_id == frame.id:
            boxes.extend((region, "difference") for region in diff.regions)
    return boxes


def _frame_masks(timeline: VisualTimeline, frame: TimelineFrame, extra: Sequence[NormalizedBox]) -> list[Box]:
    masks: list[Box] = list(extra)
    for diff in timeline.differences:
        if frame.id in (diff.expected_frame_id, diff.actual_frame_id):
            masks.extend(diff.masks)
    return list(dict.fromkeys(masks))


def _render(
    timeline: VisualTimeline,
    frame_ids: Sequence[str],
    masks: Sequence[NormalizedBox],
    out_dir: Path,
    limits: UploadLimits,
) -> list[tuple[Overlay, bytes]]:
    m = media()
    out: list[tuple[Overlay, bytes]] = []
    wanted = set(frame_ids)
    for frame in timeline.frames:
        if frame.id not in wanted:
            continue
        boxes = _overlay_boxes(timeline, frame)
        path = out_dir / "overlays" / f"overlay-{len(out):04d}.png"
        m.render_overlay(Path(frame.image_path), boxes, path, masks=_frame_masks(timeline, frame, masks), limits=limits)
        overlay = Overlay(frame_id=frame.id, path=path.name, boxes=len(boxes), legend=dict(LEGEND))
        out.append((overlay, path.read_bytes()))
    return out


def public_difference(diff: VisualDifference) -> VisualDifference:
    return diff.model_copy(update={"diff_image_path": _file_name(diff.diff_image_path)})


async def overlays(
    session: AsyncSession,
    *,
    ports: Ports,
    case: Case,
    record: VisualTimelineRecord | None,
    body: OverlayRequest,
    policy: ProjectPolicy,
    created_by: str,
    tmp_root: Path,
) -> tuple[OverlayOut, bool]:
    """Render overlays of the requested frames (empty = every frame, at most ``MAX_OVERLAYS_PER_REQUEST``),
    after an optional expected/actual comparison; ``(result, created)``."""
    record, timeline = require_ready(record)
    request_hash = content_hash(body.model_dump(mode="json", exclude={"idempotency_key"}))
    replay = _replayed(record, body.idempotency_key, request_hash)
    if replay is not None and isinstance(replay.get("result"), dict):
        return OverlayOut.model_validate(replay["result"]), False
    frames = {f.id: f for f in timeline.frames}
    compared = [body.compare.expected_frame_id, body.compare.actual_frame_id] if body.compare is not None else []
    unknown = [f for f in [*body.frame_ids, *compared] if f not in frames]
    if unknown:
        raise NotFoundError("frame not found in the visual timeline", details={"frame_ids": unknown[:10]})
    notes: list[str] = []
    selected = list(dict.fromkeys(body.frame_ids)) or list(frames)
    if len(selected) > MAX_OVERLAYS_PER_REQUEST:
        notes.append(
            f"{len(selected) - MAX_OVERLAYS_PER_REQUEST} frame(s) beyond {MAX_OVERLAYS_PER_REQUEST} were not "
            "rendered; pass frame_ids"
        )
        selected = selected[:MAX_OVERLAYS_PER_REQUEST]
    new_difference: VisualDifference | None = None
    with scratch(tmp_root) as root:
        work = await materialize(session, ports, timeline, list(dict.fromkeys([*selected, *compared])), root)
        if body.compare is not None:
            expected = frames[body.compare.expected_frame_id]
            actual = frames[body.compare.actual_frame_id]
            difference: VisualDifference = await asyncio.to_thread(
                media().compare_frames,
                case.id,
                work.frame(expected.id),
                work.frame(actual.id),
                out_dir=root,
                masks=list(body.compare.masks),
                threshold=body.compare.threshold,
                limits=policy.uploads,
                observations=work.active_observations(),
            )
            diff_bytes = await asyncio.to_thread(_read_file, difference.diff_image_path)
            if diff_bytes is not None and difference.identical is False:
                pair = [(await frame_artifacts(session, frame))[1] for frame in (expected, actual)]
                stored = await store_png(
                    session, ports=ports, case=case, data=diff_bytes, kind="visual_diff", sources=pair,
                    created_by=created_by, name="visual-diff.png",
                )  # fmt: skip
                difference.diff_artifact_id = stored.id
            if not difference.comparable:
                notes.append(difference.reason or "the frames are not comparable (never resized)")
            difference = public_difference(difference)
            new_difference = difference
            work.differences = [d for d in work.differences if d.id != difference.id] + [difference]
            timeline.differences = [d for d in timeline.differences if d.id != difference.id] + [difference]
        rendered = await asyncio.to_thread(_render, work, selected, list(body.masks), root, policy.uploads)
        produced: list[Overlay] = []
        for overlay, data in rendered:
            _, source = await frame_artifacts(session, frames[overlay.frame_id])
            stored = await store_png(
                session, ports=ports, case=case, data=data, kind="visual_overlay", sources=[source],
                created_by=created_by, name="visual-overlay.png",
            )  # fmt: skip
            produced.append(overlay.model_copy(update={"artifact_id": stored.id}))
    by_frame = {o.frame_id: o for o in produced}
    timeline.overlays = [o for o in timeline.overlays if o.frame_id not in by_frame] + produced
    if new_difference is not None:
        differences = [new_difference]
    else:
        shown = set(selected)
        differences = [
            public_difference(d) for d in timeline.differences if {d.expected_frame_id, d.actual_frame_id} & shown
        ]
    out = OverlayOut(case_id=case.id, overlays=produced, differences=differences, notes=notes)
    await save(session, ports=ports, case=case, record=record, timeline=timeline, created_by=created_by)
    _remember(record, body.idempotency_key, request_hash, out.model_dump(mode="json"))
    await session.flush()
    return out, True
