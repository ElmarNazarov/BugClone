"""Observations, hypotheses, code references and capture evidence bundles (§4.1, §8, §12.2)."""

from __future__ import annotations

from datetime import datetime
from typing import Any, Literal

from pydantic import Field

from bugclone_domain.enums import ConfidenceClass, FactKind, HypothesisState
from bugclone_domain.models.common import Locator, StrictModel, omit_none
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


class AnalysisResult(StrictModel):
    case_id: str
    observations: list[Observation] = Field(default_factory=list)
    hypotheses: list[Hypothesis] = Field(default_factory=list)
    missing_inputs: list[MissingInput] = Field(default_factory=list)
    code_refs: list[CodeReference] = Field(default_factory=list)
    proposed_plan_id: str | None = None
    verdict_hint: Literal["NEEDS_INPUT", "HYPOTHESIS_ONLY", "PLAN_READY"] = "NEEDS_INPUT"
    warnings: list[str] = Field(default_factory=list)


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
