"""Conflicting evidence (FT-06; Master FP-09, FR-08, FR-09).

Evidence comes in three modalities:

* ``visual``   - OCR of screenshots / video keyframes (``LIKELY`` at best, never ``CONFIRMED``);
* ``machine``  - facts parsed from HAR, logs, traces, Sentry events, Playwright traces, bundles;
* ``reported`` - what the reporter wrote (case "observed" text, report-text statements).

:func:`detect_conflicts` compares them on two subjects and never decides who is right:

* **HTTP status** - a visual/reported failure status ``S`` (>= 400) that no machine fact carries, while
  machine evidence shows other failing statuses (``status_mismatch``), or a HAR capture with requests and
  no failure at all (``failure_not_captured``); a 5xx claim against a log without ERROR/FATAL records is a
  weak ``no_error_logged`` conflict;
* **values of the expectation's fields** - ``shipped 18`` on screen against ``shipped=15`` in a log: the
  value sets of two modalities are disjoint (``value_mismatch``). Records naming another entity
  (``order 7`` vs ``order 42``) are not compared.

Each :class:`EvidenceConflict` keeps both sides with artifact id and locator, an expected/actual diff
(per-side values and evaluation of the case expectation, numeric deltas, linked pixel differences) and a
question for the reporter. ``analyze_case`` records conflicts as ``CONFLICT`` observations, lowers
confidence, adds no hypothesis, and withholds the plan when a conflict blocks it (``NEEDS_INPUT``).
A human resolves a conflict with a :func:`conflict_resolution` observation (or by correcting/rejecting the
misread OCR line in the visual laboratory, which removes the conflict from the evidence).
"""

from __future__ import annotations

import hashlib
import json
import math
import re
from collections.abc import Iterable, Sequence
from dataclasses import dataclass, field
from typing import Any, Literal

from pydantic import BaseModel, Field

from bugclone_analysis.evidence import CONFLICT_KIND, RESOLUTION_KIND, EvidenceSet, case_text
from bugclone_analysis.predicates import (
    OP_SYMBOL,
    Aggregate,
    Comparison,
    FieldRef,
    LiteralValue,
    StatusRef,
    extract_markers,
    parse_predicates,
    words,
)
from bugclone_domain.enums import ConfidenceClass, FactKind
from bugclone_domain.models.case import CaseSpec
from bugclone_domain.models.common import Locator
from bugclone_domain.models.evidence import AnalysisResult, Observation
from bugclone_domain.models.oracle import TestPlan

CONFLICT_IDS_KEY = "conflict_ids"
Modality = Literal["visual", "machine", "reported"]
ConflictKindName = Literal["status_mismatch", "failure_not_captured", "no_error_logged", "value_mismatch"]
Outcome = Literal["violated", "holds", "unknown"]
Trusted = Literal["visual", "machine", "reported", "both"]

MAX_SIDES_PER_MODALITY = 5
MAX_CONFLICTS = 20
MAX_EXCERPT = 300
MAX_VALUES = 10
# Media data types that describe a container or a capability, not the application state.
_NOT_EVIDENCE = frozenset(
    {"image_metadata", "video_metadata", "keyframe", "pdf_metadata", "capability", "truncation", "visual_difference"}
)
_VISUAL_TYPES = frozenset({"ocr_text", "visual_ocr_text"})
_REPORTED_TYPES = frozenset({"actual_statement", "http_status", "error_code", "numeric_relation"})
_DATA_SKIP = frozenset(
    {CONFLICT_IDS_KEY, "statements", "statement_types", "line", "line_end", "index", "frame_index", "time_ms"}
)
_NUMBER = r"(-?\d+(?:\.\d+)?)"
_ENTITY_RE = re.compile(
    r"(?i)\b(?:order|invoice|user|account|customer|item|ticket|shipment|payment|cart)\b\s*(?:#|no\.?|id)?\s*[:=#]?\s*"
    r"(\d{1,12})\b|#(\d{1,12})\b"
)
_STATUS_TEXT_RE = re.compile(
    r"(?i)\b(?:error|err|code)\s*[:#]?\s*([45]\d\d)\b"
    r"|\b([45]\d\d)\s*[-:]?\s*(?:internal server error|bad gateway|service unavailable|gateway time-?out|"
    r"not found|forbidden|unauthori[sz]ed|bad request|conflict|unprocessable)"
)
_MODALITY_LABEL: dict[str, str] = {"visual": "screenshot/video", "machine": "machine", "reported": "reported"}


# ------------------------------------------------------------------------------------------ models


class ConflictSide(BaseModel):
    """One piece of evidence taking part in a conflict, with its exact source (FR-08)."""

    modality: Modality
    observation_id: str
    source_artifact_id: str | None = None
    locator: Locator | None = None
    extractor: str | None = None
    confidence: ConfidenceClass
    claim: str = Field(max_length=300)
    values: list[float] = Field(default_factory=list)
    statuses: list[int] = Field(default_factory=list)
    excerpt: str = Field(default="", max_length=MAX_EXCERPT)


class PredicateCheck(BaseModel):
    comparison: str
    outcome: Outcome
    detail: str = ""


class DiffSide(BaseModel):
    """What one modality says: values of the expectation's fields, failure statuses, and the expectation
    evaluated on those values (``violated`` = this evidence shows the bug)."""

    modality: Modality
    values: dict[str, list[float]] = Field(default_factory=dict)
    statuses: list[int] = Field(default_factory=list)
    checks: list[PredicateCheck] = Field(default_factory=list)


class FieldDifference(BaseModel):
    field: str
    left: Modality
    left_values: list[float]
    right: Modality
    right_values: list[float]
    delta: float | None = None


class VisualDiffRef(BaseModel):
    """A pixel/text difference between a reference and an actual screenshot (visual laboratory)."""

    observation_id: str
    source_artifact_id: str | None = None
    locator: Locator | None = None
    expected_artifact_id: str | None = None
    diff_ratio: float | None = None
    text_differences: list[dict[str, Any]] = Field(default_factory=list)


class ExpectedActualDiff(BaseModel):
    """``expected``: the case expectation (and ``reference_values`` read from reference screenshots);
    ``sides``: what each modality shows; ``differences``: disagreeing values between modalities."""

    expected: str | None = None
    comparisons: list[str] = Field(default_factory=list)
    reference_values: dict[str, list[float]] = Field(default_factory=dict)
    sides: list[DiffSide] = Field(default_factory=list)
    differences: list[FieldDifference] = Field(default_factory=list)
    visual_differences: list[VisualDiffRef] = Field(default_factory=list)


class EvidenceConflict(BaseModel):
    """Two modalities disagree. ``blocking`` = planning cannot proceed until a human decides."""

    id: str
    fingerprint: str
    subject: str
    kind: ConflictKindName
    severity: Literal["strong", "weak"]
    blocking: bool = False
    resolved: bool = False
    resolution: dict[str, Any] | None = None
    summary: str = Field(max_length=1000)
    question: str = Field(max_length=1000)
    sides: list[ConflictSide]
    diff: ExpectedActualDiff = Field(default_factory=ExpectedActualDiff)

    def observation_ids(self) -> list[str]:
        return [s.observation_id for s in self.sides]


# ------------------------------------------------------------------------------------------ facts


@dataclass(slots=True)
class _Fact:
    obs: Observation
    modality: Modality
    statuses: list[int] = field(default_factory=list)
    values: dict[str, list[float]] = field(default_factory=dict)
    entities: set[str] = field(default_factory=set)
    har_summary: tuple[int, int] | None = None  # (requests, failed)
    log_summary: tuple[int, int] | None = None  # (records, error records)


def _modality(obs: Observation) -> Modality | None:
    data = obs.data
    kind = data.get("type")
    if data.get("kind") in (CONFLICT_KIND, RESOLUTION_KIND) or obs.fact_kind is FactKind.CONFLICT:
        return None
    if _is_reference(obs):
        return None  # a reference screenshot shows the expected state
    if obs.fact_kind is FactKind.REPORTED:
        if obs.extractor == "case":
            return "reported" if data.get("field") == "observed" else None
        return "reported" if kind in _REPORTED_TYPES else None
    if obs.fact_kind is not FactKind.OBSERVED or kind in _NOT_EVIDENCE:
        return None
    extractor = (obs.extractor or "").lower()
    if kind in _VISUAL_TYPES or "ocr" in extractor or "tesseract" in extractor:
        return "visual"
    return "machine"


def _is_reference(obs: Observation) -> bool:
    return obs.data.get("reference") is True or obs.data.get("frame_kind") == "reference"


def _ints(values: Iterable[Any]) -> list[int]:
    return [v for v in values if isinstance(v, int) and not isinstance(v, bool) and 100 <= v <= 599]


def _statuses(obs: Observation, modality: Modality) -> list[int]:
    data = obs.data
    found: list[Any] = [extract_markers(obs.text_sanitized).http_status]
    if modality == "machine":
        http = data.get("http") if isinstance(data.get("http"), dict) else {}
        found += [data.get("status"), data.get("status_code"), http.get("status_code")]
    else:
        found.append(data.get("status") if data.get("type") == "http_status" else None)
        statements = data.get("statements") if isinstance(data.get("statements"), list) else []
        found += [s.get("status") for s in statements if isinstance(s, dict)]
        # Error pages: "Error 500", "500 - Internal Server Error", "404 Not Found".
        found += [int(a or b) for a, b in _STATUS_TEXT_RE.findall(obs.text_sanitized)]
    return sorted({s for s in _ints(found) if s >= 400})


def _aliases(ref: FieldRef) -> re.Pattern[str]:
    parts = words(ref.name) or [ref.name.lower()]
    alias = r"[\s_\-]*".join(re.escape(p) for p in parts)
    return re.compile(
        rf"(?<![\w.]){alias}(?![\w])\s*(?:[:=]|\bis\b|\bwas\b|\bof\b)?\s*{_NUMBER}(?![\w]|\.\d)", re.IGNORECASE
    )


def _flatten(data: Any, depth: int = 0) -> Iterable[tuple[str, Any]]:
    if depth > 3 or not isinstance(data, dict):
        return
    for key, value in list(data.items())[:200]:
        if not isinstance(key, str) or key in _DATA_SKIP:
            continue
        if isinstance(value, dict):
            yield from _flatten(value, depth + 1)
        else:
            yield key, value


def _values(obs: Observation, modality: Modality, fields: Sequence[FieldRef]) -> dict[str, list[float]]:
    out: dict[str, list[float]] = {}
    for ref in fields:
        found = [float(m.group(1)) for m in _aliases(ref).finditer(obs.text_sanitized)]
        if modality == "machine":
            norm = "".join(words(ref.name))
            for key, value in _flatten(obs.data):
                if "".join(words(key)) == norm and isinstance(value, int | float) and not isinstance(value, bool):
                    found.append(float(value))
        unique = sorted({v for v in found if math.isfinite(v)})[:MAX_VALUES]
        if unique:
            out[ref.name] = unique
    return out


def _entities(text: str) -> set[str]:
    return {a or b for a, b in _ENTITY_RE.findall(text)}


def _summary(obs: Observation) -> tuple[tuple[int, int] | None, tuple[int, int] | None]:
    data = obs.data
    if data.get("type") != "summary":
        return None, None
    if isinstance(data.get("requests"), int) and isinstance(data.get("failed"), int):
        return (data["requests"], data["failed"]), None
    levels = data.get("levels")
    if isinstance(data.get("records"), int) and isinstance(levels, dict):
        errors = sum(v for k, v in levels.items() if k in ("ERROR", "FATAL", "CRITICAL") and isinstance(v, int))
        return None, (data["records"], errors)
    return None, None


def _facts(case: CaseSpec, evidence: EvidenceSet, fields: Sequence[FieldRef]) -> list[_Fact]:
    facts: list[_Fact] = []
    seen_reported: set[str] = set()
    for obs in evidence.usable():
        modality = _modality(obs)
        if modality is None:
            continue
        if modality == "reported":
            key = obs.text_sanitized.strip().lower()
            if key in seen_reported:
                continue  # case statements are re-fed from storage under new ids
            seen_reported.add(key)
        har, log = _summary(obs)
        facts.append(
            _Fact(
                obs=obs,
                modality=modality,
                statuses=[] if (har or log) else _statuses(obs, modality),
                values={} if (har or log) else _values(obs, modality, fields),
                entities=_entities(obs.text_sanitized),
                har_summary=har,
                log_summary=log,
            )
        )
    return facts


# ------------------------------------------------------------------------------------------ helpers


def _locator_text(locator: Locator | None) -> str:
    if locator is None:
        return ""
    if locator.kind == "line" and locator.line:
        return f" line {locator.line}"
    if locator.kind == "jsonpath" and locator.jsonpath:
        return f" {locator.jsonpath}"
    if locator.kind == "frame" and locator.frame_index is not None:
        at = f" at {locator.start_ms} ms" if locator.start_ms is not None else ""
        return f" frame {locator.frame_index}{at}"
    if locator.kind == "page" and locator.page:
        return f" page {locator.page}"
    if locator.bbox is not None:
        return " region (" + ", ".join(f"{c:.2f}" for c in locator.bbox) + ")"
    if locator.kind == "event" and locator.event_id:
        return f" event {locator.event_id}"
    return ""


def _source_text(fact: _Fact) -> str:
    obs = fact.obs
    if obs.source_artifact_id:
        return f"{_MODALITY_LABEL[fact.modality]} evidence {obs.source_artifact_id}{_locator_text(obs.locator)}"
    if obs.extractor == "case":
        return "the reported observation"
    return f"{_MODALITY_LABEL[fact.modality]} observation {obs.id}"


def _side(fact: _Fact, claim: str, *, values: Sequence[float] = (), statuses: Sequence[int] = ()) -> ConflictSide:
    obs = fact.obs
    return ConflictSide(
        modality=fact.modality,
        observation_id=obs.id,
        source_artifact_id=obs.source_artifact_id,
        locator=obs.locator,
        extractor=(obs.extractor or None) and obs.extractor[:100],
        confidence=obs.confidence_class,
        claim=claim[:300],
        values=list(values)[:MAX_VALUES],
        statuses=list(statuses)[:MAX_VALUES],
        excerpt=obs.text_sanitized[:MAX_EXCERPT],
    )


def _side_key(side: ConflictSide) -> list[Any]:
    anchor: Any
    if side.source_artifact_id:
        locator = side.locator.model_dump(mode="json", exclude_none=True) if side.locator else {}
        locator.pop("artifact_id", None)
        anchor = [side.source_artifact_id, locator]
    else:
        anchor = [side.claim]
    return [side.modality, anchor, side.values, side.statuses]


def _fingerprint(subject: str, kind: str, sides: Sequence[ConflictSide]) -> str:
    """Stable across re-analysis: observation ids are not used (storage assigns new ones)."""
    keys = sorted(json.dumps(_side_key(s), sort_keys=True, default=str) for s in sides)
    raw = json.dumps({"subject": subject, "kind": kind, "sides": keys}, sort_keys=True)
    return hashlib.sha256(raw.encode()).hexdigest()


def _same(a: float, b: float) -> bool:
    return math.isclose(a, b, rel_tol=1e-9, abs_tol=1e-9)


def _disjoint(a: Iterable[float], b: Iterable[float]) -> bool:
    bs = list(b)
    return not any(_same(x, y) for x in a for y in bs)


def _fmt(value: float) -> str:
    return str(int(value)) if float(value).is_integer() else f"{value:g}"


def _compare(op: str, left: float, right: float) -> bool:
    return {
        "eq": _same(left, right),
        "ne": not _same(left, right),
        "lt": left < right and not _same(left, right),
        "le": left < right or _same(left, right),
        "gt": left > right and not _same(left, right),
        "ge": left > right or _same(left, right),
    }[op]


def _term_value(term: Any, values: dict[str, list[float]], statuses: Sequence[int]) -> float | None:
    if isinstance(term, LiteralValue):
        raw = term.value
        return float(raw) if isinstance(raw, int | float) and not isinstance(raw, bool) else None
    if isinstance(term, FieldRef):
        found = values.get(term.name, [])
        return found[0] if len(found) == 1 else None
    if isinstance(term, StatusRef):
        return float(statuses[0]) if len(statuses) == 1 else None
    return None  # aggregates need the full data set


def _checks(
    comparisons: Sequence[Comparison], values: dict[str, list[float]], statuses: Sequence[int]
) -> list[PredicateCheck]:
    out: list[PredicateCheck] = []
    for cmp in comparisons:
        if isinstance(cmp.left, Aggregate) or isinstance(cmp.right, Aggregate):
            out.append(PredicateCheck(comparison=cmp.render(), outcome="unknown", detail="aggregate"))
            continue
        left = _term_value(cmp.left, values, statuses)
        right = _term_value(cmp.right, values, statuses)
        if left is None or right is None:
            out.append(PredicateCheck(comparison=cmp.render(), outcome="unknown", detail="value not observed"))
            continue
        holds = _compare(cmp.op, left, right)
        detail = f"{_fmt(left)} {OP_SYMBOL[cmp.op]} {_fmt(right)} is {'true' if holds else 'false'}"
        out.append(PredicateCheck(comparison=cmp.render(), outcome="holds" if holds else "violated", detail=detail))
    return out


def _merge_values(facts: Iterable[_Fact]) -> dict[str, list[float]]:
    merged: dict[str, set[float]] = {}
    for fact in facts:
        for name, vals in fact.values.items():
            merged.setdefault(name, set()).update(vals)
    return {k: sorted(v)[:MAX_VALUES] for k, v in sorted(merged.items())}


def _visual_differences(evidence: EvidenceSet) -> list[VisualDiffRef]:
    out: list[VisualDiffRef] = []
    for obs in evidence.usable():
        if obs.data.get("type") != "visual_difference":
            continue
        texts = obs.data.get("text_differences")
        out.append(
            VisualDiffRef(
                observation_id=obs.id,
                source_artifact_id=obs.source_artifact_id,
                locator=obs.locator,
                expected_artifact_id=obs.data.get("expected_artifact_id"),
                diff_ratio=obs.data.get("diff_ratio") if isinstance(obs.data.get("diff_ratio"), int | float) else None,
                text_differences=[t for t in texts if isinstance(t, dict)][:20] if isinstance(texts, list) else [],
            )
        )
    return out[:10]


def _comparisons(case: CaseSpec, evidence: EvidenceSet) -> tuple[Comparison, ...]:
    if case.expected is None or "case-expected" in evidence.quarantined_ids:
        return ()
    return parse_predicates(case.expected.text).comparisons


def expected_actual_diff(case: CaseSpec, evidence: EvidenceSet) -> ExpectedActualDiff:
    """The case expectation next to what each modality of the evidence shows (FT-06 "actual/expected
    diff"), plus pixel/text differences recorded by the visual laboratory. Deterministic, never a verdict."""
    comparisons = _comparisons(case, evidence)
    fields = [f for cmp in comparisons for f in cmp.fields()]
    facts = _comparable(_facts(case, evidence, fields), case)
    return _diff(case, evidence, comparisons, facts)


def _diff(
    case: CaseSpec, evidence: EvidenceSet, comparisons: Sequence[Comparison], facts: Sequence[_Fact]
) -> ExpectedActualDiff:
    sides: list[DiffSide] = []
    for modality in ("visual", "machine", "reported"):
        group = [f for f in facts if f.modality == modality and (f.values or f.statuses)]
        if not group:
            continue
        values = _merge_values(group)
        statuses = sorted({s for f in group for s in f.statuses})
        sides.append(
            DiffSide(
                modality=modality,
                values=values,
                statuses=statuses,
                checks=_checks(comparisons, values, statuses),
            )
        )
    differences: list[FieldDifference] = []
    for i, left in enumerate(sides):
        for right in sides[i + 1 :]:
            for name in sorted(set(left.values) & set(right.values)):
                lv, rv = left.values[name], right.values[name]
                if not _disjoint(lv, rv):
                    continue
                delta = rv[0] - lv[0] if len(lv) == 1 and len(rv) == 1 else None
                differences.append(
                    FieldDifference(
                        field=name,
                        left=left.modality,
                        left_values=lv,
                        right=right.modality,
                        right_values=rv,
                        delta=delta,
                    )
                )
    return ExpectedActualDiff(
        expected=case.expected.text[:500]
        if case.expected and "case-expected" not in evidence.quarantined_ids
        else None,
        comparisons=[c.render() for c in comparisons],
        reference_values=_reference_values(evidence, comparisons),
        sides=sides,
        differences=differences,
        visual_differences=_visual_differences(evidence),
    )


def _reference_values(evidence: EvidenceSet, comparisons: Sequence[Comparison]) -> dict[str, list[float]]:
    fields = [f for cmp in comparisons for f in cmp.fields()]
    merged: dict[str, set[float]] = {}
    for obs in evidence.usable():
        if _is_reference(obs) and obs.fact_kind is FactKind.OBSERVED:
            for name, vals in _values(obs, "visual", fields).items():
                merged.setdefault(name, set()).update(vals)
    return {k: sorted(v)[:MAX_VALUES] for k, v in sorted(merged.items())}


def _comparable(facts: list[_Fact], case: CaseSpec) -> list[_Fact]:
    """Drop facts that only name other entities than the case does (``order 7`` vs ``order 42``)."""
    wanted = _entities(case_text(case))
    if not wanted:
        return facts
    return [f for f in facts if not f.entities or f.entities & wanted]


# ------------------------------------------------------------------------------------------ detection


def _status_conflicts(facts: list[_Fact]) -> list[tuple[str, ConflictKindName, str, list[ConflictSide], str]]:
    claims = [f for f in facts if f.modality in ("visual", "reported") and f.statuses]
    machine = [f for f in facts if f.modality == "machine" and f.statuses]
    machine_statuses = sorted({s for f in machine for s in f.statuses})
    clean_har = [f for f in facts if f.har_summary and f.har_summary[0] > 0 and f.har_summary[1] == 0]
    clean_log = [f for f in facts if f.log_summary and f.log_summary[0] > 0 and f.log_summary[1] == 0]
    out: list[tuple[str, ConflictKindName, str, list[ConflictSide], str]] = []
    for status in sorted({s for f in claims for s in f.statuses}):
        if status in machine_statuses:
            continue  # corroborated by machine evidence
        claimants = [f for f in claims if status in f.statuses][:MAX_SIDES_PER_MODALITY]
        claim_sides = [_side(f, f"HTTP {status}", statuses=[status]) for f in claimants]
        severity = "strong" if any(f.modality == "visual" for f in claimants) else "weak"
        where = _source_text(claimants[0])
        if machine:
            others = machine[:MAX_SIDES_PER_MODALITY]
            listed = ", ".join(str(s) for s in machine_statuses)
            sides = claim_sides + [
                _side(f, f"HTTP {', '.join(map(str, f.statuses))}", statuses=f.statuses) for f in others
            ]
            summary = f"{where} shows HTTP {status}, but machine evidence records HTTP {listed} and never {status}"
            out.append(("http_status", "status_mismatch", severity, sides, summary))
        elif clean_har:
            har = clean_har[0]
            requests, _ = har.har_summary or (0, 0)
            sides = claim_sides + [
                _side(f, f"{f.har_summary[0]} requests, 0 failed") for f in clean_har[:2] if f.har_summary
            ]
            summary = (
                f"{where} shows HTTP {status}, but {_source_text(har)} records {requests} requests and none failed"
            )
            out.append(("http_status", "failure_not_captured", severity, sides, summary))
        elif status >= 500 and clean_log:
            log = clean_log[0]
            records, _ = log.log_summary or (0, 0)
            sides = claim_sides + [
                _side(f, f"{f.log_summary[0]} records, no ERROR") for f in clean_log[:2] if f.log_summary
            ]
            summary = f"{where} shows HTTP {status}, but {_source_text(log)} has {records} records and no ERROR record"
            out.append(("http_status", "no_error_logged", "weak", sides, summary))
    return out


def _value_conflicts(
    facts: list[_Fact], comparisons: Sequence[Comparison]
) -> list[tuple[str, ConflictKindName, str, list[ConflictSide], str, bool]]:
    fields = sorted({f.name for cmp in comparisons if not cmp.is_status for f in cmp.fields()})
    out: list[tuple[str, ConflictKindName, str, list[ConflictSide], str, bool]] = []
    for name in fields:
        groups = {
            m: [f for f in facts if f.modality == m and name in f.values] for m in ("visual", "machine", "reported")
        }
        for left, right in (("visual", "machine"), ("reported", "machine"), ("visual", "reported")):
            a, b = groups[left], groups[right]
            if not a or not b:
                continue
            a_entities = set().union(*(f.entities for f in a))
            b = [f for f in b if not (f.entities and a_entities and not f.entities & a_entities)]
            if not b:
                continue
            a_values = sorted({v for f in a for v in f.values[name]})
            b_values = sorted({v for f in b for v in f.values[name]})
            if not _disjoint(a_values, b_values):
                continue
            sides = [
                _side(f, f"{name} = {', '.join(_fmt(v) for v in f.values[name])}", values=f.values[name])
                for f in [*a[:MAX_SIDES_PER_MODALITY], *b[:MAX_SIDES_PER_MODALITY]]
            ]
            severity = "strong" if {left, right} == {"visual", "machine"} else "weak"
            a_checks = _checks(_involving(comparisons, name), _merge_values(a), [])
            b_checks = _checks(_involving(comparisons, name), _merge_values(b), [])
            disagree = any(
                x.outcome != "unknown" and y.outcome != "unknown" and x.outcome != y.outcome
                for x, y in zip(a_checks, b_checks, strict=True)
            )
            summary = (
                f"{_source_text(a[0])} shows {name} = {', '.join(_fmt(v) for v in a_values)}, but "
                f"{_source_text(b[0])} records {name} = {', '.join(_fmt(v) for v in b_values)}"
            )
            if disagree:
                summary += "; they disagree on whether the expectation is violated"
            out.append((f"field:{name}", "value_mismatch", severity, sides, summary, disagree))
    return out


def _involving(comparisons: Sequence[Comparison], name: str) -> list[Comparison]:
    return [c for c in comparisons if not c.is_status and any(f.name == name for f in c.fields())]


def _question(summary: str) -> str:
    return (
        f"Conflicting evidence: {summary}. Which source reflects the failure to reproduce? Correct or reject "
        "the misread line in the visual laboratory, replace the stale artifact, or record which evidence is "
        "authoritative."
    )[:1000]


def _resolutions(evidence: EvidenceSet) -> dict[str, Observation]:
    out: dict[str, Observation] = {}
    for obs in evidence.observations:
        if obs.data.get("kind") == RESOLUTION_KIND and isinstance(obs.data.get("fingerprint"), str):
            out[obs.data["fingerprint"]] = obs
    return out


def detect_conflicts(case: CaseSpec, evidence: EvidenceSet) -> list[EvidenceConflict]:
    """Conflicts between evidence modalities (FT-06). ``blocking`` is set for value conflicts whose sides
    disagree on the expectation; :func:`assess_blocking` adds plan-dependent status blocking."""
    comparisons = _comparisons(case, evidence)
    fields = [f for cmp in comparisons for f in cmp.fields()]
    facts = _comparable(_facts(case, evidence, fields), case)
    diff = _diff(case, evidence, comparisons, facts)
    resolutions = _resolutions(evidence)
    found: list[EvidenceConflict] = []
    raw: list[tuple[str, ConflictKindName, str, list[ConflictSide], str, bool]] = [
        (*item, False) for item in _status_conflicts(facts)
    ]
    raw += _value_conflicts(facts, comparisons)
    for subject, kind, severity, sides, summary, disagree in raw[:MAX_CONFLICTS]:
        fingerprint = _fingerprint(subject, kind, sides)
        resolution = resolutions.get(fingerprint)
        found.append(
            EvidenceConflict(
                id=f"conflict-{fingerprint[:16]}",
                fingerprint=fingerprint,
                subject=subject,
                kind=kind,
                severity=severity,
                blocking=disagree and severity == "strong" and resolution is None,
                resolved=resolution is not None,
                resolution=_resolution_view(resolution) if resolution is not None else None,
                summary=summary[:1000],
                question=_question(summary),
                sides=sides,
                diff=diff,
            )
        )
    return found


def _resolution_view(obs: Observation) -> dict[str, Any]:
    data = obs.data
    return {
        "observation_id": obs.id,
        "trusted": data.get("trusted"),
        "author": data.get("author"),
        "note": str(data.get("note") or "")[:500],
    }


def relies_on_status(case: CaseSpec, plan: TestPlan | None, evidence: EvidenceSet) -> bool:
    """Whether the reproduction target is an HTTP status (then a status conflict blocks planning)."""
    if plan is not None and plan.oracle.reference_failure.http_status is not None:
        return True
    if any(c.is_status for c in _comparisons(case, evidence)):
        return True
    observed = case.observed.text if case.observed and "case-observed" not in evidence.quarantined_ids else ""
    return extract_markers(observed).http_status is not None


def assess_blocking(
    conflicts: Sequence[EvidenceConflict], *, case: CaseSpec, plan: TestPlan | None, evidence: EvidenceSet
) -> list[EvidenceConflict]:
    """Final blocking flags: unresolved strong status conflicts block when the target is a status."""
    status_matters = relies_on_status(case, plan, evidence)
    out: list[EvidenceConflict] = []
    for conflict in conflicts:
        blocking = conflict.blocking
        if conflict.subject == "http_status":
            blocking = conflict.severity == "strong" and not conflict.resolved and status_matters
        out.append(conflict.model_copy(update={"blocking": blocking and not conflict.resolved}))
    return out


# ------------------------------------------------------------------------------------------ encoding


def conflict_observation(case_id: str, conflict: EvidenceConflict, *, observation_id: str | None = None) -> Observation:
    """``CONFLICT`` observation carrying the conflict (contract gap: ``AnalysisResult`` has no conflicts)."""
    state = "resolved" if conflict.resolved else ("blocking" if conflict.blocking else "open")
    return Observation(
        id=observation_id or conflict.id,
        case_id=case_id,
        source_artifact_id=None,
        locator=None,
        fact_kind=FactKind.CONFLICT,
        text_sanitized=f"Evidence conflict ({conflict.subject}, {state}): {conflict.summary}"[:4000],
        confidence_class=ConfidenceClass.CONFIRMED if conflict.severity == "strong" else ConfidenceClass.LIKELY,
        extractor="bugclone_analysis.conflicts",
        data={"kind": CONFLICT_KIND, "conflict": conflict.model_dump(mode="json")},
    )


def evidence_conflicts(result: AnalysisResult) -> list[EvidenceConflict]:
    """Decode the conflicts recorded in an analysis result (``CONFLICT`` observations)."""
    out: list[EvidenceConflict] = []
    seen: set[str] = set()
    for obs in result.observations:
        if obs.fact_kind is not FactKind.CONFLICT or obs.data.get("kind") != CONFLICT_KIND:
            continue
        conflict = EvidenceConflict.model_validate(obs.data.get("conflict") or {})
        if conflict.fingerprint not in seen:
            seen.add(conflict.fingerprint)
            out.append(conflict)
    return out


def conflict_resolution(
    *, case_id: str, conflict: EvidenceConflict, trusted: Trusted, author: str, note: str = "", resolution_id: str
) -> Observation:
    """A human decision on a conflict (``trusted`` = the modality that reflects the failure, or ``both``
    when the discrepancy itself is the bug, e.g. the UI renders a value the backend never stored).

    The returned ``REPORTED`` observation is stored with the case evidence; the next analysis marks the
    conflict resolved and stops blocking on it. ``note`` must already be sanitized by the caller.
    """
    if trusted not in ("visual", "machine", "reported", "both"):
        raise ValueError("trusted must be visual, machine, reported or both")
    return Observation(
        id=resolution_id,
        case_id=case_id,
        fact_kind=FactKind.REPORTED,
        text_sanitized=f"Conflict {conflict.id} resolved: {trusted} evidence is authoritative"[:4000],
        confidence_class=ConfidenceClass.UNCERTAIN,
        extractor="manual",
        data={
            "kind": RESOLUTION_KIND,
            "fingerprint": conflict.fingerprint,
            "conflict_id": conflict.id,
            "trusted": trusted,
            "author": author[:200],
            "note": note[:500],
        },
    )
