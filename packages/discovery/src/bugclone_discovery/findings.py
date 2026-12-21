# SPDX-License-Identifier: Apache-2.0
"""Finding classification, normalized signatures and dedup (BD-15, BD-16, DT-12, §21.6).

The fingerprint is a hash over the *normalized* failure signature: rule kind, invariant id/version,
operation, status class, error code and predicate text. Volatile values (ids, timestamps, counts)
never enter it, so repeated occurrences group while distinct invariants/signatures stay separate.
Every occurrence keeps its own context (episode, seed, actions, evidence).
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime
from typing import Any

from bugclone_discovery.invariants import Violation
from bugclone_domain.canonical import content_hash
from bugclone_domain.enums import FindingStatus
from bugclone_domain.models.common import utcnow

SEVERITY_ORDER = {"low": 0, "medium": 1, "high": 2, "critical": 3}
MAX_OCCURRENCES_IN_MEMORY = 20
REPORTABLE = frozenset(
    {
        FindingStatus.CANDIDATE,
        FindingStatus.NEEDS_ORACLE_REVIEW,
        FindingStatus.VERIFIED_DEFECT,
        FindingStatus.FLAKY,
        FindingStatus.OBSERVATION,
    }
)
"""Statuses that report a (possible) defect; EXPECTED_BEHAVIOR/INFRA_ERROR/DISMISSED/DUPLICATE do not."""


def classify(violation: Violation) -> tuple[FindingStatus, str]:
    """(status, confidence) of a first observation. VERIFIED_DEFECT is never assigned here: only a linked
    case with a strict VERIFIED_REPRODUCTION promotes a finding (BD-17)."""
    if violation.rule_kind == "expected_rejection":
        return FindingStatus.EXPECTED_BEHAVIOR, "observation"
    if violation.rule_kind == "infra":
        return FindingStatus.INFRA_ERROR, "observation"
    if violation.rule_kind == "undeclared_status":
        return FindingStatus.OBSERVATION, "observation"
    if violation.strict_capable:
        return FindingStatus.CANDIDATE, "strict"
    return FindingStatus.NEEDS_ORACLE_REVIEW, "observation"


def fingerprint(violation: Violation) -> str:
    status_class = f"{violation.http_status // 100}xx" if violation.http_status else None
    return content_hash(
        {
            "rule": violation.rule_kind,
            "invariant": violation.invariant_id,
            "version": violation.invariant_version,
            "operation": violation.operation_id,
            "status_class": status_class,
            "error_code": violation.error_code,
            "predicate": violation.predicate,
        }
    )


def grouping_key(
    *, project_id: str, revision: str, fingerprint_value: str, invariant: str | None, version: int | None, profile: str
) -> str:
    """§21.6 candidate grouping key (project, revision, oracle/invariant version, signature, profile)."""
    return content_hash(
        {
            "project": project_id,
            "revision": revision,
            "invariant": invariant,
            "version": version,
            "signature": fingerprint_value,
            "profile": profile,
        }
    )


@dataclass
class RecordedRequest:
    """One executed request of an episode, as replayable data (no credentials, synthetic values)."""

    name: str
    operation_id: str
    method: str
    path: str
    actor: str | None
    body: Any = None
    query: dict[str, str] = field(default_factory=dict)
    status: int | None = None
    step: int = 0
    kind: str = "http"
    sql: str | None = None

    def as_action(self) -> dict[str, Any]:
        data: dict[str, Any] = {
            "name": self.name,
            "kind": self.kind,
            "operation_id": self.operation_id,
            "method": self.method,
            "path": self.path,
            "actor": self.actor,
            "status": self.status,
            "step": self.step,
        }
        if self.body is not None:
            data["body"] = self.body
        if self.query:
            data["query"] = self.query
        if self.sql:
            data["sql"] = self.sql
        return data


@dataclass
class Occurrence:
    episode_key: str
    episode_seed: int
    strategy: str
    step: int
    actions: list[RecordedRequest]
    trigger_step: int
    evidence_ref: str | None = None
    state_before: str | None = None
    state_after: str | None = None
    occurred_at: datetime = field(default_factory=utcnow)

    def context(self) -> dict[str, Any]:
        return {
            "episode_key": self.episode_key,
            "seed": self.episode_seed,
            "strategy": self.strategy,
            "step": self.step,
            "trigger_step": self.trigger_step,
            "state_before": self.state_before,
            "state_after": self.state_after,
            "actions": [a.as_action() for a in self.actions][:200],
        }


@dataclass
class EngineFinding:
    """A deduplicated finding inside one campaign run of the engine."""

    fingerprint: str
    violation: Violation
    status: FindingStatus
    confidence: str
    occurrences: list[Occurrence] = field(default_factory=list)
    first_seen_at: datetime = field(default_factory=utcnow)
    last_seen_at: datetime = field(default_factory=utcnow)
    triage: dict[str, Any] = field(default_factory=dict)
    occurrence_count: int = 0

    @property
    def severity(self) -> str:
        return self.violation.severity

    @property
    def reportable(self) -> bool:
        return self.status in REPORTABLE

    def add(self, occurrence: Occurrence) -> None:
        self.occurrence_count += 1
        if len(self.occurrences) < MAX_OCCURRENCES_IN_MEMORY:
            self.occurrences.append(occurrence)
        self.last_seen_at = occurrence.occurred_at

    def spec_payload(self) -> dict[str, Any]:
        """JSON stored with the finding: typed rule data plus the first occurrence (replayable)."""
        v = self.violation
        first = self.occurrences[0] if self.occurrences else None
        scoped = None
        if v.probe is not None:
            scoped = next(
                (p.model_dump(mode="json") for p in v.probe.invariant.store_predicates if p.id == v.probe.predicate_id),
                None,
            )
        return {
            "scoped_predicate": scoped,
            "severity": v.severity,
            "rule_kind": v.rule_kind,
            "invariant_id": v.invariant_id,
            "invariant_version": v.invariant_version,
            "strict_capable": v.strict_capable,
            "predicate": v.predicate,
            "operation_id": v.operation_id,
            "http_status": v.http_status,
            "error_code": v.error_code,
            "request_name": v.request_name,
            "probe_sql": v.probe.sql if v.probe else None,
            "probe_predicate_id": v.probe.predicate_id if v.probe else None,
            "api_invariant": v.api_invariant.model_dump(mode="json") if v.api_invariant else None,
            "negative_control_recipe": (
                v.probe.invariant.negative_control_recipe
                if v.probe
                else v.api_invariant.negative_control_recipe
                if v.api_invariant
                else None
            ),
            "details": v.details,
            "first_occurrence": first.context() if first else None,
            "triage": self.triage,
        }


class FindingBook:
    """Dedup by fingerprint; preserves every occurrence."""

    def __init__(self) -> None:
        self.by_fingerprint: dict[str, EngineFinding] = {}

    def record(self, violation: Violation, occurrence: Occurrence) -> tuple[EngineFinding, bool]:
        fp = fingerprint(violation)
        existing = self.by_fingerprint.get(fp)
        if existing is not None:
            existing.add(occurrence)
            if SEVERITY_ORDER.get(violation.severity, 0) > SEVERITY_ORDER.get(existing.violation.severity, 0):
                existing.violation.severity = violation.severity
            return existing, False
        status, confidence = classify(violation)
        finding = EngineFinding(fp, violation, status, confidence, first_seen_at=occurrence.occurred_at)
        finding.add(occurrence)
        self.by_fingerprint[fp] = finding
        return finding, True

    def findings(self) -> list[EngineFinding]:
        return sorted(
            self.by_fingerprint.values(),
            key=lambda f: (-SEVERITY_ORDER.get(f.severity, 0), f.first_seen_at, f.fingerprint),
        )
