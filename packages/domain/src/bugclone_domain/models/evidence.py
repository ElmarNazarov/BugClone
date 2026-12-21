# SPDX-License-Identifier: Apache-2.0
"""Observations, hypotheses, code references and capture evidence bundles (§4.1, §8, §12.2)."""

from __future__ import annotations

from datetime import datetime
from typing import Any, Literal

from pydantic import Field, model_validator

from bugclone_domain.enums import ConfidenceClass, FactKind, HypothesisState
from bugclone_domain.models.common import LenientModel, Locator, StrictModel, omit_empty, omit_none
from bugclone_domain.version import EVIDENCE_BUNDLE_SCHEMA


class Observation(StrictModel):
    """A fact extracted from evidence. OBSERVED/CONFIRMED requires a source locator (FR-08)."""

    id: str
    case_id: str
    source_artifact_id: str | None = None
    locator: Locator | None = None
    fact_kind: FactKind
    text_sanitized: str = Field(max_length=4000)
    confidence_class: ConfidenceClass = ConfidenceClass.UNCERTAIN
    extractor: str = Field(default="deterministic", description="parser / ocr / model id that produced it")
    data: dict[str, Any] = Field(default_factory=dict)


class Hypothesis(StrictModel):
    id: str
    case_id: str
    run_id: str | None = None
    statement: str = Field(max_length=2000)
    evidence_refs: list[str] = Field(default_factory=list)
    predicted_signal: str = ""
    test_plan_ref: str | None = None
    state: HypothesisState = HypothesisState.HYPOTHESIS
    created_at: datetime | None = None


class MissingInput(StrictModel):
    field: str
    question: str
    reason: str = ""
    blocking: bool = True


class CodeReference(StrictModel):
    """file:line@SHA anchor (FR-20). ``verified`` = file and line exist at that commit."""

    path: str
    line: int = Field(ge=1)
    commit: str | None = None
    symbol: str | None = None
    excerpt: str | None = Field(default=None, max_length=400)
    verified: bool = False


# ------------------------------------------------------------------------------ evidence conflicts (FT-06)
#: Evidence modality: OCR of screenshots/keyframes, machine records (HAR, logs, traces...), the reporter's text.
ConflictModality = Literal["visual", "machine", "reported"]
ConflictKind = Literal["status_mismatch", "failure_not_captured", "no_error_logged", "value_mismatch"]
#: Which modality a human trusts when resolving a conflict; ``both`` = the discrepancy itself is the bug.
ConflictTrust = Literal["visual", "machine", "reported", "both"]
ConfidenceImpact = Literal["none", "contested_evidence", "all_hypotheses"]


class ConflictSide(LenientModel):
    """One piece of evidence taking part in a conflict, with its exact source (FR-08).

    ``claim`` is the short sanitized statement of the conflicting value; ``values``/``statuses`` are the
    numbers it carries.
    """

    modality: ConflictModality
    observation_id: str
    source_artifact_id: str | None = None
    locator: Locator | None = None
    extractor: str | None = None
    confidence: ConfidenceClass
    claim: str = Field(max_length=300)
    values: list[float] = Field(default_factory=list)
    statuses: list[int] = Field(default_factory=list)
    excerpt: str = Field(default="", max_length=300)


class PredicateCheck(LenientModel):
    """The case expectation evaluated on one modality's values."""

    comparison: str
    outcome: Literal["violated", "holds", "unknown"]
    detail: str = ""


class DiffSide(LenientModel):
    """What one modality says: values of the expectation's fields, failure statuses, and the expectation
    evaluated on those values (``violated`` = this evidence shows the bug)."""

    modality: ConflictModality
    values: dict[str, list[float]] = Field(default_factory=dict)
    statuses: list[int] = Field(default_factory=list)
    checks: list[PredicateCheck] = Field(default_factory=list)


class FieldDifference(LenientModel):
    """Disagreeing values of one field between two modalities."""

    field: str
    left: ConflictModality
    left_values: list[float]
    right: ConflictModality
    right_values: list[float]
    delta: float | None = None


class VisualDiffRef(LenientModel):
    """A pixel/text difference between a reference and an actual screenshot (visual laboratory)."""

    observation_id: str
    source_artifact_id: str | None = None
    locator: Locator | None = None
    expected_artifact_id: str | None = None
    diff_ratio: float | None = None
    text_differences: list[dict[str, Any]] = Field(default_factory=list)


class ExpectedActualDiff(LenientModel):
    """``expected``: the case expectation (and ``reference_values`` read from reference screenshots);
    ``sides``: what each modality shows; ``differences``: disagreeing values between modalities."""

    expected: str | None = None
    comparisons: list[str] = Field(default_factory=list)
    reference_values: dict[str, list[float]] = Field(default_factory=dict)
    sides: list[DiffSide] = Field(default_factory=list)
    differences: list[FieldDifference] = Field(default_factory=list)
    visual_differences: list[VisualDiffRef] = Field(default_factory=list)


class ConflictResolution(LenientModel):
    """A human decision on a conflict, as recorded with the case evidence (a ``REPORTED`` observation)."""

    observation_id: str | None = Field(default=None, description="The REPORTED resolution observation")
    trusted: ConflictTrust | None = None
    author: str | None = Field(default=None, max_length=200, description="Principal id of the human")
    note: str = Field(default="", max_length=2000)
    conflict_id: str | None = None
    created_at: datetime | None = None


class EvidenceConflict(LenientModel):
    """Two evidence modalities disagree (FT-06; added in 0.11, mirrors ``bugclone_analysis.EvidenceConflict``).

    The analysis never decides which side is right: ``blocking`` = planning cannot proceed until a human
    resolves the conflict (``resolution``); ``confidence_impact`` states how the conflict lowers confidence
    (``all_hypotheses`` for a strong conflict, ``contested_evidence`` - only hypotheses resting on the
    sides - for a weak one, ``none`` once resolved). When the producer leaves it unset it is derived from
    ``resolved`` and ``severity`` with exactly that rule.
    """

    id: str
    fingerprint: str
    subject: str = Field(description="What the sides disagree on: http_status or a field of the expectation")
    kind: ConflictKind
    severity: Literal["strong", "weak"]
    blocking: bool = Field(default=False, description="Planning is withheld until a human resolves it")
    resolved: bool = False
    resolution: ConflictResolution | None = None
    summary: str = Field(max_length=1000)
    question: str | None = Field(default=None, max_length=1000, description="Question for the reporter")
    sides: list[ConflictSide] = Field(default_factory=list, description="The conflicting evidence references")
    diff: ExpectedActualDiff = Field(default_factory=ExpectedActualDiff)
    confidence_impact: ConfidenceImpact | None = None

    @model_validator(mode="after")
    def _derive_confidence_impact(self) -> EvidenceConflict:
        if self.confidence_impact is None:
            if self.resolved:
                self.confidence_impact = "none"
            else:
                self.confidence_impact = "all_hypotheses" if self.severity == "strong" else "contested_evidence"
        return self

    def observation_ids(self) -> list[str]:
        return [s.observation_id for s in self.sides]


class AnalysisResult(StrictModel):
    """Analysis of a case. ``conflicts`` (added in 0.11, serialized only when non-empty) lists the evidence
    conflicts the analysis also records as ``CONFLICT`` observations (FT-06)."""

    case_id: str
    observations: list[Observation] = Field(default_factory=list)
    hypotheses: list[Hypothesis] = Field(default_factory=list)
    missing_inputs: list[MissingInput] = Field(default_factory=list)
    code_refs: list[CodeReference] = Field(default_factory=list)
    proposed_plan_id: str | None = None
    verdict_hint: Literal["NEEDS_INPUT", "HYPOTHESIS_ONLY", "PLAN_READY"] = "NEEDS_INPUT"
    warnings: list[str] = Field(default_factory=list)
    conflicts: list[EvidenceConflict] = Field(
        default_factory=list, description="Evidence conflicts (FT-06; added in 0.11)", exclude_if=omit_empty
    )


class CaptureEvent(StrictModel):
    """Browser capture event (§12.2). No input values, keystrokes, headers or cookies.

    Added in 0.9 (serialized only when set): ``duration_ms`` - request duration of a ``network`` event;
    ``message`` - the redacted, bounded text of a ``console_error``/``error`` event (masked by the
    recorder before it is stored; never input values).
    """

    event_id: str
    relative_ms: int = Field(ge=0)
    type: Literal["navigation", "click", "input", "submit", "network", "console_error", "error", "screenshot", "marker"]
    locator_candidates: list[str] = Field(default_factory=list)
    url_pattern: str | None = None
    method: str | None = None
    status: int | None = None
    frame_id: str | None = None
    error_class: str | None = None
    artifact_refs: list[str] = Field(default_factory=list)
    duration_ms: int | None = Field(default=None, ge=0, exclude_if=omit_none)
    message: str | None = Field(default=None, max_length=1000, exclude_if=omit_none)


class EvidenceBundleArtifact(StrictModel):
    name: str
    sha256: str
    media_type: str
    bytes: int


class EvidenceBundle(StrictModel):
    """Local capture export ``.bugclone-evidence.json`` (FR-06)."""

    schema_version: Literal["bugclone.evidence-bundle.v1"] = EVIDENCE_BUNDLE_SCHEMA
    created_at: datetime
    recorder: str = "bugclone-capture"
    recorder_version: str = "0"
    browser: str | None = None
    origin_allowlist: list[str] = Field(min_length=1)
    events: list[CaptureEvent] = Field(default_factory=list)
    artifacts: list[EvidenceBundleArtifact] = Field(default_factory=list)
    redactions: list[str] = Field(default_factory=list)
