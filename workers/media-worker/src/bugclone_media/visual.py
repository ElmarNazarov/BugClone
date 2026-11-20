"""Visual laboratory backend (FP-09; Master §8.2 steps 3-5).

:func:`build_visual_timeline` turns a case's visual evidence into a :class:`VisualTimeline`:

* **frames** - reference screenshots (expected) first, then screenshots and video keyframes ordered by
  capture time (``captured_ms`` + keyframe time), each with an evidence link (artifact id + locator);
* **OCR observations** - sanitized text lines with normalized ``(x0, y0, x1, y1)`` boxes per frame;
* **DOM correlation** - OCR lines mapped to elements of a ``dom_snapshot`` artifact (selector + line);
* **grounding** - the region of an expected text or a DOM selector (:func:`ground`);
* **expected / actual / difference** - deterministic pixel comparison (:func:`compare_images`) with
  dynamic-region masks, difference regions and OCR text differences;
* **overlays** - PNG copies of frames with OCR boxes, grounding matches, difference regions and masks;
* **manual correction** - human confirm/reject/replace text/set box (:func:`apply_corrections`).

Every observation carries an :class:`EvidenceLink`. OCR text is never ``CONFIRMED`` by the tool; only
a human correction may confirm it. Missing tools give honest ``BLOCKED`` capability entries. Nothing
here decides a verdict: the oracle does.
"""

from __future__ import annotations

import hashlib
import math
import re
import uuid
from collections.abc import Iterable, Sequence
from pathlib import Path
from typing import Any, Literal

from PIL import Image, ImageDraw
from pydantic import BaseModel, Field, field_validator

from bugclone_domain.enums import ArtifactRole, ConfidenceClass, FactKind, SupportLevel
from bugclone_domain.models.common import Locator
from bugclone_domain.models.evidence import Observation
from bugclone_domain.models.platform import CapabilityReport
from bugclone_domain.models.policy import UploadLimits
from bugclone_media.dom import DomElement, normalize_text, parse_dom_snapshot, select_elements
from bugclone_media.errors import MediaRejectedError
from bugclone_media.images import compare_images, open_image
from bugclone_media.models import OcrWord
from bugclone_media.ocr import ocr_image
from bugclone_media.tools import REMEDIATION
from bugclone_media.video import extract_keyframes, probe_video
from bugclone_privacy import redact_text

TIMELINE_SCHEMA: Literal["bugclone.visual-timeline.v1"] = "bugclone.visual-timeline.v1"
VISUAL_NAMESPACE = uuid.UUID("0b8f8b6e-7a52-5d0e-9d7c-76697375616c")
OCR_LIKELY = 0.85
MAX_FRAMES = 400
DEFAULT_MAX_OCR_FRAMES = 60
MAX_DIFFERENCES = 20
MAX_DOM_MATCHES_PER_LINE = 3
GROUND_MIN_SCORE = 0.6
MAX_GROUNDING_MATCHES = 50
TEXT_PAIR_IOU = 0.3

Box = tuple[float, float, float, float]
FrameKind = Literal["reference", "screenshot", "keyframe"]
VISUAL_ROLES = frozenset(
    {ArtifactRole.SCREENSHOT, ArtifactRole.REFERENCE_SCREENSHOT, ArtifactRole.VIDEO, ArtifactRole.DOM_SNAPSHOT}
)

# Overlay colours (RGBA): OCR lines, grounding, differences, masks.
_COLORS: dict[str, tuple[int, int, int, int]] = {
    "ocr": (30, 110, 255, 255),
    "grounding": (0, 170, 60, 255),
    "difference": (230, 20, 20, 255),
    "mask": (120, 120, 120, 160),
    "manual": (200, 0, 200, 255),
}


def _box(value: Sequence[float]) -> Box:
    if len(value) != 4:
        raise ValueError("a box needs four coordinates (x0, y0, x1, y1)")
    x0, y0, x1, y1 = (float(v) for v in value)
    if not all(math.isfinite(v) and 0.0 <= v <= 1.0 for v in (x0, y0, x1, y1)) or x0 > x1 or y0 > y1:
        raise ValueError("box must be normalized to [0..1] with x0 <= x1 and y0 <= y1")
    return (round(x0, 6), round(y0, 6), round(x1, 6), round(y1, 6))


# ------------------------------------------------------------------------------------------ models


class EvidenceLink(BaseModel):
    """Where an observation comes from: the artifact and an exact locator into it (FR-08)."""

    artifact_id: str
    role: str
    locator: Locator


class VisualInput(BaseModel):
    """One validated piece of visual evidence of a case.

    ``captured_ms`` places the artifact on the case timeline (for example the ``relative_ms`` of the
    capture event that produced a screenshot); without it the input order is used.
    """

    artifact_id: str = Field(min_length=1, max_length=200)
    role: ArtifactRole
    path: Path
    media_type: str
    captured_ms: int | None = Field(default=None, ge=0)
    label: str | None = Field(default=None, max_length=200)

    @field_validator("role")
    @classmethod
    def _visual_role(cls, value: ArtifactRole) -> ArtifactRole:
        if value not in VISUAL_ROLES:
            raise ValueError(f"role {value.value} is not visual evidence ({sorted(r.value for r in VISUAL_ROLES)})")
        return value


class TimelineFrame(BaseModel):
    id: str
    artifact_id: str
    kind: FrameKind
    time_ms: int | None = None
    frame_index: int | None = None
    width: int
    height: int
    image_path: str
    evidence: EvidenceLink
    ocr_status: str | None = None
    label: str | None = None


class VisualObservation(BaseModel):
    """An observation on a frame. ``status`` tracks manual review (FP-09 manual correction)."""

    id: str
    frame_id: str
    kind: Literal["ocr_text", "dom_element"]
    text_sanitized: str = Field(max_length=4000)
    bbox: Box | None = None
    confidence: float | None = None
    confidence_class: ConfidenceClass = ConfidenceClass.UNCERTAIN
    evidence: EvidenceLink
    status: Literal["auto", "confirmed", "rejected", "corrected"] = "auto"
    word_boxes: list[OcrWord] = Field(default_factory=list, description="per-word boxes (empty after a correction)")
    data: dict[str, Any] = Field(default_factory=dict)


class DomMatch(BaseModel):
    observation_id: str
    element: DomElement
    evidence: EvidenceLink
    score: float
    match: Literal["exact", "contains", "tokens"]


class GroundingQuery(BaseModel):
    """Expected text and/or a DOM selector to locate; ``frame_id`` restricts the search to one frame."""

    text: str | None = Field(default=None, max_length=500)
    selector: str | None = Field(default=None, max_length=300)
    frame_id: str | None = Field(default=None, max_length=300)

    @field_validator("selector")
    @classmethod
    def _one(cls, value: str | None) -> str | None:
        return value.strip() if value else value


class GroundingMatch(BaseModel):
    frame_id: str
    bbox: Box
    score: float
    matched_text: str
    observation_ids: list[str]
    evidence: EvidenceLink
    element: DomElement | None = None


class GroundingResult(BaseModel):
    query: GroundingQuery
    status: Literal["FOUND", "AMBIGUOUS", "NOT_FOUND", "BLOCKED"]
    matches: list[GroundingMatch] = Field(default_factory=list)
    reason: str | None = None


class TextDifference(BaseModel):
    kind: Literal["changed", "missing", "extra"]
    expected: str | None = None
    actual: str | None = None
    expected_bbox: Box | None = None
    actual_bbox: Box | None = None


class VisualDifference(BaseModel):
    """Expected (reference) vs actual frame: pixel regions and OCR text differences."""

    id: str
    expected_frame_id: str
    actual_frame_id: str
    expected: EvidenceLink
    actual: EvidenceLink
    comparable: bool
    identical: bool | None = None
    diff_ratio: float | None = None
    differing_pixels: int | None = None
    compared_pixels: int | None = None
    threshold: int = 0
    regions: list[Box] = Field(default_factory=list)
    masks: list[Box] = Field(default_factory=list)
    text_differences: list[TextDifference] = Field(default_factory=list)
    diff_image_path: str | None = None
    reason: str | None = None


class Overlay(BaseModel):
    frame_id: str
    path: str
    boxes: int
    legend: dict[str, str] = Field(default_factory=dict)


class ManualCorrection(BaseModel):
    """A human review of one observation (FP-09 manual correction). ``author`` is a principal id."""

    observation_id: str
    action: Literal["confirm", "reject", "replace_text", "set_bbox"]
    author: str = Field(min_length=1, max_length=200)
    text: str | None = Field(default=None, max_length=4000)
    bbox: Box | None = None
    reason: str = Field(default="", max_length=500)

    @field_validator("bbox")
    @classmethod
    def _normalized(cls, value: Box | None) -> Box | None:
        return _box(value) if value is not None else None


class VisualTimeline(BaseModel):
    schema_version: Literal["bugclone.visual-timeline.v1"] = TIMELINE_SCHEMA
    case_id: str
    frames: list[TimelineFrame] = Field(default_factory=list)
    observations: list[VisualObservation] = Field(default_factory=list)
    dom_elements: list[DomElement] = Field(default_factory=list)
    dom_artifact_id: str | None = None
    dom_matches: list[DomMatch] = Field(default_factory=list)
    groundings: list[GroundingResult] = Field(default_factory=list)
    differences: list[VisualDifference] = Field(default_factory=list)
    overlays: list[Overlay] = Field(default_factory=list)
    corrections: list[ManualCorrection] = Field(default_factory=list)
    capabilities: list[CapabilityReport] = Field(default_factory=list)
    notes: list[str] = Field(default_factory=list)
    truncated: bool = False

    def frame(self, frame_id: str) -> TimelineFrame:
        for frame in self.frames:
            if frame.id == frame_id:
                return frame
        raise KeyError(frame_id)

    def active_observations(self) -> list[VisualObservation]:
        return [o for o in self.observations if o.status != "rejected"]


# ------------------------------------------------------------------------------------------ helpers


def _obs_id(case_id: str, *parts: object) -> str:
    return str(uuid.uuid5(VISUAL_NAMESPACE, "|".join([case_id, *(str(p) for p in parts)])))


def _norm(text: str) -> str:
    lowered = normalize_text(text).lower()
    return re.sub(r"^[^\w]+|[^\w]+$", "", lowered)


def _tokens(text: str) -> list[str]:
    return re.findall(r"\w+", text.lower())


def _contiguous(needle: Sequence[str], hay: Sequence[str]) -> int | None:
    size = len(needle)
    for start in range(len(hay) - size + 1):
        if list(hay[start : start + size]) == list(needle):
            return start
    return None


def _text_score(query: str, candidate: str) -> tuple[float, Literal["exact", "contains", "tokens"]] | None:
    """Deterministic text similarity: exact, token-contiguous containment, then token overlap."""
    q, c = _norm(query), _norm(candidate)
    if not q or not c:
        return None
    if q == c:
        return 1.0, "exact"
    qt, ct = _tokens(q), _tokens(c)
    if not qt or not ct:
        return None
    if qt == ct:
        return 0.98, "exact"
    if _contiguous(qt, ct) is not None:
        return round(0.6 + 0.35 * len(qt) / len(ct), 4), "contains"
    if _contiguous(ct, qt) is not None:
        return round(0.5 * len(ct) / len(qt), 4), "contains"
    overlap = len(set(qt) & set(ct)) / len(set(qt) | set(ct))
    return (round(overlap * 0.8, 4), "tokens") if overlap >= 0.5 else None


def _narrow(obs: VisualObservation, query: str) -> Box | None:
    """Box of the words of ``obs`` that spell ``query`` (token-contiguous), if word boxes are known."""
    if not obs.word_boxes:
        return None
    flat: list[tuple[str, int]] = []
    for index, word in enumerate(obs.word_boxes):
        flat.extend((token, index) for token in _tokens(word.text))
    needle = _tokens(query)
    start = _contiguous(needle, [token for token, _ in flat]) if needle else None
    if start is None:
        return None
    first, last = flat[start][1], flat[start + len(needle) - 1][1]
    return _union(_box(w.bbox) for w in obs.word_boxes[first : last + 1])


def _union(boxes: Iterable[Box]) -> Box:
    items = list(boxes)
    return (
        min(b[0] for b in items),
        min(b[1] for b in items),
        max(b[2] for b in items),
        max(b[3] for b in items),
    )


def _iou(a: Box, b: Box) -> float:
    ix = max(0.0, min(a[2], b[2]) - max(a[0], b[0]))
    iy = max(0.0, min(a[3], b[3]) - max(a[1], b[1]))
    inter = ix * iy
    area = (a[2] - a[0]) * (a[3] - a[1]) + (b[2] - b[0]) * (b[3] - b[1]) - inter
    return inter / area if area > 0 else 0.0


def _link(artifact_id: str, role: ArtifactRole | str, **locator: Any) -> EvidenceLink:
    role_value = role.value if isinstance(role, ArtifactRole) else role
    return EvidenceLink(artifact_id=artifact_id, role=role_value, locator=Locator(artifact_id=artifact_id, **locator))


def _frame_link(frame: TimelineFrame, bbox: Box | None = None) -> EvidenceLink:
    """Evidence link of a frame, optionally narrowed to a region (screenshots: ``bbox`` locator;
    keyframes keep the ``frame`` locator with its index and time plus the box)."""
    update: dict[str, Any] = {}
    if bbox is not None:
        update["bbox"] = bbox
        if frame.evidence.locator.kind == "whole":
            update["kind"] = "bbox"
    locator = frame.evidence.locator.model_copy(update=update)
    return EvidenceLink(artifact_id=frame.artifact_id, role=frame.evidence.role, locator=locator)


def _capability(component: str, status: str, reason: str | None, remediation: str | None) -> CapabilityReport:
    level = SupportLevel.SUPPORTED if status == "OK" else SupportLevel.BLOCKED
    return CapabilityReport(
        component=component, level=level, detail=reason or f"{component} {status}", remediation=remediation
    )


# ------------------------------------------------------------------------------------------ frames


def _image_frame(item: VisualInput, limits: UploadLimits) -> TimelineFrame:
    with open_image(item.path, limits=limits) as image:
        width, height = image.size
    kind: FrameKind = "reference" if item.role is ArtifactRole.REFERENCE_SCREENSHOT else "screenshot"
    return TimelineFrame(
        id=item.artifact_id,
        artifact_id=item.artifact_id,
        kind=kind,
        time_ms=item.captured_ms,
        width=width,
        height=height,
        image_path=str(Path(item.path).resolve()),
        evidence=_link(item.artifact_id, item.role, kind="whole"),
        label=item.label,
    )


def _video_frames(
    item: VisualInput, out_dir: Path, limits: UploadLimits, notes: list[str], caps: dict[str, CapabilityReport]
) -> tuple[list[TimelineFrame], bool]:
    try:
        meta = probe_video(item.path, item.media_type)
    except MediaRejectedError as exc:
        notes.append(f"video {item.artifact_id} could not be probed ({exc.reason_code})")
        return [], False
    target = out_dir / "frames" / hashlib.sha256(item.artifact_id.encode()).hexdigest()[:16]
    target.mkdir(parents=True, exist_ok=True)
    for stale in target.glob("frame_*.png"):  # our own output of an earlier build of this timeline
        if stale.is_file() and not stale.is_symlink():
            stale.unlink()
    result = extract_keyframes(item.path, target, limits=limits, duration_s=meta.get("duration_s"))
    caps.setdefault(
        "ffmpeg", _capability("ffmpeg", result.status, result.reason or result.tool_mode, result.remediation)
    )
    if result.status != "OK":
        notes.append(f"keyframes of video {item.artifact_id} not extracted: {result.status} ({result.reason})")
        return [], False
    base = item.captured_ms or 0
    frames = []
    for frame in result.frames:
        if frame.width is None or frame.height is None:
            continue
        time_ms = base + frame.time_ms if frame.time_ms is not None else None
        frames.append(
            TimelineFrame(
                id=f"{item.artifact_id}#f{frame.index}",
                artifact_id=item.artifact_id,
                kind="keyframe",
                time_ms=time_ms,
                frame_index=frame.index,
                width=frame.width,
                height=frame.height,
                image_path=frame.path,
                evidence=_link(
                    item.artifact_id, item.role, kind="frame", frame_index=frame.index, start_ms=frame.time_ms
                ),
                label=item.label,
            )
        )
    return frames, result.truncated


def _order(frames: list[tuple[int, TimelineFrame]]) -> list[TimelineFrame]:
    refs = [f for _, f in frames if f.kind == "reference"]
    actual = [(i, f) for i, f in frames if f.kind != "reference"]
    actual.sort(key=lambda p: (p[1].time_ms is None, p[1].time_ms or 0, p[0], p[1].frame_index or 0))
    return refs + [f for _, f in actual]


# ------------------------------------------------------------------------------------------ OCR


def _ocr_frame(
    case_id: str,
    frame: TimelineFrame,
    *,
    language: str,
    limits: UploadLimits,
    canaries: Sequence[str],
    sensitive_values: Sequence[str],
    caps: dict[str, CapabilityReport],
) -> list[VisualObservation]:
    result = ocr_image(
        Path(frame.image_path), language=language, limits=limits, canaries=canaries, sensitive_values=sensitive_values
    )
    frame.ocr_status = result.status
    caps.setdefault(
        "tesseract", _capability("tesseract", result.status, result.reason or result.tool_mode, result.remediation)
    )
    if result.status != "OK":
        return []
    out: list[VisualObservation] = []
    for index, line in enumerate(result.lines):
        if not line.text_sanitized.strip():
            continue
        out.append(
            VisualObservation(
                id=_obs_id(case_id, "ocr", frame.id, index),
                frame_id=frame.id,
                kind="ocr_text",
                text_sanitized=line.text_sanitized,
                bbox=_box(line.bbox),
                confidence=line.confidence,
                confidence_class=ConfidenceClass.LIKELY if line.confidence >= OCR_LIKELY else ConfidenceClass.UNCERTAIN,
                evidence=_frame_link(frame, _box(line.bbox)),
                word_boxes=line.word_boxes,
                data={
                    "extractor": f"tesseract {result.tool_version or ''}".strip(),
                    "language": result.language,
                    "words": line.words,
                    "tool_mode": result.tool_mode,
                },
            )
        )
    return out


# ------------------------------------------------------------------------------------------ DOM


def correlate_dom(
    observations: Sequence[VisualObservation], elements: Sequence[DomElement], dom_artifact_id: str
) -> list[DomMatch]:
    """Map OCR lines to DOM elements by visible text (exact, contained, token overlap).

    For each line the most specific elements win (highest score, then shortest text, deepest node).
    """
    candidates = [e for e in elements if e.text_sanitized]
    matches: list[DomMatch] = []
    for obs in observations:
        if obs.kind != "ocr_text" or obs.status == "rejected":
            continue
        scored: list[tuple[float, int, int, DomElement, str]] = []
        for element in candidates:
            hit = _text_score(obs.text_sanitized, element.text_sanitized)
            if hit is None or hit[0] < 0.5:
                continue
            scored.append((hit[0], len(element.text_sanitized), -element.depth, element, hit[1]))
        scored.sort(key=lambda s: (-s[0], s[1], s[2], s[3].index))
        for score, _, _, element, kind in scored[:MAX_DOM_MATCHES_PER_LINE]:
            matches.append(
                DomMatch(
                    observation_id=obs.id,
                    element=element,
                    evidence=_link(dom_artifact_id, ArtifactRole.DOM_SNAPSHOT, kind="line", line=element.line),
                    score=score,
                    match=kind,
                )
            )
    return matches


# ------------------------------------------------------------------------------------------ grounding


def _ground_text(timeline: VisualTimeline, text: str, frame_id: str | None = None) -> list[GroundingMatch]:
    by_frame: dict[str, list[VisualObservation]] = {}
    for obs in timeline.active_observations():
        if frame_id is not None and obs.frame_id != frame_id:
            continue
        if obs.kind == "ocr_text" and obs.bbox is not None:
            by_frame.setdefault(obs.frame_id, []).append(obs)
    matches: list[GroundingMatch] = []
    query_tokens = _tokens(text)
    for frame_id, lines in by_frame.items():
        frame = timeline.frame(frame_id)
        found_single = False
        for obs in lines:
            hit = _text_score(text, obs.text_sanitized)
            if hit is None or hit[0] < GROUND_MIN_SCORE:
                continue
            found_single = True
            assert obs.bbox is not None
            region = (_narrow(obs, text) if hit[1] == "contains" else None) or obs.bbox
            matches.append(
                GroundingMatch(
                    frame_id=frame_id,
                    bbox=region,
                    score=hit[0],
                    matched_text=obs.text_sanitized,
                    observation_ids=[obs.id],
                    evidence=_frame_link(frame, region),
                )
            )
        if found_single or len(query_tokens) < 2:
            continue
        # Text split over several OCR lines of one frame: all query tokens, in reading order.
        ordered = sorted(lines, key=lambda o: (o.bbox[1], o.bbox[0]) if o.bbox else (0.0, 0.0))
        joined: list[VisualObservation] = []
        remaining = list(query_tokens)
        for obs in ordered:
            line_tokens = _tokens(obs.text_sanitized)
            if remaining and any(t in line_tokens for t in remaining):
                joined.append(obs)
                remaining = [t for t in remaining if t not in line_tokens]
        if joined and not remaining and len(joined) <= 4:
            box = _union(o.bbox for o in joined if o.bbox is not None)
            matches.append(
                GroundingMatch(
                    frame_id=frame_id,
                    bbox=box,
                    score=round(GROUND_MIN_SCORE + 0.05, 4),
                    matched_text=" / ".join(o.text_sanitized for o in joined),
                    observation_ids=[o.id for o in joined],
                    evidence=_frame_link(frame, box),
                )
            )
    matches.sort(key=lambda m: (-m.score, timeline.frames.index(timeline.frame(m.frame_id)), m.bbox[1], m.bbox[0]))
    return matches


def ground(timeline: VisualTimeline, query: GroundingQuery) -> GroundingResult:
    """Find the region of an expected text or of a DOM selector on the timeline's frames.

    A selector is resolved in the DOM snapshot first; the element's visible text is then located by OCR.
    Matches are listed for every frame (best first). ``BLOCKED`` when no frame could be OCR-ed (tool
    missing); ``AMBIGUOUS`` when several selector elements match, or when one frame holds several
    regions with the best score; ``NOT_FOUND`` otherwise.
    """
    if not query.text and not query.selector:
        raise ValueError("a grounding query needs text or a selector")
    if query.frame_id is not None:
        timeline.frame(query.frame_id)  # KeyError for an unknown frame
    ocr_ran = any(f.ocr_status == "OK" for f in timeline.frames if query.frame_id in (None, f.id))
    element: DomElement | None = None
    text = query.text
    if query.selector:
        if not timeline.dom_elements:
            return GroundingResult(query=query, status="NOT_FOUND", reason="no dom_snapshot evidence for this case")
        try:
            selected = select_elements(timeline.dom_elements, query.selector)
        except ValueError as exc:
            return GroundingResult(query=query, status="NOT_FOUND", reason=str(exc))
        if not selected:
            return GroundingResult(query=query, status="NOT_FOUND", reason="no DOM element matches the selector")
        element = selected[0]
        if len(selected) > 1:
            return GroundingResult(
                query=query, status="AMBIGUOUS", reason=f"{len(selected)} DOM elements match the selector"
            )
        if not element.text_sanitized:
            return GroundingResult(
                query=query, status="NOT_FOUND", reason="the element has no visible text to locate in the frames"
            )
        text = element.text_sanitized if not query.text else query.text
    if not ocr_ran:
        return GroundingResult(
            query=query,
            status="BLOCKED",
            reason="no frame was OCR-ed (tesseract unavailable or no frames)",
        )
    assert text is not None
    matches = _ground_text(timeline, text, query.frame_id)
    if element is not None:
        matches = [m.model_copy(update={"element": element}) for m in matches]
    if not matches:
        return GroundingResult(query=query, status="NOT_FOUND", reason="text not found in any OCR line")
    best = matches[0].score
    per_frame: dict[str, int] = {}
    for match in matches:
        if match.score == best:
            per_frame[match.frame_id] = per_frame.get(match.frame_id, 0) + 1
    status: Literal["FOUND", "AMBIGUOUS"] = "AMBIGUOUS" if max(per_frame.values()) > 1 else "FOUND"
    reason = "several regions of one frame match equally well" if status == "AMBIGUOUS" else None
    return GroundingResult(query=query, status=status, matches=matches[:MAX_GROUNDING_MATCHES], reason=reason)


# ------------------------------------------------------------------------------------------ differences


def _text_differences(expected: list[VisualObservation], actual: list[VisualObservation]) -> list[TextDifference]:
    out: list[TextDifference] = []
    used: set[str] = set()
    for exp in expected:
        if exp.bbox is None:
            continue
        best: tuple[float, VisualObservation] | None = None
        for act in actual:
            if act.id in used or act.bbox is None:
                continue
            overlap = _iou(exp.bbox, act.bbox)
            if overlap >= TEXT_PAIR_IOU and (best is None or overlap > best[0]):
                best = (overlap, act)
        if best is None:
            out.append(TextDifference(kind="missing", expected=exp.text_sanitized, expected_bbox=exp.bbox))
            continue
        used.add(best[1].id)
        if _norm(exp.text_sanitized) != _norm(best[1].text_sanitized):
            out.append(
                TextDifference(
                    kind="changed",
                    expected=exp.text_sanitized,
                    actual=best[1].text_sanitized,
                    expected_bbox=exp.bbox,
                    actual_bbox=best[1].bbox,
                )
            )
    for act in actual:
        if act.id not in used and act.bbox is not None:
            out.append(TextDifference(kind="extra", actual=act.text_sanitized, actual_bbox=act.bbox))
    return out


def compare_frames(
    case_id: str,
    expected: TimelineFrame,
    actual: TimelineFrame,
    *,
    out_dir: Path,
    masks: Sequence[Box] = (),
    threshold: int = 0,
    limits: UploadLimits | None = None,
    observations: Sequence[VisualObservation] = (),
) -> VisualDifference:
    """Deterministic expected/actual comparison of two frames (never resized; masks excluded)."""
    masks = [_box(m) for m in masks]
    diff_path = out_dir / "diffs" / f"{_obs_id(case_id, 'diff', expected.id, actual.id)}.png"
    result = compare_images(
        Path(expected.image_path),
        Path(actual.image_path),
        mask=[m for m in masks if m[0] < m[2] and m[1] < m[3]],
        out_diff=diff_path,
        threshold=threshold,
        limits=limits,
    )
    exp_lines = [
        o for o in observations if o.frame_id == expected.id and o.kind == "ocr_text" and o.status != "rejected"
    ]
    act_lines = [o for o in observations if o.frame_id == actual.id and o.kind == "ocr_text" and o.status != "rejected"]
    base = {
        "id": _obs_id(case_id, "difference", expected.id, actual.id),
        "expected_frame_id": expected.id,
        "actual_frame_id": actual.id,
        "expected": expected.evidence,
        "actual": actual.evidence,
        "threshold": threshold,
        "masks": masks,
        "text_differences": _text_differences(exp_lines, act_lines) if exp_lines or act_lines else [],
    }
    if not result.get("comparable"):
        return VisualDifference(
            **base,
            comparable=False,
            reason=f"different dimensions (expected {result.get('expected_size')}, actual {result.get('actual_size')});"
            " frames are never resized",
        )
    regions = [_box(r) for r in result.get("regions", [])]
    return VisualDifference(
        **base,
        comparable=True,
        identical=bool(result.get("identical")),
        diff_ratio=float(result.get("diff_ratio", 0.0)),
        differing_pixels=int(result.get("differing_pixels", 0)),
        compared_pixels=int(result.get("compared_pixels", 0)),
        regions=regions,
        diff_image_path=result.get("diff_path"),
    )


def _pairs(frames: list[TimelineFrame]) -> list[tuple[TimelineFrame, TimelineFrame]]:
    """Each reference with the latest screenshot of the same size (else the latest screenshot, else keyframe)."""
    references = [f for f in frames if f.kind == "reference"]
    screenshots = [f for f in frames if f.kind == "screenshot"]
    keyframes = [f for f in frames if f.kind == "keyframe"]
    pairs: list[tuple[TimelineFrame, TimelineFrame]] = []
    for ref in references:
        same = [f for f in screenshots if (f.width, f.height) == (ref.width, ref.height)]
        same_kf = [f for f in keyframes if (f.width, f.height) == (ref.width, ref.height)]
        candidates = same or screenshots or same_kf or keyframes
        if candidates:
            pairs.append((ref, candidates[-1]))
    return pairs[:MAX_DIFFERENCES]


# ------------------------------------------------------------------------------------------ overlays


def render_overlay(
    image: Path,
    boxes: Sequence[tuple[Box, str]],
    out: Path,
    *,
    masks: Sequence[Box] = (),
    limits: UploadLimits | None = None,
) -> Path:
    """PNG copy of ``image`` with outlined ``(box, category)`` rectangles and shaded masks.

    Categories: ``ocr``, ``grounding``, ``difference``, ``manual``. No metadata is written.
    """
    with open_image(Path(image), limits=limits) as source:
        base = source.convert("RGBA")
    width, height = base.size
    layer = Image.new("RGBA", base.size, (0, 0, 0, 0))
    draw = ImageDraw.Draw(layer)
    stroke = max(1, round(min(width, height) / 300))
    for mask in masks:
        x0, y0, x1, y1 = _box(mask)
        draw.rectangle((x0 * width, y0 * height, x1 * width, y1 * height), fill=_COLORS["mask"])
    for box, category in boxes:
        x0, y0, x1, y1 = _box(box)
        color = _COLORS.get(category, _COLORS["ocr"])
        draw.rectangle(
            (math.floor(x0 * width), math.floor(y0 * height), math.ceil(x1 * width) - 1, math.ceil(y1 * height) - 1),
            outline=color,
            width=stroke,
        )
    combined = Image.alpha_composite(base, layer).convert("RGB")
    out = Path(out)
    out.parent.mkdir(parents=True, exist_ok=True)
    combined.save(out, format="PNG")
    return out


def _overlays(timeline: VisualTimeline, out_dir: Path, masks: Sequence[Box], limits: UploadLimits) -> list[Overlay]:
    per_frame: dict[str, list[tuple[Box, str]]] = {}
    for obs in timeline.active_observations():
        if obs.bbox is not None:
            per_frame.setdefault(obs.frame_id, []).append((obs.bbox, "manual" if obs.status != "auto" else "ocr"))
    for grounding in timeline.groundings:
        for match in grounding.matches:
            per_frame.setdefault(match.frame_id, []).append((match.bbox, "grounding"))
    diff_masks: dict[str, list[Box]] = {}
    for diff in timeline.differences:
        for region in diff.regions:
            per_frame.setdefault(diff.actual_frame_id, []).append((region, "difference"))
        if diff.masks:
            diff_masks.setdefault(diff.actual_frame_id, []).extend(diff.masks)
            diff_masks.setdefault(diff.expected_frame_id, []).extend(diff.masks)
    overlays: list[Overlay] = []
    legend = {
        "ocr": "blue: OCR line",
        "grounding": "green: grounded region",
        "difference": "red: expected/actual difference",
        "mask": "grey: masked dynamic region",
        "manual": "magenta: manually reviewed",
    }
    for frame in timeline.frames:
        boxes = per_frame.get(frame.id, [])
        frame_masks = diff_masks.get(frame.id, list(masks) if frame.kind == "reference" else [])
        if not boxes and not frame_masks:
            continue
        path = out_dir / "overlays" / f"{_obs_id(timeline.case_id, 'overlay', frame.id)}.png"
        render_overlay(Path(frame.image_path), boxes, path, masks=frame_masks, limits=limits)
        overlays.append(Overlay(frame_id=frame.id, path=str(path), boxes=len(boxes), legend=legend))
    return overlays


# ------------------------------------------------------------------------------------------ corrections


def apply_corrections(
    timeline: VisualTimeline,
    corrections: Sequence[ManualCorrection],
    *,
    canaries: Iterable[str] = (),
    sensitive_values: Iterable[str] = (),
) -> VisualTimeline:
    """Apply human reviews; unknown observation ids raise ``KeyError``. Returns a new timeline.

    ``confirm`` -> ``CONFIRMED`` (human verified, locator kept); ``reject`` -> excluded from grounding,
    DOM correlation and :func:`timeline_observations`; ``replace_text`` -> sanitized new text;
    ``set_bbox`` -> new normalized box (evidence locator updated). Every correction is recorded.
    """
    canaries = tuple(canaries)
    sensitive_values = tuple(sensitive_values)
    by_id = {o.id: o for o in timeline.observations}
    for correction in corrections:
        if correction.observation_id not in by_id:
            raise KeyError(f"unknown observation {correction.observation_id}")
    updated: dict[str, VisualObservation] = dict(by_id)
    for correction in corrections:
        obs = updated[correction.observation_id]
        review = {"action": correction.action, "author": correction.author, "reason": correction.reason}
        reviews = [*obs.data.get("reviews", []), review]
        if correction.action == "confirm":
            obs = obs.model_copy(
                update={
                    "status": "confirmed",
                    "confidence_class": ConfidenceClass.CONFIRMED,
                    "data": {**obs.data, "reviews": reviews},
                }
            )
        elif correction.action == "reject":
            obs = obs.model_copy(update={"status": "rejected", "data": {**obs.data, "reviews": reviews}})
        elif correction.action == "replace_text":
            if not correction.text:
                raise ValueError("replace_text needs text")
            text = redact_text(correction.text, canaries=canaries, sensitive_values=sensitive_values)[:4000]
            obs = obs.model_copy(
                update={
                    "status": "corrected",
                    "word_boxes": [],
                    "text_sanitized": text,
                    "data": {**obs.data, "reviews": reviews, "ocr_text": obs.text_sanitized},
                }
            )
        else:
            if correction.bbox is None:
                raise ValueError("set_bbox needs a bbox")
            frame = timeline.frame(obs.frame_id)
            obs = obs.model_copy(
                update={
                    "status": "corrected",
                    "word_boxes": [],
                    "bbox": correction.bbox,
                    "evidence": _frame_link(frame, correction.bbox),
                    "data": {**obs.data, "reviews": reviews, "ocr_bbox": obs.bbox},
                }
            )
        updated[obs.id] = obs
    observations = [updated[o.id] for o in timeline.observations]
    result = timeline.model_copy(
        update={"observations": observations, "corrections": [*timeline.corrections, *corrections]}
    )
    if result.dom_artifact_id and result.dom_elements:
        result.dom_matches = correlate_dom(result.observations, result.dom_elements, result.dom_artifact_id)
    result.groundings = [ground(result, g.query) for g in result.groundings]
    return result


# ------------------------------------------------------------------------------------------ build


def build_visual_timeline(
    *,
    case_id: str,
    inputs: Sequence[VisualInput],
    out_dir: Path,
    expected_texts: Sequence[str] = (),
    selectors: Sequence[str] = (),
    masks: Sequence[Sequence[float]] = (),
    threshold: int = 0,
    limits: UploadLimits | None = None,
    language: str = "eng",
    canaries: Iterable[str] = (),
    sensitive_values: Iterable[str] = (),
    corrections: Sequence[ManualCorrection] = (),
    max_ocr_frames: int = DEFAULT_MAX_OCR_FRAMES,
    render: bool = True,
) -> VisualTimeline:
    """Visual timeline of a case's evidence (FP-09). ``out_dir`` receives keyframes, diffs and overlays.

    ``masks`` are dynamic regions (normalized boxes) excluded from expected/actual comparisons.
    ``expected_texts`` and ``selectors`` are grounded on the frames. Inputs must be validated uploads.
    """
    limits = limits or UploadLimits()
    out_dir = Path(out_dir)
    out_dir.mkdir(parents=True, exist_ok=True)
    canaries = tuple(canaries)
    sensitive_values = tuple(sensitive_values)
    mask_boxes = [_box(m) for m in masks]
    notes: list[str] = []
    caps: dict[str, CapabilityReport] = {}
    truncated = False
    indexed: list[tuple[int, TimelineFrame]] = []
    dom_inputs: list[VisualInput] = []
    for position, item in enumerate(inputs):
        if item.role is ArtifactRole.DOM_SNAPSHOT:
            dom_inputs.append(item)
            continue
        try:
            if item.role is ArtifactRole.VIDEO:
                frames, cut = _video_frames(item, out_dir, limits, notes, caps)
                truncated = truncated or cut
                indexed.extend((position, f) for f in frames)
            else:
                indexed.append((position, _image_frame(item, limits)))
        except MediaRejectedError as exc:
            notes.append(f"artifact {item.artifact_id} skipped ({exc.reason_code})")
    frames = _order(indexed)
    if len(frames) > MAX_FRAMES:
        notes.append(f"{len(frames) - MAX_FRAMES} frames beyond the limit of {MAX_FRAMES} were dropped")
        frames, truncated = frames[:MAX_FRAMES], True
    timeline = VisualTimeline(case_id=case_id, frames=frames)

    observations: list[VisualObservation] = []
    ocr_candidates = [f for f in frames if f.kind != "keyframe"] + [f for f in frames if f.kind == "keyframe"]
    for count, frame in enumerate(ocr_candidates):
        if count >= max_ocr_frames:
            frame.ocr_status = "SKIPPED"
            continue
        observations.extend(
            _ocr_frame(
                case_id,
                frame,
                language=language,
                limits=limits,
                canaries=canaries,
                sensitive_values=sensitive_values,
                caps=caps,
            )
        )
        if frame.ocr_status == "BLOCKED":
            for rest in ocr_candidates[count + 1 :]:
                rest.ocr_status = "BLOCKED"
            break
    skipped = sum(1 for f in frames if f.ocr_status == "SKIPPED")
    if skipped:
        notes.append(f"OCR skipped on {skipped} frames beyond max_ocr_frames={max_ocr_frames}")
        truncated = True
    timeline.observations = observations

    if dom_inputs:
        dom = dom_inputs[-1]
        if len(dom_inputs) > 1:
            notes.append(f"{len(dom_inputs)} DOM snapshots supplied; the last one ({dom.artifact_id}) is correlated")
        elements, cut = parse_dom_snapshot(dom.path, canaries=canaries, sensitive_values=sensitive_values)
        if cut:
            notes.append(f"DOM snapshot {dom.artifact_id} was truncated while parsing")
            truncated = True
        timeline.dom_elements = elements
        timeline.dom_artifact_id = dom.artifact_id
        timeline.dom_matches = correlate_dom(observations, elements, dom.artifact_id)

    timeline.differences = [
        compare_frames(
            case_id,
            ref,
            actual,
            out_dir=out_dir,
            masks=mask_boxes,
            threshold=threshold,
            limits=limits,
            observations=observations,
        )
        for ref, actual in _pairs(frames)
    ]
    if not any(f.kind == "reference" for f in frames):
        notes.append("no reference_screenshot: expected/actual pixel comparison is not available")

    queries = [GroundingQuery(text=t) for t in expected_texts if t.strip()]
    queries += [GroundingQuery(selector=s) for s in selectors if s.strip()]
    timeline.groundings = [ground(timeline, q) for q in queries]
    if corrections:
        timeline = apply_corrections(timeline, corrections, canaries=canaries, sensitive_values=sensitive_values)
    if "tesseract" not in caps and frames:
        caps["tesseract"] = CapabilityReport(
            component="tesseract",
            level=SupportLevel.BLOCKED,
            detail="OCR not run",
            remediation=REMEDIATION["tesseract"],
        )
    timeline.capabilities = sorted(caps.values(), key=lambda c: c.component)
    timeline.notes = notes
    timeline.truncated = truncated
    if render:
        timeline.overlays = _overlays(timeline, out_dir, mask_boxes, limits)
    return timeline


def refresh_overlays(timeline: VisualTimeline, out_dir: Path, *, limits: UploadLimits | None = None) -> VisualTimeline:
    """Re-render overlays (for example after :func:`apply_corrections`)."""
    masks: list[Box] = []
    for diff in timeline.differences:
        masks.extend(diff.masks)
    result = timeline.model_copy()
    result.overlays = _overlays(result, Path(out_dir), masks, limits or UploadLimits())
    return result


# ------------------------------------------------------------------------------------------ export


def timeline_observations(timeline: VisualTimeline) -> list[Observation]:
    """Domain observations (each with source artifact and locator) for storage by the API.

    OCR lines become ``OBSERVED`` facts (``CONFIRMED`` only after a human ``confirm``), DOM matches
    are attached as ``data.dom``; differences become ``OBSERVED`` facts on the actual frame.
    Reviews travel in ``data.review_status`` / ``data.reviews`` (with the original ``ocr_text`` /
    ``ocr_bbox`` of corrected lines). Rejected lines are exported as ``UNCERTAIN`` with
    ``review_status="rejected"`` so the analysis excludes them and any automatic OCR of the same region.
    """
    dom_by_obs: dict[str, list[dict[str, Any]]] = {}
    for match in timeline.dom_matches:
        dom_by_obs.setdefault(match.observation_id, []).append(
            {
                "selector": match.element.selector,
                "tag": match.element.tag,
                "line": match.element.line,
                "score": match.score,
                "match": match.match,
                "artifact_id": match.evidence.artifact_id,
            }
        )
    out: list[Observation] = []
    for obs in timeline.observations:
        frame = timeline.frame(obs.frame_id)
        data: dict[str, Any] = {
            "type": "visual_ocr_text",
            "frame_id": frame.id,
            "frame_kind": frame.kind,
            "time_ms": frame.time_ms,
            "ocr_confidence": obs.confidence,
            "review_status": obs.status,
        }
        for key in ("reviews", "ocr_text"):
            if obs.data.get(key):
                data[key] = obs.data[key]
        if obs.data.get("ocr_bbox") is not None:
            data["ocr_bbox"] = list(obs.data["ocr_bbox"])
        if obs.id in dom_by_obs:
            data["dom"] = dom_by_obs[obs.id]
        out.append(
            Observation(
                id=obs.id,
                case_id=timeline.case_id,
                source_artifact_id=obs.evidence.artifact_id,
                locator=obs.evidence.locator,
                fact_kind=FactKind.OBSERVED,
                text_sanitized=obs.text_sanitized,
                confidence_class=ConfidenceClass.UNCERTAIN if obs.status == "rejected" else obs.confidence_class,
                extractor=str(obs.data.get("extractor") or "bugclone_media.visual")[:100],
                data=data,
            )
        )
    for diff in timeline.differences:
        if not diff.comparable or diff.identical:
            continue
        frame = timeline.frame(diff.actual_frame_id)
        first = diff.regions[0] if diff.regions else None
        changed = [t for t in diff.text_differences if t.kind == "changed"]
        summary = f"actual differs from the reference in {len(diff.regions)} region(s), ratio {diff.diff_ratio}"
        if changed:
            summary += f"; text '{changed[0].expected}' became '{changed[0].actual}'"
        out.append(
            Observation(
                id=diff.id,
                case_id=timeline.case_id,
                source_artifact_id=frame.artifact_id,
                locator=_frame_link(frame, first).locator,
                fact_kind=FactKind.OBSERVED,
                text_sanitized=redact_text(summary)[:4000],
                confidence_class=ConfidenceClass.CONFIRMED,
                extractor="bugclone_media.compare_images",
                data={
                    "type": "visual_difference",
                    "expected_artifact_id": diff.expected.artifact_id,
                    "expected_locator": diff.expected.locator.model_dump(mode="json"),
                    "regions": [list(r) for r in diff.regions],
                    "masks": [list(m) for m in diff.masks],
                    "diff_ratio": diff.diff_ratio,
                    "text_differences": [t.model_dump(mode="json") for t in diff.text_differences][:20],
                },
            )
        )
    return out
