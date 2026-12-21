# SPDX-License-Identifier: Apache-2.0
"""Evidence normalisation: case statements as REPORTED facts, FR-08 confidence rules, injection
quarantine, manual reviews of OCR lines (FP-09), and extraction of HTTP requests/statuses mentioned in
observations and report text."""

from __future__ import annotations

import re
from dataclasses import dataclass, field

from bugclone_analysis.injection import FLAGS_KEY, QUARANTINE_KEY, detect_injection
from bugclone_domain.enums import ConfidenceClass, FactKind
from bugclone_domain.models.case import CaseSpec
from bugclone_domain.models.evidence import Observation

_METHOD_PATH_RE = re.compile(r"\b(GET|POST|PUT|PATCH|DELETE|HEAD)\s+(/[^\s\"'<>`),;]*)", re.IGNORECASE)
_BARE_PATH_RE = re.compile(r"(?<![\w/:.])(/[A-Za-z0-9_\-{}.]+(?:/[A-Za-z0-9_\-{}.:]+)*/?)")
_STATUS_NEAR_RE = re.compile(r"(?:->|=>|returned|returns|status|HTTP)\s*:?\s*([1-5]\d\d)\b", re.IGNORECASE)
MAX_TEXT = 4000
#: ``Observation.data["kind"]`` of analysis records that are not evidence (FT-06).
CONFLICT_KIND = "evidence_conflict"
RESOLUTION_KIND = "evidence_conflict_resolution"
REVIEWED = frozenset({"confirmed", "corrected", "rejected"})
SUPERSEDE_IOU = 0.5


@dataclass(slots=True)
class ObservedRequest:
    method: str | None
    path: str
    status: int | None
    observation_id: str | None
    source: str  # "observation" | "case_text"


@dataclass(slots=True)
class EvidenceSet:
    observations: list[Observation] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)
    quarantined_ids: set[str] = field(default_factory=set)
    case_text_quarantined: bool = False
    #: Not evidence for planning: analysis records (conflicts, resolutions), OCR lines a human rejected
    #: and automatic OCR lines superseded by a manual review of the same region.
    excluded_ids: set[str] = field(default_factory=set)

    def usable(self) -> list[Observation]:
        """Observations that may feed planning and prompts (quarantined and excluded ones left out)."""
        return [o for o in self.observations if o.id not in self.quarantined_ids and o.id not in self.excluded_ids]

    def ids(self) -> set[str]:
        return {o.id for o in self.observations}


def _flag(obs: Observation, flags: list[str]) -> Observation:
    data = dict(obs.data)
    data[FLAGS_KEY] = flags
    data[QUARANTINE_KEY] = True
    return obs.model_copy(update={"data": data})


def case_observations(case: CaseSpec) -> list[Observation]:
    """REPORTED facts from the case itself. They have no evidence locator, so never CONFIRMED (FR-08)."""
    items: list[tuple[str, str, str]] = [("title", "Reported title", case.title)]
    if case.description:
        items.append(("description", "Reported description", case.description))
    if case.expected:
        items.append(("expected", "Reported expected behaviour", case.expected.text))
    if case.observed:
        items.append(("observed", "Reported observed behaviour", case.observed.text))
    return [
        Observation(
            id=f"case-{key}",
            case_id=case.case_id,
            fact_kind=FactKind.REPORTED,
            text_sanitized=f"{label}: {text}"[:MAX_TEXT],
            confidence_class=ConfidenceClass.UNCERTAIN,
            extractor="case",
            data={"field": key},
        )
        for key, label, text in items
    ]


def build_evidence(case: CaseSpec, observations: list[Observation]) -> EvidenceSet:
    evidence = EvidenceSet()
    for obs in [*case_observations(case), *observations]:
        if obs.case_id != case.case_id:
            evidence.warnings.append(f"observation {obs.id} belongs to another case and was ignored")
            continue
        if obs.id in evidence.ids():
            evidence.warnings.append(f"duplicate observation id {obs.id} ignored")
            continue
        if obs.confidence_class == ConfidenceClass.CONFIRMED and obs.locator is None:
            obs = obs.model_copy(update={"confidence_class": ConfidenceClass.LIKELY})
            evidence.warnings.append(f"observation {obs.id} has no evidence locator; downgraded from CONFIRMED (FR-08)")
        text_parts = [obs.text_sanitized, *(str(v) for v in obs.data.values() if isinstance(v, str))]
        flags = sorted({f for part in text_parts for f in detect_injection(part)})
        if flags:
            obs = _flag(obs, flags)
            evidence.quarantined_ids.add(obs.id)
            evidence.warnings.append(
                f"observation {obs.id} contains instruction-like text ({', '.join(flags)}); treated as data and "
                "quarantined from model prompts and planning"
            )
            if obs.id.startswith("case-"):
                evidence.case_text_quarantined = True
        evidence.observations.append(obs)
    _apply_reviews(evidence)
    return evidence


def _is_ocr(obs: Observation) -> bool:
    extractor = (obs.extractor or "").lower()
    return obs.data.get("type") in ("ocr_text", "visual_ocr_text") or "ocr" in extractor or "tesseract" in extractor


def _iou(a: tuple[float, float, float, float], b: tuple[float, float, float, float]) -> float:
    ix = max(0.0, min(a[2], b[2]) - max(a[0], b[0]))
    iy = max(0.0, min(a[3], b[3]) - max(a[1], b[1]))
    inter = ix * iy
    union = (a[2] - a[0]) * (a[3] - a[1]) + (b[2] - b[0]) * (b[3] - b[1]) - inter
    return inter / union if union > 0 else 0.0


def _region(obs: Observation, *, original: bool) -> tuple[float, float, float, float] | None:
    raw = obs.data.get("ocr_bbox") if original else None
    if isinstance(raw, list | tuple) and len(raw) == 4 and all(isinstance(v, int | float) for v in raw):
        return (float(raw[0]), float(raw[1]), float(raw[2]), float(raw[3]))
    return obs.locator.bbox if obs.locator is not None else None


def _apply_reviews(evidence: EvidenceSet) -> None:
    """Analysis records and human reviews (visual laboratory) decide which OCR lines are evidence."""
    reviewed: list[Observation] = []
    for obs in evidence.observations:
        if obs.data.get("kind") in (CONFLICT_KIND, RESOLUTION_KIND) or obs.fact_kind is FactKind.CONFLICT:
            evidence.excluded_ids.add(obs.id)
        elif obs.data.get("review_status") in REVIEWED:
            reviewed.append(obs)
            if obs.data.get("review_status") == "rejected":
                evidence.excluded_ids.add(obs.id)
    if not reviewed:
        return
    for obs in evidence.observations:
        if obs.id in evidence.excluded_ids or obs.data.get("review_status") not in (None, "auto") or not _is_ocr(obs):
            continue
        box = _region(obs, original=False)
        if box is None or obs.source_artifact_id is None:
            continue
        frame = obs.locator.frame_index if obs.locator is not None else None
        for review in reviewed:
            target = _region(review, original=True)
            same_frame = (review.locator.frame_index if review.locator is not None else None) == frame
            if (
                review.source_artifact_id == obs.source_artifact_id
                and same_frame
                and target is not None
                and _iou(box, target) >= SUPERSEDE_IOU
            ):
                evidence.excluded_ids.add(obs.id)
                evidence.warnings.append(
                    f"observation {obs.id} is superseded by the manual review {review.id} "
                    f"({review.data.get('review_status')})"
                )
                break


def observed_requests(evidence: EvidenceSet, case_text: str) -> list[ObservedRequest]:
    """HTTP requests mentioned by usable observations (structured data first) and the case text."""
    out: list[ObservedRequest] = []
    for obs in evidence.usable():
        if obs.id.startswith("case-"):
            continue
        data = obs.data
        path = data.get("path") or data.get("url_path") or data.get("url")
        if isinstance(path, str):
            if "://" in path:
                rest = path.split("://", 1)[1]
                path = rest[rest.find("/") :] if "/" in rest else "/"
            match = re.search(r"(/[^\s?#]*)", path)
            if match:
                method = data.get("method")
                status = data.get("status") if isinstance(data.get("status"), int) else data.get("status_code")
                out.append(
                    ObservedRequest(
                        method=method.upper() if isinstance(method, str) else None,
                        path=match.group(1),
                        status=status if isinstance(status, int) else None,
                        observation_id=obs.id,
                        source="observation",
                    )
                )
                continue
        out.extend(_text_requests(obs.text_sanitized, obs.id, "observation"))
    out.extend(_text_requests(case_text, None, "case_text"))
    return out


def _text_requests(text: str, observation_id: str | None, source: str) -> list[ObservedRequest]:
    found: list[ObservedRequest] = []
    spans: list[tuple[int, int]] = []
    for m in _METHOD_PATH_RE.finditer(text):
        status_match = _STATUS_NEAR_RE.search(text[m.end() : m.end() + 40])
        found.append(
            ObservedRequest(
                method=m.group(1).upper(),
                path=m.group(2).rstrip("."),
                status=int(status_match.group(1)) if status_match else None,
                observation_id=observation_id,
                source=source,
            )
        )
        spans.append(m.span())
    for m in _BARE_PATH_RE.finditer(text):
        if any(start <= m.start() < end for start, end in spans):
            continue
        path = m.group(1).rstrip(".")
        if path.count("/") < 1 or len(path) < 2:
            continue
        found.append(ObservedRequest(method=None, path=path, status=None, observation_id=observation_id, source=source))
    return found


def case_text(case: CaseSpec, *, include_untrusted: bool = True) -> str:
    parts = [case.title]
    if include_untrusted and case.description:
        parts.append(case.description)
    if case.expected:
        parts.append(case.expected.text)
    if case.observed:
        parts.append(case.observed.text)
    return "\n".join(parts)
