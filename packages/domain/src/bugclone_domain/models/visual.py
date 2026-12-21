# SPDX-License-Identifier: Apache-2.0
"""Visual laboratory contracts (FP-09; Master §8.2 steps 3-5; added in 0.11).

A :class:`VisualTimeline` (``bugclone.visual-timeline.v1``) is what the media worker
(``bugclone_media.build_visual_timeline``) derives from a case's visual evidence: frames (reference
screenshots, screenshots, video keyframes), sanitized OCR observations with normalized boxes, DOM
correlation, region grounding, expected/actual differences, overlays and human corrections. Every
observation carries an :class:`EvidenceLink` (artifact id + exact :class:`~bugclone_domain.models.common.Locator`).

Boxes are ``(x0, y0, x1, y1)``: the left, top, right and bottom edges as fractions of the frame width
and height, origin at the top-left corner, ``0 <= x0 <= x1 <= 1`` and ``0 <= y0 <= y1 <= 1`` (the same
convention as ``Locator.bbox``).

The models were moved from ``bugclone_media.visual`` without changing their meaning; the media worker
re-exports them. Added in the move (all optional): ``TimelineFrame.image_artifact_id``,
``Overlay.artifact_id`` and ``VisualDifference.diff_artifact_id`` - the stored PNGs the REST API serves.
The ``*_path`` fields are worker-local file paths; API responses carry only their file names.

OCR text is never ``CONFIRMED`` by a tool; only a human correction confirms it. Nothing here decides a
verdict: the deterministic oracle does.
"""

from __future__ import annotations

import math
from collections.abc import Sequence
from typing import Any, Literal

from pydantic import Field, field_validator

from bugclone_domain.enums import ConfidenceClass
from bugclone_domain.models.common import LenientModel, Locator
from bugclone_domain.models.platform import CapabilityReport
from bugclone_domain.version import VISUAL_TIMELINE_SCHEMA

#: ``(x0, y0, x1, y1)`` normalized to ``[0, 1]``, origin top-left.
NormalizedBox = tuple[float, float, float, float]
FrameKind = Literal["reference", "screenshot", "keyframe"]
ObservationReview = Literal["auto", "confirmed", "rejected", "corrected"]
CorrectionAction = Literal["confirm", "reject", "replace_text", "set_bbox"]
GroundingStatus = Literal["FOUND", "AMBIGUOUS", "NOT_FOUND", "BLOCKED"]
TextMatch = Literal["exact", "contains", "tokens"]
#: Overlay categories (outline colours in the rendered PNG).
OverlayCategory = Literal["ocr", "grounding", "difference", "mask", "manual"]


def normalized_box(value: Sequence[float]) -> NormalizedBox:
    """Validate and round a box: four finite coordinates in ``[0, 1]`` with ``x0 <= x1`` and ``y0 <= y1``.

    Coordinates are rounded to six decimals (the media worker's canonical form).
    """
    if len(value) != 4:
        raise ValueError("a box needs four coordinates (x0, y0, x1, y1)")
    x0, y0, x1, y1 = (float(v) for v in value)
    if not all(math.isfinite(v) and 0.0 <= v <= 1.0 for v in (x0, y0, x1, y1)) or x0 > x1 or y0 > y1:
        raise ValueError("box must be normalized to [0..1] with x0 <= x1 and y0 <= y1")
    return (round(x0, 6), round(y0, 6), round(x1, 6), round(y1, 6))


class EvidenceLink(LenientModel):
    """Where an observation comes from: the artifact and an exact locator into it (FR-08)."""

    artifact_id: str
    role: str = Field(description="ArtifactRole value of the source artifact")
    locator: Locator


class OcrWord(LenientModel):
    """One recognised word with its normalized ``(x0, y0, x1, y1)`` box (used for region grounding)."""

    text: str
    bbox: NormalizedBox
    confidence: float


class DomElement(LenientModel):
    """One element of a DOM snapshot. ``line`` is the 1-based line of its start tag."""

    index: int
    tag: str
    selector: str
    path: str
    line: int = Field(ge=1)
    testid: str | None = None
    element_id: str | None = None
    role: str | None = None
    label: str | None = None
    text_sanitized: str = ""
    own_text: bool = False
    depth: int = 0


class TimelineFrame(LenientModel):
    """One image on the case timeline: a reference screenshot (expected), a screenshot or a video keyframe."""

    id: str
    artifact_id: str = Field(description="Source artifact (the screenshot, or the video of a keyframe)")
    kind: FrameKind
    time_ms: int | None = None
    frame_index: int | None = None
    width: int
    height: int
    image_path: str = Field(description="Worker-local image file; API responses carry only its file name")
    evidence: EvidenceLink
    ocr_status: str | None = Field(default=None, description="OK | BLOCKED | FAILED | TIMEOUT | SKIPPED")
    label: str | None = None
    image_artifact_id: str | None = Field(
        default=None,
        description="Stored frame image (screenshots: the source artifact; keyframes: a derived PNG artifact)",
    )


class VisualObservation(LenientModel):
    """An observation on a frame. ``status`` tracks manual review (FP-09 manual correction)."""

    id: str
    frame_id: str
    kind: Literal["ocr_text", "dom_element"]
    text_sanitized: str = Field(max_length=4000)
    bbox: NormalizedBox | None = None
    confidence: float | None = None
    confidence_class: ConfidenceClass = ConfidenceClass.UNCERTAIN
    evidence: EvidenceLink
    status: ObservationReview = "auto"
    word_boxes: list[OcrWord] = Field(default_factory=list, description="per-word boxes (empty after a correction)")
    data: dict[str, Any] = Field(default_factory=dict)


class DomMatch(LenientModel):
    """An OCR line correlated with a DOM-snapshot element."""

    observation_id: str
    element: DomElement
    evidence: EvidenceLink
    score: float
    match: TextMatch


class GroundingQuery(LenientModel):
    """Expected text and/or a DOM selector to locate; ``frame_id`` restricts the search to one frame."""

    text: str | None = Field(default=None, max_length=500)
    selector: str | None = Field(default=None, max_length=300)
    frame_id: str | None = Field(default=None, max_length=300)

    @field_validator("selector")
    @classmethod
    def _one(cls, value: str | None) -> str | None:
        return value.strip() if value else value


class GroundingMatch(LenientModel):
    frame_id: str
    bbox: NormalizedBox
    score: float
    matched_text: str
    observation_ids: list[str]
    evidence: EvidenceLink
    element: DomElement | None = None


class GroundingResult(LenientModel):
    """``FOUND`` | ``AMBIGUOUS`` (several equally good regions or selector elements) | ``NOT_FOUND`` |
    ``BLOCKED`` (no frame could be OCR-ed: the tool is missing; ``reason`` says why)."""

    query: GroundingQuery
    status: GroundingStatus
    matches: list[GroundingMatch] = Field(default_factory=list)
    reason: str | None = None


class TextDifference(LenientModel):
    kind: Literal["changed", "missing", "extra"]
    expected: str | None = None
    actual: str | None = None
    expected_bbox: NormalizedBox | None = None
    actual_bbox: NormalizedBox | None = None


class VisualDifference(LenientModel):
    """Expected (reference) vs actual frame: pixel regions and OCR text differences.

    ``comparable`` is false for frames of different dimensions (frames are never resized).
    """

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
    regions: list[NormalizedBox] = Field(default_factory=list)
    masks: list[NormalizedBox] = Field(default_factory=list)
    text_differences: list[TextDifference] = Field(default_factory=list)
    diff_image_path: str | None = Field(default=None, description="Worker-local diff PNG; API: file name only")
    reason: str | None = None
    diff_artifact_id: str | None = Field(default=None, description="Stored diff PNG artifact")


class Overlay(LenientModel):
    """A PNG copy of a frame with outlined boxes (see ``legend``) and shaded masks."""

    frame_id: str
    path: str = Field(description="Worker-local overlay PNG; API responses carry only its file name")
    boxes: int
    legend: dict[str, str] = Field(default_factory=dict)
    artifact_id: str | None = Field(default=None, description="Stored overlay PNG artifact")


class ManualCorrection(LenientModel):
    """A human review of one observation (FP-09 manual correction). ``author`` is a principal id.

    ``confirm`` -> ``CONFIRMED``; ``reject`` -> excluded from grounding, DOM correlation and exported
    facts; ``replace_text`` (needs ``text``) -> sanitized new text; ``set_bbox`` (needs ``bbox``) -> new box.
    """

    observation_id: str
    action: CorrectionAction
    author: str = Field(min_length=1, max_length=200)
    text: str | None = Field(default=None, max_length=4000)
    bbox: NormalizedBox | None = None
    reason: str = Field(default="", max_length=500)

    @field_validator("bbox")
    @classmethod
    def _normalized(cls, value: NormalizedBox | None) -> NormalizedBox | None:
        return normalized_box(value) if value is not None else None


class VisualTimeline(LenientModel):
    """The visual laboratory document of one case (``bugclone.visual-timeline.v1``)."""

    schema_version: Literal["bugclone.visual-timeline.v1"] = VISUAL_TIMELINE_SCHEMA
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
