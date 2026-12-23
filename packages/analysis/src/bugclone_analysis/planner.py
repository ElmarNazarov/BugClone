# SPDX-License-Identifier: Apache-2.0
"""Deterministic planner (no LLM): CaseSpec + evidence + AppSpec + OpenAPI + schema -> TestPlan.

Principles (FR-09, FR-19, FR-20, TH-01):

* Only operations present in the OpenAPI document, columns present in the schema, accounts declared
  by the app and commands approved in ``bugclone.app.yaml`` are used. Values come from evidence,
  the report text or documented examples - never invented. Anything missing becomes a concrete
  :class:`MissingInput` question.
* Quarantined (instruction-bearing) evidence never feeds planning.
* The produced :class:`OracleSpec` always compiles with ``compile_executable_plan``.
"""

from __future__ import annotations

import hashlib
import re
from collections.abc import Sequence
from dataclasses import dataclass, field
from typing import Any

from pydantic import ValidationError

from bugclone_analysis.codeindex import CodeIndex
from bugclone_analysis.conventions import AppConventions
from bugclone_analysis.ddl import SchemaInfo
from bugclone_analysis.evidence import EvidenceSet, ObservedRequest, observed_requests
from bugclone_analysis.openapi import FieldInfo, OpenApiIndex, Operation, safe_name
from bugclone_analysis.predicates import (
    Comparison,
    FieldRef,
    LiteralValue,
    extract_markers,
    parse_predicates,
    stem,
    stems_related,
    words,
)
from bugclone_analysis.screenshot import ground_screenshot
from bugclone_analysis.sqlgen import BindingProblem, UnsafeIdentifierError, bind_sql, find_table, quote_ident
from bugclone_domain.canonical import content_hash
from bugclone_domain.compile import compile_executable_plan
from bugclone_domain.enums import ConfidenceClass, HypothesisState
from bugclone_domain.errors import ValidationFailedError
from bugclone_domain.models.app import AppSpec
from bugclone_domain.models.case import CaseSpec
from bugclone_domain.models.dataset import ScopedPredicate
from bugclone_domain.models.evidence import CodeReference, Hypothesis, MissingInput
from bugclone_domain.models.oracle import (
    CommandAction,
    CommandExitCheck,
    CompareCheck,
    FixtureStrategy,
    HttpAction,
    HttpRequestSpec,
    HttpStatusCheck,
    NegativeControl,
    NoMarkerCheck,
    Normalization,
    OracleSpec,
    PlanProvenance,
    ReferenceFailure,
    Selector,
    SqlObservation,
    SqlValueCheck,
    TestPlan,
    UiAction,
    UiStep,
)

GENERIC_WORDS = frozenset(
    {
        "id",
        "ids",
        "quantity",
        "qty",
        "count",
        "total",
        "amount",
        "sum",
        "value",
        "number",
        "num",
        "status",
        "code",
        "the",
        "of",
        "by",
        "per",
        "is",
        "new",
        "get",
        "list",
        "api",
        "v1",
        "v2",
        "item",
        "items",
        "line",
        "lines",
        "data",
        "info",
        "detail",
        "details",
        "should",
        "must",
        "never",
        "be",
        "not",
        "and",
        "or",
        "returns",
        "return",
        "when",
        "with",
        "a",
        "an",
        "to",
        "in",
        "on",
        "for",
        "after",
    }
)
REPEAT_RE = re.compile(
    r"\b(twice|two times|2 times|two[- ]steps?|second time|again|re-?sent|re-?send|repeated|repeat|duplicate[ds]?|"
    r"double[ds]?|retried|retry)\b",
    re.IGNORECASE,
)
ALLOWED_REJECTION_STATUSES = (400, 409, 412, 422)
DEFAULT_TRIGGER_STATUSES = [200, 201, 202, 204, 400, 409, 422]
PROMPT_VERSION_DETERMINISTIC = "bugclone.analysis.deterministic.v1"
_OP_SYMBOLS = {"lt": "<", "le": "<=", "gt": ">", "ge": ">=", "eq": "==", "ne": "!="}


# ------------------------------------------------------------------------------------------- types
@dataclass(slots=True)
class PlanContext:
    case: CaseSpec
    evidence: EvidenceSet
    conventions: AppConventions
    api: OpenApiIndex | None
    schema: SchemaInfo | None
    app_spec: AppSpec | None
    code_index: CodeIndex | None = None


@dataclass(slots=True)
class Overrides:
    """Validated disambiguation choices (e.g. from the LLM planner role); must name existing operations."""

    trigger_operation: str | None = None
    observe_operation: str | None = None
    provenance: PlanProvenance | None = None


@dataclass(slots=True)
class PlannerOutcome:
    plan: TestPlan | None = None
    missing: list[MissingInput] = field(default_factory=list)
    hypotheses: list[Hypothesis] = field(default_factory=list)
    confidence: dict[str, ConfidenceClass] = field(default_factory=dict)
    code_refs: list[CodeReference] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)
    trigger_candidates: list[Operation] = field(default_factory=list)
    observe_candidates: list[Operation] = field(default_factory=list)
    has_environment: bool = False

    @property
    def blocking(self) -> list[MissingInput]:
        return [m for m in self.missing if m.blocking]

    def ask(self, field_name: str, question: str, reason: str = "", *, blocking: bool = True) -> None:
        if any(m.field == field_name for m in self.missing):
            return
        self.missing.append(
            MissingInput(field=field_name[:200], question=question[:1000], reason=reason[:500], blocking=blocking)
        )


@dataclass(slots=True)
class _Builder:
    requests: dict[str, HttpRequestSpec] = field(default_factory=dict)
    sql: dict[str, SqlObservation] = field(default_factory=dict)
    commands: dict[str, Any] = field(default_factory=dict)
    variables: dict[str, Any] = field(default_factory=dict)
    preconditions: list[Any] = field(default_factory=list)
    actions: list[Any] = field(default_factory=list)
    observe: list[Any] = field(default_factory=list)
    expected: list[Any] = field(default_factory=list)
    failed_ids: list[str] = field(default_factory=list)
    categories: list[str] = field(default_factory=list)
    predicates: list[str] = field(default_factory=list)
    markers: list[str] = field(default_factory=list)
    operation_id: str | None = None
    http_status: int | None = None
    error_code: str | None = None
    dynamic_fields: set[str] = field(default_factory=set)
    root_tables: list[str] = field(default_factory=list)
    scoped_predicates: list[dict[str, Any]] = field(default_factory=list)
    ops: list[Operation] = field(default_factory=list)
    #: invariants bound to API fields: (check id, observed operation, request name, comparison)
    http_invariants: list[tuple[str, Operation, str, Comparison]] = field(default_factory=list)


# ------------------------------------------------------------------------------------------- helpers
def planning_text(ctx: PlanContext) -> str:
    """Case text that is allowed to drive planning (quarantined fields excluded)."""
    q = ctx.evidence.quarantined_ids
    parts: list[str] = []
    if "case-title" not in q:
        parts.append(ctx.case.title)
    if ctx.case.description and "case-description" not in q:
        parts.append(ctx.case.description)
    if ctx.case.expected and "case-expected" not in q:
        parts.append(ctx.case.expected.text)
    if ctx.case.observed and "case-observed" not in q:
        parts.append(ctx.case.observed.text)
    return "\n".join(parts)


def _check_id(prefix: str, value: str) -> str:
    slug = re.sub(r"[^a-z0-9_-]+", "-", value.lower()).strip("-")
    return f"{prefix}-{slug}"[:64]


def _op_words(op: Operation) -> set[str]:
    raw = words(op.operation_id) + [w for seg in op.resource_segments() for w in words(seg)]
    return {stem(w) for w in raw if w not in GENERIC_WORDS}


def _resource_stems(op: Operation) -> set[str]:
    segments = op.resource_segments()
    return {stem(w) for w in words(segments[0])} if segments else set()


def _related(stems_a: set[str], stems_b: set[str]) -> bool:
    return any(stems_related(a, b) for a in stems_a for b in stems_b)


def _resolve_field(api: OpenApiIndex, op: Operation, ref: FieldRef) -> FieldInfo | None:
    fields = api.response_fields(op)
    dotted = ref.render()
    if dotted in fields:
        return fields[dotted]
    by_name = [f for key, f in fields.items() if key.split(".")[-1] == ref.name]
    if len(by_name) == 1:
        return by_name[0]
    if len(ref.parts) >= 2 and ref.name in fields:
        qualifier = stem(ref.parts[-2])
        if any(stems_related(qualifier, s) for s in _resource_stems(op)):
            return fields[ref.name]
    return None


def _number(text: str) -> int | float | str | bool:
    lowered = text.lower()
    if lowered in ("true", "false"):
        return lowered == "true"
    try:
        return int(text)
    except ValueError:
        try:
            return float(text)
        except ValueError:
            return text.strip("\"'")


# ------------------------------------------------------------------------------------------- planner
class DeterministicPlanner:
    def __init__(self, ctx: PlanContext, overrides: Overrides | None = None) -> None:
        self.ctx = ctx
        self.overrides = overrides or Overrides()
        self.out = PlannerOutcome()
        self.b = _Builder()
        self.text = planning_text(ctx)
        self.mentions: list[tuple[Operation, dict[str, str], ObservedRequest]] = []
        self.hyp_counter = 0

    # ------------------------------------------------------------------ entry point
    def run(self) -> PlannerOutcome:
        ctx, out = self.ctx, self.out
        out.has_environment = bool(ctx.api or ctx.schema or ctx.conventions.commands or ctx.app_spec)
        self._mentions()
        comparisons = self._expected_comparisons()
        observed_text = self._observed_text()
        markers = extract_markers(observed_text)
        observed_status = markers.http_status or next(
            (m[2].status for m in self.mentions if m[2].status and m[2].status >= 400), None
        )
        command = self._select_command(comparisons)
        if not out.has_environment:
            out.ask(
                "source",
                "Attach the application source revision (git commit) or an AppSpec/OpenAPI document so a "
                "sandbox and executable oracle can be built.",
                "no runnable environment is known for this case",
            )
        if comparisons is None and command is None:
            return self._finish(None)

        for cmp in comparisons or []:
            if cmp.is_status:
                self._plan_status(cmp, observed_status, markers.error_codes)
            elif cmp.has_aggregate:
                self._plan_sql(cmp)
            else:
                self._plan_fields(cmp)
        if command is not None:
            self._plan_command(command, observed_text)
        self._plan_screenshot()
        if ctx.app_spec is None and out.has_environment:
            out.ask(
                "app_spec",
                "Confirm the application environment (AppSpec) to launch; the plan uses default service names "
                f"'{ctx.conventions.api_service}'/'{ctx.conventions.db_service}'.",
                "no AppSpec supplied",
                blocking=False,
            )
        if not self.b.expected and not out.blocking:
            out.ask(
                "expected",
                "No checkable expectation could be bound to the application. Restate the expected behaviour as a "
                "predicate over API fields, HTTP status or database columns.",
                "nothing to check",
            )
        return self._finish(self._assemble())

    # ------------------------------------------------------------------ inputs
    def _expected_comparisons(self) -> list[Comparison] | None:
        case, out = self.ctx.case, self.out
        if case.expected is None:
            out.ask(
                "expected",
                "What is the expected behaviour? State a checkable predicate, e.g. 'shipped <= ordered', "
                "'status == 200' or 'total == sum(items)'.",
                "expected result is missing; BugClone does not invent expectations (FR-09)",
            )
            return None
        if "case-expected" in self.ctx.evidence.quarantined_ids:
            out.ask(
                "expected",
                "The expected-behaviour text contains instruction-like content and was quarantined. Restate the "
                "expectation as a plain predicate.",
                "expected text quarantined (prompt-injection guard)",
            )
            return None
        parsed = parse_predicates(case.expected.text)
        if not parsed.comparisons:
            if self.ctx.conventions.commands:
                return []
            out.ask(
                "expected",
                f"'{case.expected.text[:200]}' is not a checkable predicate. Rewrite it as '<field> <op> <value>', "
                "e.g. 'shipped <= ordered' or 'status == 200'.",
                "expected text could not be parsed",
            )
            return None
        for clause in parsed.unparsed:
            out.ask(
                f"expected.clause.{len(out.missing)}",
                f"The clause '{clause}' was not understood and is not checked; restate it as a predicate "
                "if it matters.",
                "unparsed clause",
                blocking=False,
            )
        return list(parsed.comparisons)

    def _observed_text(self) -> str:
        parts = []
        if self.ctx.case.observed and "case-observed" not in self.ctx.evidence.quarantined_ids:
            parts.append(self.ctx.case.observed.text)
        if "case-title" not in self.ctx.evidence.quarantined_ids:
            parts.append(self.ctx.case.title)
        parts.extend(o.text_sanitized for o in self.ctx.evidence.usable() if not o.id.startswith("case-"))
        return "\n".join(parts)

    def _mentions(self) -> None:
        api = self.ctx.api
        if api is None:
            return
        seen: set[tuple[str, str, int | None]] = set()
        for req in observed_requests(self.ctx.evidence, self.text):
            for op, values in api.find(req.method, req.path)[:1]:
                key = (op.operation_id, repr(sorted(values.items())), req.status)
                if key in seen:
                    continue
                seen.add(key)
                self.mentions.append((op, values, req))
        for op in api.operations:
            if re.search(rf"\b{re.escape(op.operation_id)}\b", self.text):
                if not any(m[0] is op for m in self.mentions):
                    self.mentions.append((op, {}, ObservedRequest(None, op.path, None, None, "case_text")))

    def _mentioned_ops(self, *, read: bool | None = None) -> list[Operation]:
        out: list[Operation] = []
        for op, _, _ in self.mentions:
            if read is not None and op.is_read != read:
                continue
            if op not in out:
                out.append(op)
        return out

    # ------------------------------------------------------------------ request construction
    def _request(self, op: Operation) -> str | None:
        """Add an HttpRequestSpec for ``op``; returns its name or None when inputs are missing."""
        name = safe_name(op.operation_id)
        if name in self.b.requests:
            return name
        ok = True
        for param in op.params:
            if param.location not in ("path", "query") or not (param.required or param.location == "path"):
                continue
            value = self._param_value(op, param.name, param.example if param.has_example else None, param.has_example)
            if value is None:
                ok = False
                self.out.ask(
                    f"variables.{param.name}",
                    f"Which synthetic value should be used for '{param.name}' in {op.label}? "
                    "Give the id from the report or evidence (BugClone does not guess identifiers).",
                    "required parameter without evidence or documented example",
                )
                continue
            if param.location == "path":
                self.b.variables.setdefault(param.name, value)
        query = {
            p.name: str(self.b.variables.get(p.name, self._param_value(op, p.name, p.example, p.has_example)))
            for p in op.params
            if p.location == "query" and p.required
        }
        body, body_ok = self._body(op)
        actor, actor_ok = self._actor(op)
        if not (ok and body_ok and actor_ok):
            return None
        self.b.requests[name] = HttpRequestSpec(
            method=op.method,  # type: ignore[arg-type]
            service=self.ctx.conventions.api_service,
            path=op.path,
            operation_id=op.operation_id,
            query=query,
            body=body,
            actor=actor,
        )
        if op not in self.b.ops:
            self.b.ops.append(op)
        if op.is_read and self.ctx.api is not None:
            self.b.dynamic_fields.update(self.ctx.api.dynamic_fields(op))
        return name

    def _param_value(self, op: Operation, param: str, example: Any, has_example: bool) -> Any:
        if param in self.b.variables:
            return self.b.variables[param]
        # Values seen in requests to the same resource family only (an "id" of /customers is not an order id).
        family = op.resource_segments()[:1]
        for mentioned, values, _ in self.mentions:
            if param in values and (mentioned is op or mentioned.resource_segments()[:1] == family):
                return _number(values[param])
        explicit = re.search(rf"\b{re.escape(param)}\s*[=:]\s*([A-Za-z0-9_\-]+)", self.text)
        if explicit:
            return _number(explicit.group(1))
        segments = op.path.strip("/").split("/")
        placeholder = "{" + param + "}"
        if placeholder in segments:
            index = segments.index(placeholder)
            resource = segments[index - 1] if index > 0 else ""
            noun = re.sub(r"(ies)$", "y", resource)
            noun = noun[:-1] if noun.endswith("s") and not noun.endswith("ss") else noun
            if noun:
                m = re.search(
                    rf"\b{re.escape(noun)}\s*(?:#|no\.?|number|id)?\s*[:#]?\s*(\d{{1,18}})\b", self.text, re.IGNORECASE
                )
                if m:
                    return int(m.group(1))
        if has_example and example is not None and not isinstance(example, dict | list):
            return example
        return None

    def _body(self, op: Operation) -> tuple[Any, bool]:
        if op.is_read or op.request_schema is None:
            return None, True
        if op.has_request_example and isinstance(op.request_example, dict):
            return op.request_example, True
        schema = self.ctx.api.schema(op.request_schema) if self.ctx.api else op.request_schema
        props: dict[str, Any] = schema.get("properties") or {}
        required = [r for r in schema.get("required", []) if isinstance(r, str)]
        body: dict[str, Any] = {}
        ok = True
        for prop in props:
            explicit = re.search(
                rf"\b{re.escape(prop)}\s*(?:[=:]|of|is)\s*(-?\d+(?:\.\d+)?|\"[^\"]{{0,80}}\"|true|false)(?!\w)",
                self.text,
                re.IGNORECASE,
            )
            prop_schema = self.ctx.api.schema(props[prop]) if self.ctx.api else props[prop]
            if explicit:
                body[prop] = _number(explicit.group(1))
            elif prop in required and "example" in prop_schema:
                body[prop] = prop_schema["example"]
            elif prop in required and "default" in prop_schema:
                body[prop] = prop_schema["default"]
            elif prop in required:
                ok = False
                self.out.ask(
                    f"request.{op.operation_id}.body.{prop}",
                    f"Which value should '{prop}' have in the {op.label} request body? It is required and the "
                    "API documents no example.",
                    "required body field without evidence or documented example",
                )
        if not body and op.request_required and not required:
            body = {}
        return (body if body or op.request_required else None), ok

    def _actor(self, op: Operation) -> tuple[str | None, bool]:
        if not op.requires_auth:
            return None, True
        accounts = self.ctx.conventions.accounts
        allowed = [a for a in accounts if not op.roles or a in op.roles]
        if not accounts:
            self.out.ask(
                f"actor.{op.operation_id}",
                f"{op.label} requires authentication, but the app declares no synthetic accounts. Which synthetic "
                "test account should be used?",
                "no synthetic accounts declared",
            )
            return None, False
        lowered = self.text.lower()
        mentioned = [
            a
            for a in allowed
            if re.search(
                r"\b" + r"[\s_\-]".join(re.escape(w) for w in re.split(r"[\s_\-]+", a.lower())) + r"\b", lowered
            )
        ]
        current = [r.actor for r in self.b.requests.values() if r.actor in allowed]
        for pool in (mentioned, current, allowed):
            unique = list(dict.fromkeys(pool))
            if len(unique) == 1:
                return unique[0], True
        self.out.ask(
            f"actor.{op.operation_id}",
            f"Which synthetic account should perform {op.label}? Allowed: {', '.join(allowed) or 'none'}.",
            "ambiguous actor",
        )
        return None, False

    # ------------------------------------------------------------------ status predicates
    def _plan_status(self, cmp: Comparison, observed_status: int | None, error_codes: tuple[str, ...]) -> None:
        api = self.ctx.api
        if api is None:
            self.out.ask(
                "openapi",
                f"'{cmp.render()}' needs the API description (OpenAPI) of the target service.",
                "no OpenAPI document",
            )
            return
        target = self._status_target()
        if target is None:
            return
        name = self._request(target)
        if name is None:
            return
        assert isinstance(cmp.right, LiteralValue) and isinstance(cmp.right.value, int)
        code = cmp.right.value
        check_id = _check_id("status", name)
        if cmp.op == "eq":
            check = HttpStatusCheck(id=check_id, request=name, equals=code, description=f"expected {cmp.render()}")
        else:
            allowed = [s for s in (target.documented_statuses() or [200]) if s != code] or [200]
            check = HttpStatusCheck(id=check_id, request=name, one_of=allowed, description=f"expected {cmp.render()}")
        self._precondition_for(target)
        if not any(isinstance(a, HttpAction) and a.request == name for a in self.b.actions):
            self.b.actions.append(HttpAction(request=name))
        # An explicit status expectation replaces a generic "succeeds or is rejected cleanly" check.
        self.b.expected = [c for c in self.b.expected if getattr(c, "id", None) != check_id]
        self.b.expected.append(check)
        self.b.failed_ids.append(check_id)
        self.b.categories.append("http_error")
        if observed_status is not None and observed_status != code:
            self.b.predicates.append(f"status == {observed_status}")
            self.b.http_status = self.b.http_status or observed_status
        else:
            self.b.predicates.append(cmp.negated().render())
        self.b.operation_id = self.b.operation_id or target.operation_id
        for code_marker in error_codes[:2]:
            marker_id = _check_id("marker", code_marker)
            if any(getattr(c, "id", None) == marker_id for c in self.b.expected):
                continue
            self.b.expected.append(
                NoMarkerCheck(
                    id=marker_id,
                    marker=code_marker,
                    source="response",
                    request=name,
                    description="error code from report",
                )
            )
            self.b.failed_ids.append(marker_id)
            self.b.markers.append(code_marker)
            self.b.error_code = self.b.error_code or code_marker
        statement = f"{target.label} ({target.operation_id}) responds"
        statement += f" {observed_status}" if observed_status else " with an unexpected status"
        statement += f" {error_codes[0]}" if error_codes else ""
        statement += f" although '{cmp.render()}' is expected."
        likely = observed_status is not None or any(m[2].status for m in self.mentions if m[0] is target)
        self._hypothesis(statement, f"check {check_id} fails on {name}", target, likely=likely)

    def _status_target(self) -> Operation | None:
        assert self.ctx.api is not None
        mentioned = self._mentioned_ops()
        failing = [m[0] for m in self.mentions if m[2].status and m[2].status >= 400]
        for pool in (list(dict.fromkeys(failing)), mentioned):
            if len(pool) == 1:
                return pool[0]
            if len(pool) > 1:
                self.out.ask(
                    "operation",
                    "Several operations are mentioned; which one should return the expected status? "
                    + ", ".join(f"{o.label} ({o.operation_id})" for o in pool[:6]),
                    "ambiguous target operation",
                )
                return None
        # Name similarity between the report wording and operation names (unique best match only).
        report = {stem(w) for w in words(self.text) if w not in GENERIC_WORDS and not w.isdigit()}
        scored = sorted(
            (
                (len({s for s in _op_words(op) if any(stems_related(s, r) for r in report)}), op)
                for op in self.ctx.api.operations
            ),
            key=lambda pair: (-pair[0], pair[1].path),
        )
        if scored and scored[0][0] >= 2 and (len(scored) == 1 or scored[1][0] < scored[0][0]):
            op = scored[0][1]
            self.out.warnings.append(
                f"target operation {op.label} was selected by name similarity to the report; "
                "confirm it in the plan review"
            )
            return op
        self.out.ask(
            "operation",
            "Which API operation shows the wrong status? Name it as 'METHOD /path' (for example "
            + ", ".join(f"{o.label}" for o in self.ctx.api.operations[:4])
            + ").",
            "target operation unknown",
        )
        return None

    def _precondition_for(self, op: Operation) -> None:
        """Resource-existence precondition: the parent ``GET /resource/{id}`` returns 200."""
        api = self.ctx.api
        if api is None or not op.path_params():
            return
        segments = op.path.strip("/").split("/")
        last_param = max(i for i, s in enumerate(segments) if s.startswith("{"))
        parent_path = "/" + "/".join(segments[: last_param + 1])
        parents = [o for o in api.operations if o.method == "GET" and o.path == parent_path and o is not op]
        if not parents:
            return
        name = self._request(parents[0])
        if name is None:
            return
        check_id = _check_id("pre", f"{name}-exists")
        if not any(getattr(c, "id", None) == check_id for c in self.b.preconditions):
            self.b.preconditions.append(
                HttpStatusCheck(id=check_id, request=name, equals=200, description="target resource exists")
            )

    # ------------------------------------------------------------------ field predicates (HTTP)
    def _plan_fields(self, cmp: Comparison) -> None:
        api = self.ctx.api
        refs = cmp.fields()
        if api is not None:
            candidates = [
                op
                for op in api.operations
                if op.method == "GET" and all(_resolve_field(api, op, ref) is not None for ref in refs)
            ]
            if candidates:
                self._plan_fields_http(cmp, candidates)
                return
        if self.ctx.schema is not None:
            self._plan_sql(cmp)
            return
        names = ", ".join(r.render() for r in refs)
        self.out.ask(
            f"predicate.{cmp.slug()}",
            f"No API operation or database table exposes {names}. Which endpoint (METHOD /path) or table shows them?",
            "fields not found in OpenAPI responses or schema",
        )

    def _plan_fields_http(self, cmp: Comparison, candidates: list[Operation]) -> None:
        api = self.ctx.api
        assert api is not None
        observe = self._choose_observe(candidates)
        if observe is None:
            return
        trigger_ops = self._choose_trigger(cmp, observe)
        if trigger_ops is None:
            return
        # Triggers first: their (role-restricted) actor is reused for observation requests.
        trigger_names: list[str] = []
        for op in trigger_ops:
            name = self._request(op)
            if name is None:
                return
            trigger_names.append(name)
        observe_name = self._request(observe)
        if observe_name is None:
            return
        self._precondition_for(observe)
        if not any(getattr(c, "request", None) == observe_name for c in self.b.preconditions):
            self.b.preconditions.append(
                HttpStatusCheck(
                    id=_check_id("pre", f"{observe_name}-ok"),
                    request=observe_name,
                    equals=200,
                    description="observable",
                )
            )
        repeat = 2 if REPEAT_RE.search(self.text) and trigger_names else 1
        for name in trigger_names:
            for _ in range(repeat):
                self.b.actions.append(HttpAction(request=name))

        def ref(term: Any) -> dict[str, Any]:
            if isinstance(term, FieldRef):
                info = _resolve_field(api, observe, term)
                assert info is not None
                return {"source": "response", "ref": observe_name, "path": info.path}
            assert isinstance(term, LiteralValue)
            return {"source": "literal", "value": term.value}

        check_id = _check_id("inv", cmp.slug())
        self.b.expected.append(
            CompareCheck.model_validate(
                {
                    "id": check_id,
                    "kind": "compare",
                    "left": ref(cmp.left),
                    "operator": cmp.op,
                    "right": ref(cmp.right),
                    "description": f"invariant {cmp.render()}",
                }
            )
        )
        self.b.failed_ids.append(check_id)
        self.b.http_invariants.append((check_id, observe, observe_name, cmp))
        for op, name in zip(trigger_ops, trigger_names, strict=True):
            status_id = _check_id("status", name)
            if any(getattr(c, "id", None) == status_id for c in self.b.expected):
                continue
            documented = [
                s for s in op.documented_statuses() if 200 <= s < 300 or s in ALLOWED_REJECTION_STATUSES
            ] or DEFAULT_TRIGGER_STATUSES
            self.b.expected.append(
                HttpStatusCheck(
                    id=status_id, request=name, one_of=documented, description="action succeeds or is rejected cleanly"
                )
            )
        self.b.categories.append("invariant_violation")
        self.b.predicates.append(self._violated(cmp))
        self.b.operation_id = self.b.operation_id or (
            trigger_ops[0].operation_id if trigger_ops else observe.operation_id
        )
        self._table_hints(cmp, observe)
        if trigger_ops:
            statement = (
                f"{' then '.join(o.label for o in trigger_ops)} can leave '{self._violated(cmp)}' although "
                f"'{cmp.render()}' is expected."
            )
            signal = f"check {check_id} fails after {', '.join(trigger_names)}"
        else:
            statement = f"{observe.label} reports data violating '{cmp.render()}'."
            signal = f"check {check_id} fails on {observe_name}"
        self._hypothesis(
            statement, signal, trigger_ops[0] if trigger_ops else observe, likely=self._observed_negation(cmp)
        )

    def _choose_observe(self, candidates: list[Operation]) -> Operation | None:
        if self.overrides.observe_operation:
            chosen = [op for op in candidates if op.operation_id == self.overrides.observe_operation]
            if chosen:
                return chosen[0]
        mentioned = [op for op in self._mentioned_ops(read=True) if op in candidates]
        pool = mentioned or candidates
        if len(pool) > 1:
            single = [op for op in pool if op.path_params()]
            pool = single or pool
        if len(pool) > 1:
            mutating = self._mentioned_ops(read=False)
            if mutating:

                def shared(op: Operation) -> int:
                    a, b = op.path.split("/"), mutating[0].path.split("/")
                    return next((i for i, (x, y) in enumerate(zip(a, b, strict=False)) if x != y), min(len(a), len(b)))

                best = max(shared(op) for op in pool)
                pool = [op for op in pool if shared(op) == best]
        if len(pool) == 1:
            return pool[0]
        self.out.observe_candidates = pool
        self.out.ask(
            "observe_operation",
            "Several operations expose these fields; which one shows the affected record? "
            + ", ".join(f"{o.label} ({o.operation_id})" for o in pool[:6]),
            "ambiguous observation operation",
        )
        return None

    def _choose_trigger(self, cmp: Comparison, observe: Operation) -> list[Operation] | None:
        api = self.ctx.api
        assert api is not None
        explicit = self._mentioned_ops(read=False)
        if explicit:
            return explicit
        family = _resource_stems(observe)
        mutating = [op for op in api.operations if not op.is_read and _resource_stems(op) & family]
        field_stems = {stem(w) for ref in cmp.fields() for w in words(ref.render()) if w not in GENERIC_WORDS} - family
        candidates = [op for op in mutating if field_stems and _related(field_stems, _op_words(op) - family)]
        if self.overrides.trigger_operation:
            chosen = [op for op in candidates or mutating if op.operation_id == self.overrides.trigger_operation]
            if chosen:
                return chosen
        if len(candidates) == 1:
            return candidates
        if not candidates and not mutating:
            self.out.warnings.append(
                f"no mutating operation relates to '{cmp.render()}'; the plan only observes {observe.label}"
            )
            return []
        pool = candidates or mutating
        self.out.trigger_candidates = pool
        self.out.ask(
            "trigger_operation",
            f"Which operation leads to '{self._violated(cmp)}'? Candidates: "
            + ", ".join(f"{o.label} ({o.operation_id})" for o in pool[:6]),
            "trigger operation is ambiguous" if candidates else "no operation name relates to the predicate fields",
        )
        return None

    def _violated(self, cmp: Comparison) -> str:
        observed = self.ctx.case.observed
        if observed and "case-observed" not in self.ctx.evidence.quarantined_ids:
            for parsed in parse_predicates(observed.text).comparisons:
                if parsed == cmp.negated() or (
                    {f.render() for f in parsed.fields()} == {f.render() for f in cmp.fields()}
                    and parsed.op == cmp.negated().op
                ):
                    return parsed.render()
        return cmp.negated().render()

    def _observed_negation(self, cmp: Comparison) -> bool:
        return self._violated(cmp) != cmp.negated().render() or bool(
            self.ctx.case.observed
            and any(p == cmp.negated() for p in parse_predicates(self.ctx.case.observed.text).comparisons)
        )

    def _table_hints(self, cmp: Comparison, observe: Operation) -> None:
        schema = self.ctx.schema
        if schema is None:
            return
        segments = observe.resource_segments()
        table = find_table(schema, segments[0]) if segments else None
        if table is None:
            return
        if table.name not in self.b.root_tables:
            self.b.root_tables.append(table.name)
        refs = cmp.fields()
        if len(refs) == 2 and all(r.name.lower() in table.columns for r in refs):
            binding = bind_sql(
                Comparison(
                    FieldRef((table.short_name, refs[0].name)), cmp.op, FieldRef((table.short_name, refs[1].name))
                ),
                schema,
                name=cmp.slug(),
            )
            if not isinstance(binding, BindingProblem) and binding.scoped_predicate:
                self.b.scoped_predicates.append(binding.scoped_predicate)

    # ------------------------------------------------------------------ screenshot grounding (UI + DB)
    def _plan_screenshot(self) -> None:
        """Extend an API invariant to the page an intake screenshot shows (module :mod:`screenshot`)."""
        ctx, api = self.ctx, self.ctx.api
        ui_service = ctx.app_spec.ui_service if ctx.app_spec is not None else None
        if api is None or not ui_service or self.out.blocking:
            return
        for _, observe, observe_name, cmp in self.b.http_invariants:
            if not (isinstance(cmp.left, FieldRef) and isinstance(cmp.right, FieldRef)):
                continue
            right = _resolve_field(api, observe, cmp.right)
            if right is None:
                continue
            values = [self.b.variables.get(p) for p in observe.path_params()]
            grounding = ground_screenshot(
                evidence=ctx.evidence,
                index=ctx.code_index,
                api_path=observe.path,
                path_values=values,
                fields=(cmp.left.name, cmp.right.name),
                operator=cmp.op,
                warnings=self.out.warnings,
            )
            if grounding is None:
                return
            left_id = grounding.hooks[cmp.left.name].testid
            right_id = grounding.hooks[cmp.right.name].testid
            self.b.observe.append(
                UiAction(
                    service=ui_service,
                    steps=[
                        UiStep(action="goto", url=grounding.url),
                        UiStep(action="expect_visible", target=Selector(testid=left_id)),
                        UiStep(action="expect_visible", target=Selector(testid=right_id)),
                        UiStep(action="screenshot"),
                    ],
                )
            )
            check_id = _check_id("ui", cmp.slug())
            self.b.expected.append(
                CompareCheck.model_validate(
                    {
                        "id": check_id,
                        "kind": "compare",
                        "left": {"source": "ui", "ref": left_id},
                        "operator": cmp.op,
                        "right": {"source": "response", "ref": observe_name, "path": right.path},
                        "description": f"the page {grounding.url} shows {cmp.left.name} "
                        f"{_OP_SYMBOLS.get(cmp.op, cmp.op)} the {cmp.right.name} that {observe.label} reports",
                    }
                )
            )
            self.b.failed_ids.append(check_id)
            self._db_record_precondition(observe, values)
            for ref in grounding.code_refs:
                if ref not in self.out.code_refs:
                    self.out.code_refs.append(ref)
            shown = ", ".join(f"{name} {value:g}" for name, value in grounding.ocr_values.items())
            self._hypothesis(
                f"The page {grounding.url} shows {shown} on the attached screenshot, violating '{cmp.render()}'; "
                f"it renders the record that {observe.label} returns.",
                f"check {check_id} fails on the page after the trigger",
                None,
                likely=True,
                extra_refs=[*grounding.evidence_ids, *(f"code:{r.path}:{r.line}" for r in grounding.code_refs)],
            )
            return

    def _db_record_precondition(self, observe: Operation, values: list[Any]) -> None:
        """The record the page shows exists in the seeded database (one primary key column, one path value)."""
        schema = self.ctx.schema
        segments = observe.resource_segments()
        if schema is None or not segments or len(values) != 1:
            return
        value = values[0]
        if isinstance(value, bool) or not isinstance(value, int | str):
            return
        table = find_table(schema, segments[0])
        if table is None or len(table.primary_key) != 1:
            return
        try:
            # identifiers come from the parsed schema and are validated and quoted; the value is a parameter
            sql = (
                f"SELECT COUNT(*) AS rows FROM {quote_ident(table.name)} "  # noqa: S608
                f"WHERE {quote_ident(table.primary_key[0])} = %(record_id)s"
            )
        except UnsafeIdentifierError:
            return
        name = safe_name(f"db_{table.short_name}_record")[:60]
        self.b.sql[name] = SqlObservation(
            service=self.ctx.conventions.db_service, sql=sql, params={"record_id": value}, max_rows=1
        )
        self.b.preconditions.append(
            SqlValueCheck(
                id=_check_id("pre-db", f"{table.short_name}-record"),
                observation=name,
                path="$[0].rows",
                operator="eq",
                value=1,
                description=f"the record shown on the page exists in {table.name}",
            )
        )
        if table.name not in self.b.root_tables:
            self.b.root_tables.append(table.name)

    # ------------------------------------------------------------------ data predicates (SQL)
    def _plan_sql(self, cmp: Comparison) -> None:
        schema = self.ctx.schema
        if schema is None:
            self.out.ask(
                f"predicate.{cmp.slug()}",
                f"'{cmp.render()}' aggregates data; provide the database schema (schema.sql in the source) or "
                "restate it over API response fields.",
                "aggregate predicates need the database schema",
            )
            return
        name = safe_name(f"sql_{cmp.slug()}")[:60]
        binding = bind_sql(cmp, schema, name=name)
        if isinstance(binding, BindingProblem):
            question = binding.question
            if binding.candidates:
                question += f" Candidates: {', '.join(binding.candidates[:8])}."
            self.out.ask(binding.field, question, binding.reason)
            return
        self.b.sql[name] = SqlObservation(service=self.ctx.conventions.db_service, sql=binding.sql, max_rows=1)
        check_id = _check_id("sql", cmp.slug())
        self.b.expected.append(
            SqlValueCheck(
                id=check_id,
                observation=name,
                path="$[0].violations",
                operator="eq",
                value=0,
                description=binding.description,
            )
        )
        self.b.failed_ids.append(check_id)
        self.b.categories.append("invariant_violation")
        self.b.predicates.append(self._violated(cmp))
        for table in binding.tables:
            if table not in self.b.root_tables:
                self.b.root_tables.append(table)
        if binding.scoped_predicate:
            self.b.scoped_predicates.append(binding.scoped_predicate)
        if self.ctx.api is not None and not self.b.actions:
            # A data predicate with an API: the operation the report names (if any) is the trigger.
            for op in self._mentioned_ops(read=False):
                req = self._request(op)
                if req:
                    self.b.actions.append(HttpAction(request=req))
                    self.b.operation_id = self.b.operation_id or op.operation_id
        self._hypothesis(
            f"Stored data in {', '.join(binding.tables)} can violate '{cmp.render()}'.",
            f"check {check_id} reports violations > 0",
            None,
            likely=self._observed_negation(cmp),
        )

    # ------------------------------------------------------------------ approved command oracle
    def _select_command(self, comparisons: list[Comparison] | None) -> Any:
        commands = self.ctx.conventions.commands
        if not commands:
            return None
        lowered = self.text.lower()
        referenced = [
            c
            for c in commands
            if c.command_id.lower() in lowered
            or any(len(a) > 3 and ("/" in a or a.endswith(".py")) and a.lower() in lowered for a in c.argv)
        ]
        if len(referenced) == 1:
            return referenced[0]
        if len(referenced) > 1:
            self.out.ask(
                "oracle_command",
                "Several approved oracle commands are referenced; which one checks this case? "
                + ", ".join(c.command_id for c in referenced),
                "ambiguous command",
            )
            return None
        if (
            not comparisons
            and len(commands) == 1
            and re.search(r"\b(tests?|pytest|exit code|green|pass(es)?)\b", lowered)
        ):
            return commands[0]
        return None

    def _plan_command(self, command: Any, observed_text: str) -> None:
        self.b.commands[command.command_id] = command
        self.b.actions.append(CommandAction(command=command.command_id))
        check_id = _check_id("cmd", command.command_id)
        self.b.expected.append(
            CommandExitCheck(id=check_id, command=command.command_id, equals=0, description="approved command passes")
        )
        self.b.failed_ids.append(check_id)
        self.b.categories.append("command_failure")
        self.b.predicates.append(f"command {command.command_id} exit code != 0")
        tests = list(dict.fromkeys(re.findall(r"\btest_[A-Za-z0-9_]+\b", observed_text)))[:3]
        self.b.markers.extend(tests)
        self._hypothesis(
            f"Approved command {command.command_id} fails on the bugged revision"
            + (f" ({', '.join(tests)})" if tests else "")
            + ".",
            f"check {check_id} fails",
            None,
            likely=bool(tests),
        )

    # ------------------------------------------------------------------ hypotheses / code refs
    def _hypothesis(
        self, statement: str, signal: str, op: Operation | None, *, likely: bool, extra_refs: Sequence[str] = ()
    ) -> None:
        self.hyp_counter += 1
        hyp_id = f"hyp-{self.hyp_counter}"
        evidence_ids = [o.id for o in self.ctx.evidence.usable() if o.id in ("case-expected", "case-observed")]
        evidence_ids.extend(extra_refs)
        if op is not None:
            evidence_ids.extend(m[2].observation_id for m in self.mentions if m[0] is op and m[2].observation_id)
            if self.ctx.code_index is not None:
                for route in self.ctx.code_index.find_routes(op.method, op.path)[:3]:
                    ref = self.ctx.code_index.route_reference(route)
                    if ref is not None:
                        evidence_ids.append(f"code:{ref.path}:{ref.line}")
                        if ref not in self.out.code_refs:
                            self.out.code_refs.append(ref)
        self.out.hypotheses.append(
            Hypothesis(
                id=hyp_id,
                case_id=self.ctx.case.case_id,
                statement=statement[:2000],
                evidence_refs=list(dict.fromkeys(evidence_ids)),
                predicted_signal=signal[:500],
                state=HypothesisState.HYPOTHESIS,
            )
        )
        self.out.confidence[hyp_id] = ConfidenceClass.LIKELY if likely else ConfidenceClass.UNCERTAIN

    def _marker_code_refs(self) -> None:
        index = self.ctx.code_index
        if index is None:
            return
        for marker in self.b.markers[:3]:
            for ref in index.search(marker, limit=3):
                if ref not in self.out.code_refs:
                    self.out.code_refs.append(ref)

    # ------------------------------------------------------------------ assembly
    def _assemble(self) -> TestPlan | None:
        b, out = self.b, self.out
        if out.blocking or not b.expected:
            return None
        self._marker_code_refs()
        category = b.categories[0] if b.categories else "invariant_violation"
        if "http_error" in b.categories and len(set(b.categories)) > 1:
            category = "invariant_violation" if "invariant_violation" in b.categories else category
        reference = ReferenceFailure(
            category=category,  # type: ignore[arg-type]
            predicate=" and ".join(dict.fromkeys(b.predicates))[:500] or "expected checks fail",
            stable_markers=list(dict.fromkeys(b.markers))[:10],
            operation_id=b.operation_id,
            http_status=b.http_status,
            error_code=b.error_code,
            failed_check_ids=list(dict.fromkeys(b.failed_ids)),
        )
        slug_source = self.ctx.case.expected.text if self.ctx.case.expected else self.ctx.case.title
        oracle_id = (re.sub(r"[^a-z0-9_-]+", "-", slug_source.lower()).strip("-") or "case")[:48]
        if not re.match(r"^[a-z0-9]", oracle_id):
            oracle_id = f"case-{oracle_id}"[:48]
        patterns: list[str] = []
        if b.dynamic_fields:
            patterns = ["timestamp", "uuid"]
        try:
            oracle = OracleSpec(
                oracle_id=oracle_id,
                description=f"Deterministic plan for: {self.ctx.case.title}"[:500],
                requests=b.requests,
                sql_observations=b.sql,
                commands=b.commands,
                variables=b.variables,
                preconditions=b.preconditions,
                actions=b.actions,
                observe=b.observe,
                expected=b.expected,
                reference_failure=reference,
                negative_control=NegativeControl(
                    fixture_ref="generated:negative", description="non-triggering synthetic fixture must PASS"
                ),
                normalization=Normalization(dynamic_fields=sorted(b.dynamic_fields), patterns=patterns),  # type: ignore[arg-type]
            )
            compiled, _ = compile_executable_plan(oracle)
        except (ValidationError, ValidationFailedError) as exc:
            out.warnings.append(f"generated oracle failed validation and was discarded: {type(exc).__name__}")
            out.ask(
                "plan", "The generated plan did not validate; please review the case inputs.", "internal validation"
            )
            return None
        predicates: list[dict[str, Any]] = []
        for raw in b.scoped_predicates:
            try:
                predicates.append(ScopedPredicate.model_validate(raw).model_dump(mode="json"))
            except ValidationError:
                out.warnings.append("a fixture predicate could not be expressed in the dataset DSL and was skipped")
        provenance = self.overrides.provenance or PlanProvenance(
            planner="deterministic", prompt_version=PROMPT_VERSION_DETERMINISTIC
        )
        plan_hash = hashlib.sha256(f"{self.ctx.case.case_id}|{compiled.spec_hash()}".encode()).hexdigest()[:20]
        return TestPlan(
            plan_id=f"plan-{plan_hash}",
            case_id=self.ctx.case.case_id,
            oracle=compiled,
            app_spec_hash=content_hash(self.ctx.app_spec) if self.ctx.app_spec is not None else None,
            fixture_strategy=FixtureStrategy(
                data_mode=self.ctx.case.data_mode.value,
                root_tables=b.root_tables,
                predicates=predicates,
            ),
            missing_inputs=[m.field for m in out.missing if not m.blocking],
            hypothesis_ids=[h.id for h in out.hypotheses],
            provenance=provenance,
        )

    def _finish(self, plan: TestPlan | None) -> PlannerOutcome:
        self.out.plan = plan
        return self.out


def plan_case(ctx: PlanContext, overrides: Overrides | None = None) -> PlannerOutcome:
    return DeterministicPlanner(ctx, overrides).run()


__all__ = [
    "Overrides",
    "PlanContext",
    "PlannerOutcome",
    "plan_case",
    "planning_text",
]
