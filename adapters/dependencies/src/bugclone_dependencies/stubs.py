# SPDX-License-Identifier: Apache-2.0
"""Stateful HTTP virtualization engine (FP-10, FT-08).

A :class:`StubSet` is a versioned, allowlisted set of :class:`StubRule` objects. ``StubRule`` extends the
shared :class:`bugclone_domain.models.platform.HttpStubRule` with query/header matchers, response
headers, stateful response sequences, priorities, scenarios, templating and jitter (see README
"Contract gaps"). Unknown requests are never forwarded anywhere: they get a typed ``STUB_NO_MATCH``
response and are journaled as mismatches with near-miss diagnostics (criteria names only).
"""

from __future__ import annotations

import asyncio
import json
import random
from dataclasses import dataclass
from datetime import datetime
from typing import Any, Literal

from pydantic import Field, PrivateAttr, field_validator, model_validator

from bugclone_dependencies._httpserver import AbortConnection, HttpRequest, HttpResponse
from bugclone_dependencies.clock import ClockConfig, StubClock
from bugclone_dependencies.matching import (
    MatcherError,
    PathPattern,
    body_failures,
    match_value,
    validate_body_matcher,
    validate_value_matcher,
)
from bugclone_dependencies.sanitize import REDACTED, digest, is_sensitive_key
from bugclone_dependencies.templating import TemplateContext, render, validate_template
from bugclone_domain.canonical import content_hash
from bugclone_domain.models.common import StrictModel
from bugclone_domain.models.platform import HttpStubRule

STUBSET_SCHEMA = "bugclone.http-stubs.v1"
FaultKind = Literal["none", "timeout", "rate_limit", "error", "reset"]
_CREDENTIAL_HEADERS = frozenset({"authorization", "proxy-authorization", "cookie", "set-cookie", "x-api-key"})
MAX_JOURNAL_BODY = 64 * 1024


class StubResponse(StrictModel):
    """One element of a stateful response sequence."""

    status: int = Field(default=200, ge=100, le=599)
    headers: dict[str, str] = Field(default_factory=dict)
    body: Any | None = None
    body_text: str | None = None
    delay_ms: int = Field(default=0, ge=0, le=60_000)
    fault: FaultKind = "none"

    @model_validator(mode="after")
    def _one_body(self) -> StubResponse:
        if self.body is not None and self.body_text is not None:
            raise ValueError("a stub response has either 'body' (JSON) or 'body_text', not both")
        return self


class StubRule(HttpStubRule):
    """Extended stub rule. All fields of the shared ``HttpStubRule`` keep their meaning."""

    priority: int = Field(default=0, description="Higher priority rules are tried first; ties keep file order")
    scenario: str = Field(default="default", pattern=r"^[A-Za-z0-9_\-\.]{1,64}$")
    query: dict[str, Any] = Field(default_factory=dict)
    headers: dict[str, Any] = Field(default_factory=dict)
    response_headers: dict[str, str] = Field(default_factory=dict)
    response_text: str | None = None
    responses: list[StubResponse] = Field(default_factory=list, description="Stateful sequence, one per match")
    sequence_mode: Literal["repeat_last", "cycle"] = "repeat_last"
    template: bool = False
    jitter_ms: int = Field(default=0, ge=0, le=10_000)
    retry_after_s: int = Field(default=1, ge=0, le=3600)
    timeout_hold_ms: int = Field(default=30_000, ge=0, le=120_000)

    _pattern: PathPattern | None = PrivateAttr(default=None)

    @field_validator("method")
    @classmethod
    def _method(cls, v: str) -> str:
        up = v.strip().upper()
        if up == "*":
            up = "ANY"
        if up not in {"ANY", "GET", "POST", "PUT", "PATCH", "DELETE", "HEAD", "OPTIONS"}:
            raise ValueError(f"unsupported HTTP method {v!r}")
        return up

    @field_validator("rule_id")
    @classmethod
    def _rule_id(cls, v: str) -> str:
        if not v or len(v) > 128:
            raise ValueError("rule_id must be 1..128 characters")
        return v

    @model_validator(mode="after")
    def _compile(self) -> StubRule:
        try:
            self._pattern = PathPattern.compile(self.path)
            for spec in [*self.query.values(), *self.headers.values()]:
                validate_value_matcher(spec)
            validate_body_matcher(self.body_matcher)
            if self.template:
                validate_template(self.response_body)
                validate_template(self.response_text)
                validate_template(self.response_headers)
                for resp in self.responses:
                    validate_template(resp.body)
                    validate_template(resp.body_text)
                    validate_template(resp.headers)
        except MatcherError as exc:
            raise ValueError(str(exc)) from exc
        if self.response_text is not None and self.response_body is not None:
            raise ValueError("a stub rule has either 'response_body' (JSON) or 'response_text', not both")
        self.headers = {k.lower(): v for k, v in self.headers.items()}
        return self

    @property
    def pattern(self) -> PathPattern:
        if self._pattern is None:
            self._pattern = PathPattern.compile(self.path)
        return self._pattern

    @classmethod
    def from_domain(cls, rule: HttpStubRule) -> StubRule:
        return cls.model_validate(rule.model_dump())

    def to_domain(self) -> HttpStubRule:
        """Lossy projection onto the shared contract (extensions are dropped)."""
        return HttpStubRule.model_validate({name: getattr(self, name) for name in HttpStubRule.model_fields})


class StubSet(StrictModel):
    schema_version: Literal["bugclone.http-stubs.v1"] = STUBSET_SCHEMA
    dependency_id: str = "http"
    rules: list[StubRule] = Field(default_factory=list)
    unmatched_status: int = Field(default=404, ge=400, le=599)
    initial_state: str = "started"
    initial_states: dict[str, str] = Field(default_factory=dict)
    clock: ClockConfig = Field(default_factory=ClockConfig)
    seed: int = 0
    journal_bodies: bool = True
    max_journal: int = Field(default=10_000, ge=1, le=1_000_000)

    @model_validator(mode="after")
    def _unique_ids(self) -> StubSet:
        ids = [r.rule_id for r in self.rules]
        dup = sorted({i for i in ids if ids.count(i) > 1})
        if dup:
            raise ValueError(f"duplicate stub rule ids: {dup}")
        return self

    def fingerprint(self) -> str:
        return content_hash(self)

    @classmethod
    def from_domain_rules(cls, rules: list[HttpStubRule], **kwargs: Any) -> StubSet:
        return cls(rules=[StubRule.from_domain(r) for r in rules], **kwargs)


class NearMiss(StrictModel):
    rule_id: str
    failed: list[str]


class JournalEntry(StrictModel):
    seq: int
    at: datetime
    method: str
    path: str
    query: dict[str, str] = Field(default_factory=dict)
    headers: dict[str, str] = Field(default_factory=dict)
    body: Any | None = None
    body_sha256: str | None = None
    body_bytes: int = 0
    matched: bool
    rule_id: str | None = None
    response_index: int | None = None
    status: int | None = None
    fault: str = "none"
    state_before: str | None = None
    state_after: str | None = None


class MismatchEntry(StrictModel):
    seq: int
    at: datetime
    method: str
    path: str
    closest: list[NearMiss] = Field(default_factory=list)


@dataclass
class StubDecision:
    entry: JournalEntry
    delay_ms: int
    response: HttpResponse | None = None
    abort: AbortConnection | None = None


def _journal_headers(headers: list[tuple[str, str]]) -> dict[str, str]:
    out: dict[str, str] = {}
    for name, value in headers:
        out[name] = REDACTED if (name in _CREDENTIAL_HEADERS or is_sensitive_key(name)) else value
    return out


class StubEngine:
    """Matching, state machine, sequences and journal. Safe for concurrent requests (one asyncio lock)."""

    def __init__(self, stubset: StubSet, clock: StubClock | None = None) -> None:
        self._lock = asyncio.Lock()
        self._stubset = stubset
        self.clock = clock or StubClock(stubset.clock)
        self._ordered: list[StubRule] = []
        self._states: dict[str, str] = {}
        self._hits: dict[str, int] = {}
        self._seq = 0
        self.journal: list[JournalEntry] = []
        self.mismatches: list[MismatchEntry] = []
        self._load(stubset)

    # ------------------------------------------------------------------ state management
    def _load(self, stubset: StubSet) -> None:
        self._stubset = stubset
        indexed = list(enumerate(stubset.rules))
        self._ordered = [r for _, r in sorted(indexed, key=lambda ir: (-ir[1].priority, ir[0]))]
        self._reset_state()

    def _reset_state(self) -> None:
        scenarios = {r.scenario for r in self._stubset.rules} | set(self._stubset.initial_states) | {"default"}
        self._states = {s: self._stubset.initial_states.get(s, self._stubset.initial_state) for s in scenarios}
        self._hits = {r.rule_id: 0 for r in self._stubset.rules}
        self._seq = 0
        self.journal = []
        self.mismatches = []

    @property
    def stubset(self) -> StubSet:
        return self._stubset

    async def replace(self, stubset: StubSet) -> None:
        async with self._lock:
            self._load(stubset)

    async def reset(self) -> None:
        async with self._lock:
            self._reset_state()
            self.clock.reset()

    def states(self) -> dict[str, str]:
        return dict(self._states)

    def hits(self) -> dict[str, int]:
        return dict(self._hits)

    def unused_rules(self) -> list[str]:
        return [rid for rid, n in self._hits.items() if n == 0]

    # ------------------------------------------------------------------ matching
    def _failures(self, rule: StubRule, req: HttpRequest) -> tuple[list[str], dict[str, str]]:
        failed: list[str] = []
        if rule.method != "ANY" and rule.method != req.method:
            failed.append("method")
        params = rule.pattern.match(req.path)
        if params is None:
            failed.append("path")
            params = {}
        qd = req.query_dict()
        for name, spec in rule.query.items():
            if not match_value(qd.get(name), spec, present=name in qd, stringly=True):
                failed.append(f"query:{name}")
        for name, spec in rule.headers.items():
            value = req.header(name)
            if not match_value(value, spec, present=value is not None, stringly=True):
                failed.append(f"header:{name}")
        if rule.body_matcher:
            body = req.json()
            if body is None and not req.is_json:
                failed.append("body:not_json")
            else:
                failed += body_failures(body, rule.body_matcher)
        if rule.state_in is not None and self._states.get(rule.scenario) != rule.state_in:
            failed.append("state")
        if rule.times is not None and self._hits.get(rule.rule_id, 0) >= rule.times:
            failed.append("times_exhausted")
        return failed, params

    async def decide(self, req: HttpRequest) -> StubDecision:
        async with self._lock:
            self._seq += 1
            seq = self._seq
            now = self.clock.now()
            near: list[tuple[tuple[bool, int], NearMiss]] = []
            chosen: StubRule | None = None
            params: dict[str, str] = {}
            for rule in self._ordered:
                failed, p = self._failures(rule, req)
                if not failed:
                    chosen, params = rule, p
                    break
                if "path" not in failed or len(failed) <= 2:
                    # Rank: rules whose path matched first, then by number of failed criteria.
                    near.append((("path" in failed, len(failed)), NearMiss(rule_id=rule.rule_id, failed=failed)))
            entry = self._entry(seq, now, req)
            if chosen is None:
                return self._no_match(seq, now, req, entry, near)
            return self._respond(seq, now, req, entry, chosen, params)

    def _entry(self, seq: int, now: datetime, req: HttpRequest) -> JournalEntry:
        body_json = req.json() if self._stubset.journal_bodies and len(req.body) <= MAX_JOURNAL_BODY else None
        return JournalEntry(
            seq=seq,
            at=now,
            method=req.method,
            path=req.path,
            query={k: (REDACTED if is_sensitive_key(k) else v) for k, v in req.query},
            headers=_journal_headers(req.headers),
            body=body_json,
            body_sha256=digest(req.body) if req.body else None,
            body_bytes=len(req.body),
            matched=False,
        )

    def _append(self, entry: JournalEntry) -> None:
        self.journal.append(entry)
        if len(self.journal) > self._stubset.max_journal:
            del self.journal[0 : len(self.journal) - self._stubset.max_journal]

    def _no_match(
        self,
        seq: int,
        now: datetime,
        req: HttpRequest,
        entry: JournalEntry,
        near: list[tuple[tuple[bool, int], NearMiss]],
    ) -> StubDecision:
        closest = [nm for _, nm in sorted(near, key=lambda x: x[0])[:3]]
        self.mismatches.append(MismatchEntry(seq=seq, at=now, method=req.method, path=req.path, closest=closest))
        status = self._stubset.unmatched_status
        entry = entry.model_copy(update={"status": status})
        self._append(entry)
        payload = {
            "error": {
                "code": "STUB_NO_MATCH",
                "message": "no stub rule matched this request; unknown requests are denied",
                "seq": seq,
                "closest_rules": [nm.rule_id for nm in closest],
            }
        }
        resp = HttpResponse.json_response(
            status, payload, [("x-bugclone-stub", "no-match"), ("date", StubClock.http_date(now))]
        )
        return StubDecision(entry=entry, delay_ms=0, response=resp)

    def _respond(
        self, seq: int, now: datetime, req: HttpRequest, entry: JournalEntry, rule: StubRule, params: dict[str, str]
    ) -> StubDecision:
        self._hits[rule.rule_id] = self._hits.get(rule.rule_id, 0) + 1
        hits = self._hits[rule.rule_id]
        state_before = self._states.get(rule.scenario)
        index: int | None = None
        if rule.responses:
            n = len(rule.responses)
            index = hits - 1 if hits - 1 < n else (n - 1 if rule.sequence_mode == "repeat_last" else (hits - 1) % n)
            resp = rule.responses[index]
            delay = rule.delay_ms + resp.delay_ms
        else:
            resp = StubResponse(
                status=rule.response_status,
                body=rule.response_body,
                body_text=rule.response_text,
                fault=rule.fault,
            )
            delay = rule.delay_ms
        if rule.state_out is not None:
            self._states[rule.scenario] = rule.state_out
        if rule.jitter_ms:
            delay += random.Random(f"{self._stubset.seed}:{rule.rule_id}:{hits}").randint(0, rule.jitter_ms)  # noqa: S311
        headers = {**rule.response_headers, **resp.headers}
        body: Any = resp.body
        text = resp.body_text
        if rule.template:
            ctx = TemplateContext(
                method=req.method,
                path=req.path,
                path_params=params,
                query=req.query_dict(),
                headers={k: v for k, v in req.headers},
                body=req.json(),
                states=self._states,
                scenario=rule.scenario,
                hits=hits,
                seq=seq,
                now=now,
                seed=self._stubset.seed,
            )
            body = render(body, ctx)
            text = render(text, ctx) if text is not None else None
            headers = {k: str(render(v, ctx)) for k, v in headers.items()}
        update: dict[str, Any] = {
            "matched": True,
            "rule_id": rule.rule_id,
            "response_index": index,
            "fault": resp.fault,
            "state_before": state_before,
            "state_after": self._states.get(rule.scenario),
        }
        if resp.fault == "timeout":
            entry = entry.model_copy(update=update)
            self._append(entry)
            return StubDecision(
                entry=entry, delay_ms=delay, abort=AbortConnection(reset=False, hold_ms=rule.timeout_hold_ms)
            )
        if resp.fault == "reset":
            entry = entry.model_copy(update=update)
            self._append(entry)
            return StubDecision(entry=entry, delay_ms=delay, abort=AbortConnection(reset=True))
        status = resp.status
        if resp.fault == "rate_limit":
            status = 429
            headers.setdefault("retry-after", str(rule.retry_after_s))
            if body is None and text is None:
                body = {"error": {"code": "RATE_LIMITED", "message": "stubbed rate limit"}}
        elif resp.fault == "error":
            status = status if status >= 400 else 500
            if body is None and text is None:
                body = {"error": {"code": "STUB_ERROR", "message": "stubbed dependency error"}}
        update["status"] = status
        entry = entry.model_copy(update=update)
        self._append(entry)
        lower = {k.lower(): v for k, v in headers.items()}
        if text is not None:
            payload = str(text).encode("utf-8")
            lower.setdefault("content-type", "text/plain; charset=utf-8")
        elif body is not None:
            payload = json.dumps(body, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
            lower.setdefault("content-type", "application/json")
        else:
            payload = b""
        lower.setdefault("date", StubClock.http_date(now))
        lower["x-bugclone-stub-rule"] = rule.rule_id
        return StubDecision(
            entry=entry, delay_ms=delay, response=HttpResponse(status=status, headers=list(lower.items()), body=payload)
        )
