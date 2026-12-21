# SPDX-License-Identifier: Apache-2.0
"""Async event / WebSocket oracle (FP-11, FT-09, FT-10).

Judges an :class:`~bugclone_dependencies.events.EventRunRecord` against an :class:`EventOracleSpec`
(derived from the :class:`~bugclone_domain.models.platform.EventPlan` by default):

* **count** per ``expect`` step: ``min_count`` (non-delivery → ``missing``) and ``max_count``
  (idempotency / duplicate processing → ``duplicate``; default exactly once). Deliveries that share a
  ``message_id`` count once — transport-level redelivery to the observer is not app behavior.
* **time bound**: first matching delivery later than ``within_ms`` after the step started → ``late``.
* **partial order** ``(a, b)``: first occurrence of ``a`` precedes first occurrence of ``b`` → else ``order``.
* **payload**: deliveries that match channel/key/token but not the expected payload subset → ``payload_mismatch``
  (only reported when no delivery matched the payload at all).
* optional ``forbid_unexpected``: deliveries on observed channels that no expectation explains → ``unexpected``.

Outcome: infra errors → ``INFRA_ERROR``; budget exceeded → ``TIMEOUT``; no violations → ``PASS``; violation set
equal to the declared ``target_violations`` → ``MATCHED_FAILURE``; other violations → ``DIFFERENT_FAILURE``; with
no declared target, violations are ``INCONCLUSIVE`` (the produced signature can become the reference).

``EventPlan.retry_conditions`` tokens understood here: ``allow_duplicates:<step_id>`` (no upper bound),
``optional:<step_id>`` (``min_count`` 0), ``at_most:<step_id>=<n>``. Unknown tokens are rejected.
"""

from __future__ import annotations

import re
from typing import Any, Literal

from pydantic import Field, model_validator

from bugclone_dependencies.events import EventRunRecord, ObservedEvent, delivery_matches
from bugclone_dependencies.matching import subset_match
from bugclone_domain.enums import OracleOutcome
from bugclone_domain.errors import ValidationFailedError
from bugclone_domain.models.common import StrictModel
from bugclone_domain.models.oracle import AssertionResult, FailureSignature
from bugclone_domain.models.platform import EventPlan, EventStep

ViolationKind = Literal["missing", "duplicate", "late", "order", "unexpected", "payload_mismatch"]
_RETRY_TOKEN = re.compile(r"^(allow_duplicates|optional):([A-Za-z0-9_\-\.]+)$|^at_most:([A-Za-z0-9_\-\.]+)=(\d+)$")


class EventExpectation(StrictModel):
    step_id: str
    min_count: int = Field(default=1, ge=0)
    max_count: int | None = Field(default=1, ge=0)
    within_ms: int | None = Field(default=None, ge=1)
    payload_subset: Any | None = None

    @model_validator(mode="after")
    def _bounds(self) -> EventExpectation:
        if self.max_count is not None and self.max_count < self.min_count:
            raise ValueError("max_count must be >= min_count")
        return self


class ViolationKey(StrictModel):
    kind: ViolationKind
    step_id: str | None = None

    def token(self) -> str:
        return f"{self.kind}:{self.step_id or '*'}"


class EventViolation(StrictModel):
    kind: ViolationKind
    step_id: str | None = None
    detail: str
    observed_count: int | None = None
    seqs: list[int] = Field(default_factory=list)

    def key(self) -> ViolationKey:
        return ViolationKey(kind=self.kind, step_id=self.step_id)


class EventOracleSpec(StrictModel):
    plan_id: str
    expectations: list[EventExpectation] = Field(default_factory=list)
    partial_order: list[tuple[str, str]] = Field(default_factory=list)
    forbid_unexpected: bool = False
    target_violations: list[ViolationKey] = Field(default_factory=list)

    @classmethod
    def from_plan(
        cls,
        plan: EventPlan,
        *,
        target_violations: list[ViolationKey] | None = None,
        forbid_unexpected: bool = False,
        overrides: dict[str, EventExpectation] | None = None,
    ) -> EventOracleSpec:
        step_ids = {s.step_id for s in plan.steps}
        if len(step_ids) != len(plan.steps):
            raise ValidationFailedError("event plan has duplicate step ids")
        for a, b in plan.expected_partial_order:
            if a not in step_ids or b not in step_ids:
                raise ValidationFailedError("expected_partial_order references an unknown step id")
        expectations: dict[str, EventExpectation] = {}
        for step in plan.steps:
            if step.action == "expect":
                expectations[step.step_id] = EventExpectation(
                    step_id=step.step_id,
                    within_ms=step.timeout_ms,
                    payload_subset=step.payload if isinstance(step.payload, dict) else None,
                )
        for token in plan.retry_conditions:
            m = _RETRY_TOKEN.match(token.strip())
            if not m:
                raise ValidationFailedError(f"unsupported retry condition token {token!r}")
            if m.group(1):
                kind, sid = m.group(1), m.group(2)
                n = None
            else:
                kind, sid, n = "at_most", m.group(3), int(m.group(4))
            if sid not in expectations:
                raise ValidationFailedError(f"retry condition {token!r} does not reference an expect step")
            exp = expectations[sid]
            if kind == "allow_duplicates":
                expectations[sid] = exp.model_copy(update={"max_count": None})
            elif kind == "optional":
                expectations[sid] = exp.model_copy(update={"min_count": 0})
            else:
                expectations[sid] = exp.model_copy(update={"max_count": max(n or 0, exp.min_count)})
        for sid, exp in (overrides or {}).items():
            if sid not in expectations:
                raise ValidationFailedError("override references a step that is not an expect step")
            expectations[sid] = exp
        return cls(
            plan_id=plan.plan_id,
            expectations=list(expectations.values()),
            partial_order=list(plan.expected_partial_order),
            forbid_unexpected=forbid_unexpected,
            target_violations=list(target_violations or []),
        )


class EventOracleResult(StrictModel):
    plan_id: str
    outcome: OracleOutcome
    violations: list[EventViolation] = Field(default_factory=list)
    assertions: list[AssertionResult] = Field(default_factory=list)
    matched_counts: dict[str, int] = Field(default_factory=dict)
    signature: FailureSignature | None = None
    notes: list[str] = Field(default_factory=list)


def _distinct(events: list[ObservedEvent]) -> list[ObservedEvent]:
    seen: set[str] = set()
    out: list[ObservedEvent] = []
    for e in events:
        if e.message_id is not None:
            if e.message_id in seen:
                continue
            seen.add(e.message_id)
        out.append(e)
    return out


def _first_seq(step: EventStep, record: EventRunRecord, expect_hits: dict[str, list[ObservedEvent]]) -> int | None:
    if step.action == "expect":
        hits = expect_hits.get(step.step_id) or []
        return hits[0].seq if hits else None
    for e in record.events:
        if e.step_id == step.step_id and e.direction == "published":
            return e.seq
    return None


def evaluate_events(plan: EventPlan, record: EventRunRecord, spec: EventOracleSpec | None = None) -> EventOracleResult:
    spec = spec or EventOracleSpec.from_plan(plan)
    steps = {s.step_id: s for s in plan.steps}
    started = {r.step_id: r.started_ms for r in record.steps}
    violations: list[EventViolation] = []
    assertions: list[AssertionResult] = []
    expect_hits: dict[str, list[ObservedEvent]] = {}
    explained: set[int] = set()
    counts: dict[str, int] = {}

    candidates_by_step: dict[str, list[ObservedEvent]] = {}
    for exp in spec.expectations:
        step = steps.get(exp.step_id)
        if step is None or step.action != "expect":
            raise ValidationFailedError(f"expectation {exp.step_id!r} does not reference an expect step")
        probe = step.model_copy(update={"payload": None})
        candidates = [e for e in record.events if delivery_matches(e, probe)]
        subset = exp.payload_subset
        hits = [e for e in candidates if subset is None or subset_match(e.payload, subset)]
        explained.update(e.seq for e in hits)
        candidates_by_step[exp.step_id] = candidates
        expect_hits[exp.step_id] = _distinct(hits)

    for exp in spec.expectations:
        subset = exp.payload_subset
        hits = expect_hits[exp.step_id]
        # Deliveries on the same channel/key/token that no expectation explains: a payload mismatch
        # rather than a plain non-delivery.
        candidates = [e for e in candidates_by_step[exp.step_id] if e.seq not in explained]
        n = len(hits)
        counts[exp.step_id] = n
        ok_count = n >= exp.min_count and (exp.max_count is None or n <= exp.max_count)
        assertions.append(
            AssertionResult(
                id=f"event:{exp.step_id}:count",
                phase="expected",
                passed=ok_count,
                expected={"min": exp.min_count, "max": exp.max_count},
                actual=n,
                message=f"deliveries matching step {exp.step_id}",
            )
        )
        if n < exp.min_count:
            if candidates and subset is not None:
                violations.append(
                    EventViolation(
                        kind="payload_mismatch",
                        step_id=exp.step_id,
                        detail="deliveries arrived but none matched the expected payload subset",
                        observed_count=len(_distinct(candidates)),
                        seqs=[e.seq for e in candidates][:20],
                    )
                )
            else:
                violations.append(
                    EventViolation(
                        kind="missing", step_id=exp.step_id, detail="expected delivery not observed", observed_count=n
                    )
                )
        if exp.max_count is not None and n > exp.max_count:
            violations.append(
                EventViolation(
                    kind="duplicate",
                    step_id=exp.step_id,
                    detail=f"observed {n} distinct deliveries, at most {exp.max_count} allowed (idempotency)",
                    observed_count=n,
                    seqs=[e.seq for e in hits][:20],
                )
            )
        if hits and exp.within_ms is not None:
            anchor = started.get(exp.step_id, 0)
            latency = hits[0].at_ms - anchor
            on_time = latency <= exp.within_ms
            assertions.append(
                AssertionResult(
                    id=f"event:{exp.step_id}:within",
                    phase="expected",
                    passed=on_time,
                    expected=exp.within_ms,
                    actual=max(latency, 0),
                    message="first delivery latency (ms) after the expect step started",
                )
            )
            if not on_time:
                violations.append(
                    EventViolation(
                        kind="late",
                        step_id=exp.step_id,
                        detail=f"first delivery after {latency} ms (bound {exp.within_ms} ms)",
                        seqs=[hits[0].seq],
                    )
                )

    for a, b in spec.partial_order:
        sa = steps.get(a)
        sb = steps.get(b)
        if sa is None or sb is None:
            raise ValidationFailedError("partial order references an unknown step id")
        qa, qb = _first_seq(sa, record, expect_hits), _first_seq(sb, record, expect_hits)
        aid = f"event:order:{a}<{b}"
        if qa is None or qb is None:
            assertions.append(
                AssertionResult(
                    id=aid,
                    phase="expected",
                    passed=False,
                    expected="both observed",
                    actual=None,
                    message="order not decidable",
                )
            )
            continue
        ok = qa < qb
        assertions.append(
            AssertionResult(id=aid, phase="expected", passed=ok, expected=f"{a} before {b}", actual=[qa, qb])
        )
        if not ok:
            violations.append(
                EventViolation(kind="order", step_id=b, detail=f"{b} was observed before {a}", seqs=[qb, qa])
            )

    if spec.forbid_unexpected:
        observed_channels = {steps[e.step_id].channel for e in spec.expectations if e.step_id in steps}
        stray = [
            e
            for e in record.events
            if e.direction == "delivered" and e.channel in observed_channels and e.seq not in explained
        ]
        if stray:
            violations.append(
                EventViolation(
                    kind="unexpected",
                    step_id=None,
                    detail="deliveries that no expectation explains",
                    observed_count=len(stray),
                    seqs=[e.seq for e in stray][:20],
                )
            )

    notes: list[str] = []
    signature = None
    if violations:
        markers = sorted({v.key().token() for v in violations})
        signature = FailureSignature(
            kind="event_order",
            operation_id=plan.plan_id,
            stable_markers=markers,
            failed_check_ids=sorted({a.id for a in assertions if not a.passed}),
            predicate=f"event-plan:{plan.plan_id}",
        )
    if record.infra_errors:
        outcome = OracleOutcome.INFRA_ERROR
        notes.append("transport/infrastructure errors make this run non-evidential")
    elif record.budget_exceeded:
        outcome = OracleOutcome.TIMEOUT
        notes.append("event plan budget exceeded")
    elif not violations:
        outcome = OracleOutcome.PASS
    elif spec.target_violations:
        observed = {v.key().token() for v in violations}
        target = {t.token() for t in spec.target_violations}
        outcome = OracleOutcome.MATCHED_FAILURE if observed == target else OracleOutcome.DIFFERENT_FAILURE
        if outcome == OracleOutcome.DIFFERENT_FAILURE:
            notes.append(f"violations {sorted(observed)} differ from the declared target {sorted(target)}")
    else:
        outcome = OracleOutcome.INCONCLUSIVE
        notes.append("violations found but no target violation was declared; use the signature as a reference")
    return EventOracleResult(
        plan_id=plan.plan_id,
        outcome=outcome,
        violations=violations,
        assertions=assertions,
        matched_counts=counts,
        signature=signature,
        notes=notes,
    )
