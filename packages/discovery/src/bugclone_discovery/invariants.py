# SPDX-License-Identifier: Apache-2.0
"""Invariant registry and evaluators (BD-10, §21.5 Invariant Evaluator).

Sources of rules:

* user/contract invariants (``InvariantSpec``) registered and reviewed in the project, or declared in
  the app manifest (their review status is never taken from the source; see ``trust_declared``);
* built-in contract rules derived from the approved OpenAPI document (no 5xx, response schema
  conformance, undeclared status, authz non-disclosure, list totals, replay idempotency);
* numeric relations mined from the reference fixture (``AI_PROPOSED`` + ``PROPOSED``: they can only
  yield NEEDS_ORACLE_REVIEW findings, never a strict defect).

All evaluators are pure functions over typed observations. SQL comes only from the typed predicate
compiler and is guarded as a read-only SELECT.
"""

from __future__ import annotations

import re
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass, field
from typing import Any, Literal

from bugclone_discovery.appmodel import AppModel, Operation, TableInfo
from bugclone_discovery.sqlcompile import violation_query
from bugclone_domain.enums import InvariantProvenance, InvariantReviewStatus
from bugclone_domain.errors import BugCloneError, UnsupportedError
from bugclone_domain.models.dataset import CmpPred, ColExpr, DatasetSchema, LitExpr, ScopedPredicate
from bugclone_domain.models.discovery import InvariantSpec
from bugclone_domain.models.oracle import (
    HttpAction,
    HttpObservation,
    OracleSpec,
    ReferenceFailure,
)
from bugclone_oracle.signature import CATEGORY_COMPATIBLE, signature_kind

RuleKind = Literal[
    "store",
    "api",
    "no_server_error",
    "response_schema",
    "undeclared_status",
    "authz_disclosure",
    "list_totals",
    "idempotency",
    "input_validation",
    "expected_rejection",
    "infra",
]
BUILTIN_RULES: frozenset[str] = frozenset(
    {
        "no_server_error",
        "response_schema",
        "undeclared_status",
        "authz_disclosure",
        "list_totals",
        "idempotency",
        "input_validation",
        "numeric_relations",
    }
)
_ERROR_KEYS = frozenset(
    {"error", "errors", "code", "message", "detail", "details", "status", "request_id", "title", "type", "trace_id"}
)
_QUANTITY_WORDS = ("quantity", "qty", "count", "amount", "total", "stock", "hand", "reserved", "balance", "price")
MIN_MINING_ROWS = 5
MAX_MINED = 40


@dataclass(frozen=True)
class StoreProbe:
    """A compiled store predicate observed as a named SQL observation (``probe_id``)."""

    probe_id: str
    invariant: InvariantSpec
    predicate_id: str
    sql: str
    description: str


@dataclass
class Violation:
    """One observed rule violation (or classified non-violation such as an expected rejection)."""

    rule_kind: RuleKind
    invariant_id: str
    invariant_version: int | None
    strict_capable: bool
    severity: str
    predicate: str
    expected: str
    actual: str
    operation_id: str | None = None
    http_status: int | None = None
    error_code: str | None = None
    request_name: str | None = None
    probe: StoreProbe | None = None
    api_invariant: InvariantSpec | None = None
    details: dict[str, Any] = field(default_factory=dict)


def invariant_key(spec: InvariantSpec) -> str:
    return f"{spec.invariant_id}@v{spec.version}"


def builtin_id(rule: str) -> str:
    return f"builtin-{rule.replace('_', '-')}"


def _safe_id(text: str) -> str:
    slug = re.sub(r"[^a-z0-9_\-]+", "-", text.lower()).strip("-")
    return (slug or "rule")[:64].rstrip("-") or "rule"


def error_code_of(body: Any) -> str | None:
    if isinstance(body, Mapping):
        for key in ("code", "error_code"):
            if isinstance(body.get(key), str):
                return str(body[key])[:64]
        inner = body.get("error")
        if isinstance(inner, Mapping) and isinstance(inner.get("code"), str):
            return str(inner["code"])[:64]
        if isinstance(inner, str):
            return inner[:64]
    return None


# ------------------------------------------------------------------------------------- mining
def mine_numeric_relations(
    tables: Mapping[str, TableInfo], rows: Mapping[str, Sequence[Mapping[str, Any]]]
) -> list[InvariantSpec]:
    """Daikon-style candidate rules over the reference fixture: ``a <= b`` for same-unit columns that
    always hold (and are not always equal), and ``x >= 0`` for quantity-like columns."""
    mined: list[InvariantSpec] = []
    for name in sorted(tables):
        info = tables[name]
        data = [r for r in rows.get(name, []) if isinstance(r, Mapping)]
        if len(data) < MIN_MINING_ROWS:
            continue
        numeric = [c for c in info.numeric_columns if all(isinstance(r.get(c), int | float) for r in data)]
        short = name.rsplit(".", 1)[-1]
        for i, a in enumerate(numeric):
            for b in numeric[i + 1 :]:
                if "_" not in a or "_" not in b or a.rsplit("_", 1)[-1] != b.rsplit("_", 1)[-1]:
                    continue
                for left, right in ((a, b), (b, a)):
                    if all(r[left] <= r[right] for r in data) and any(r[left] < r[right] for r in data):
                        mined.append(_relation_spec(name, short, left, "le", ColExpr(table=name, column=right)))
        for col in numeric:
            if any(word in col.lower() for word in _QUANTITY_WORDS) and all(r[col] >= 0 for r in data):
                mined.append(_relation_spec(name, short, col, "ge", LitExpr(value=0)))
    return mined[:MAX_MINED]


def _relation_spec(
    table: str, short: str, column: str, op: Literal["le", "ge"], right: ColExpr | LitExpr
) -> InvariantSpec:
    rhs = right.column if isinstance(right, ColExpr) else str(right.value)
    words = {"le": "le", "ge": "ge"}[op]
    pred_id = _safe_id(f"{short}-{column}-{words}-{rhs}")
    return InvariantSpec(
        invariant_id=_safe_id(f"inferred-{pred_id}"),
        version=1,
        provenance=InvariantProvenance.AI_PROPOSED,
        review_status=InvariantReviewStatus.PROPOSED,
        scope="store",
        description=f"Inferred from the reference fixture: {short}.{column} {'<=' if op == 'le' else '>='} {rhs}",
        store_predicates=[
            ScopedPredicate(
                id=pred_id,
                scope_table=table,
                quantifier="forall",
                predicate=CmpPred(left=ColExpr(table=table, column=column), op=op, right=right),
                description=f"{column} {'<=' if op == 'le' else '>='} {rhs}",
            )
        ],
        severity="medium",
    )


# ------------------------------------------------------------------------------------- registry
@dataclass
class InvariantSet:
    """Invariants active in one campaign (frozen at campaign start)."""

    user: list[InvariantSpec]
    mined: list[InvariantSpec]
    builtins: frozenset[str]
    store_probes: list[StoreProbe]
    api_invariants: list[InvariantSpec]
    unsupported: list[str]

    @classmethod
    def build(
        cls,
        user: Iterable[InvariantSpec],
        model: AppModel,
        dataset_schema: DatasetSchema | None,
        *,
        builtins: Iterable[str] = BUILTIN_RULES,
        store_enabled: bool = True,
    ) -> InvariantSet:
        enabled = frozenset(b for b in builtins if b in BUILTIN_RULES)
        users = list(user)
        mined = (
            mine_numeric_relations(model.tables, model.fixture_rows)
            if "numeric_relations" in enabled and store_enabled
            else []
        )
        known = {_predicate_fingerprint(p) for spec in users for p in spec.store_predicates}
        mined = [m for m in mined if _predicate_fingerprint(m.store_predicates[0]) not in known]
        probes: list[StoreProbe] = []
        api: list[InvariantSpec] = []
        unsupported: list[str] = []
        for spec in [*users, *mined]:
            if spec.store_predicates and not store_enabled:
                unsupported.append(f"{invariant_key(spec)}: store observation is not enabled for this campaign")
            elif spec.store_predicates:
                for pred in spec.store_predicates:
                    try:
                        sql = violation_query(pred, dataset_schema)
                    except (UnsupportedError, BugCloneError) as exc:
                        unsupported.append(f"{invariant_key(spec)}/{pred.id}: {exc.message}")
                        continue
                    probes.append(
                        StoreProbe(
                            probe_id=f"inv{len(probes)}",
                            invariant=spec,
                            predicate_id=pred.id,
                            sql=sql,
                            description=pred.description or spec.description or pred.id,
                        )
                    )
            if spec.checks:
                if spec.scope == "ui" or any(c.kind.startswith("ui_") for c in spec.checks):
                    unsupported.append(f"{invariant_key(spec)}: UI checks need a browser-capable runner profile")
                elif spec.observation_requests:
                    api.append(spec)
                else:
                    unsupported.append(f"{invariant_key(spec)}: checks without observation requests")
        return cls(users, mined, enabled, probes, api, unsupported)

    def all_specs(self) -> list[InvariantSpec]:
        return [*self.user, *self.mined]


def _predicate_fingerprint(pred: ScopedPredicate) -> str:
    return pred.predicate.model_dump_json() + f"|{pred.quantifier}|{pred.negate}"


def probe_violations(rows: Sequence[Mapping[str, Any]] | None) -> int | None:
    if not rows:
        return None
    value = rows[0].get("violations")
    try:
        return int(value) if value is not None else None
    except (TypeError, ValueError):
        return None


def store_violation(probe: StoreProbe, *, baseline: int, count: int, trigger: str | None) -> Violation:
    spec = probe.invariant
    return Violation(
        rule_kind="store",
        invariant_id=spec.invariant_id,
        invariant_version=spec.version,
        strict_capable=spec.supports_strict_verification(),
        severity=spec.severity,
        predicate=f"store:{probe.predicate_id}: {probe.description}"[:500],
        expected=f"no rows violate '{probe.description}' beyond the {baseline} present in the fresh fixture",
        actual=f"{count} row(s) violate '{probe.description}' after the action sequence",
        operation_id=trigger,
        probe=probe,
        details={"baseline": baseline, "count": count},
    )


# ------------------------------------------------------------------------------------- response rules
def check_response(
    op: Operation,
    obs: HttpObservation,
    model: AppModel,
    *,
    builtins: frozenset[str],
    request_valid: bool,
) -> list[Violation]:
    """Built-in contract rules for one HTTP observation."""
    out: list[Violation] = []
    status = obs.status
    if status is None:
        return out
    code = error_code_of(obs.json_body)
    base = {"operation_id": op.operation_id, "http_status": status, "error_code": code, "request_name": obs.request}
    if status >= 500:
        if "no_server_error" in builtins:
            out.append(
                Violation(
                    rule_kind="no_server_error",
                    invariant_id=builtin_id("no_server_error"),
                    invariant_version=1,
                    strict_capable=True,
                    severity="high",
                    predicate=f"{op.operation_id}: status < 500",
                    expected=f"{op.method} {op.path} answers without a server error (status < 500)",
                    actual=f"server error {status}" + (f" ({code})" if code else ""),
                    **base,
                )
            )
        return out
    if "undeclared_status" in builtins and not op.declared(status):
        out.append(
            Violation(
                rule_kind="undeclared_status",
                invariant_id=builtin_id("undeclared_status"),
                invariant_version=1,
                strict_capable=False,
                severity="low",
                predicate=f"{op.operation_id}: status in declared responses",
                expected=f"one of the declared statuses {sorted(op.responses)}",
                actual=f"undeclared status {status}",
                **base,
            )
        )
    if 200 <= status < 300:
        if not request_valid and "input_validation" in builtins:
            out.append(
                Violation(
                    rule_kind="input_validation",
                    invariant_id=builtin_id("input_validation"),
                    invariant_version=1,
                    strict_capable=True,
                    severity="medium",
                    predicate=f"{op.operation_id}: schema-invalid input is rejected",
                    expected="a 4xx rejection for input outside the declared request schema",
                    actual=f"accepted with {status}",
                    **base,
                )
            )
        schema = op.response_schema(status)
        if schema is not None and "response_schema" in builtins and obs.json_body is not None:
            errors = model.resolver.validate(obs.json_body, schema)
            if errors:
                out.append(
                    Violation(
                        rule_kind="response_schema",
                        invariant_id=builtin_id("response_schema"),
                        invariant_version=1,
                        strict_capable=True,
                        severity="medium",
                        predicate=f"{op.operation_id}: {status} body conforms to the declared schema",
                        expected="response body valid against the OpenAPI schema",
                        actual="schema errors: " + "; ".join(errors[:5]),
                        details={"schema_errors": errors},
                        **base,
                    )
                )
        if "list_totals" in builtins and isinstance(obs.json_body, Mapping):
            out.extend(_list_totals(op, obs.json_body, base))
    elif status in (401, 403, 404) and "authz_disclosure" in builtins and isinstance(obs.json_body, Mapping):
        success = op.success_codes()
        props = set(model.resolver.properties(op.response_schema(success[0]))) if success else set()
        leaked = sorted((set(obs.json_body) & props) - _ERROR_KEYS - {"id"})
        if leaked:
            out.append(
                Violation(
                    rule_kind="authz_disclosure",
                    invariant_id=builtin_id("authz_disclosure"),
                    invariant_version=1,
                    strict_capable=False,
                    severity="critical",
                    predicate=f"{op.operation_id}: denied responses disclose no resource fields",
                    expected=f"a {status} error body without resource data",
                    actual="resource fields present in the denial: " + ", ".join(leaked[:10]),
                    details={"fields": leaked[:10]},
                    **base,
                )
            )
    elif 400 <= status < 500 and request_valid and op.declared(status) and status not in (401,):
        out.append(
            Violation(
                rule_kind="expected_rejection",
                invariant_id=builtin_id("expected_rejection"),
                invariant_version=1,
                strict_capable=False,
                severity="low",
                predicate=f"{op.operation_id}: documented rejection {status}" + (f" {code}" if code else ""),
                expected="documented client error for the current state or role",
                actual=f"rejected with {status}" + (f" ({code})" if code else ""),
                **base,
            )
        )
    return out


def _list_totals(op: Operation, body: Mapping[str, Any], base: dict[str, Any]) -> list[Violation]:
    total, items = body.get("total"), body.get("items")
    if not isinstance(total, int) or isinstance(total, bool) or not isinstance(items, list):
        return []
    limit, offset = body.get("limit"), body.get("offset")
    broken = len(items) > total
    if isinstance(limit, int) and isinstance(offset, int):
        expected_len = max(0, min(limit, total - offset))
        broken = broken or len(items) != expected_len
    if not broken:
        return []
    return [
        Violation(
            rule_kind="list_totals",
            invariant_id=builtin_id("list_totals"),
            invariant_version=1,
            strict_capable=False,
            severity="low",
            predicate=f"{op.operation_id}: page size consistent with total/limit/offset",
            expected="len(items) == min(limit, total - offset)",
            actual=f"len(items)={len(items)} with total={total}",
            **base,
        )
    ]


def idempotency_violation(
    op: Operation, *, before: Mapping[str, Any], after: Mapping[str, Any], labels: Mapping[str, str], replay_status: int
) -> Violation | None:
    changed = sorted(labels.get(k, k) for k in set(before) | set(after) if before.get(k) != after.get(k))
    if not changed:
        return None
    return Violation(
        rule_kind="idempotency",
        invariant_id=builtin_id("idempotency"),
        invariant_version=1,
        strict_capable=False,
        severity="high",
        predicate=f"{op.operation_id}: replaying an identical keyed request leaves the store unchanged",
        expected="the replay is rejected or has no further effect on the store",
        actual=f"replay answered {replay_status} and changed: " + ", ".join(changed[:8]),
        operation_id=op.operation_id,
        http_status=replay_status,
        details={"changed": changed[:20]},
    )


# ------------------------------------------------------------------------------------- API invariants
#: Oracle-defined reference categories an API invariant may declare, in order of preference.
_API_CATEGORIES = ("invariant_violation", "contract_violation")


def _api_category(checks: Sequence[Any]) -> str:
    """The reference category of an API invariant: the first oracle-defined category that every one of its
    check kinds can produce. A rule of status checks (documented 200, denied 403) is a contract violation;
    declaring invariant_violation there made the triage replay of the same failure DIFFERENT_FAILURE."""
    kinds = {str(c.kind) for c in checks}
    for category in _API_CATEGORIES:
        if kinds and kinds <= CATEGORY_COMPATIBLE[category]:
            return category
    return signature_kind("invariant_violation", kinds)


def api_invariant_oracle(spec: InvariantSpec) -> OracleSpec:
    """OracleSpec that executes an API invariant's observation requests and asserts its checks."""
    checks = [c if c.id else c.model_copy(update={"id": f"{spec.invariant_id}-{i}"}) for i, c in enumerate(spec.checks)]
    return OracleSpec(
        oracle_id=_safe_id(f"inv-{spec.invariant_id}"),
        description=spec.description or None,
        requests=dict(spec.observation_requests),
        actions=[HttpAction(request=name) for name in spec.observation_requests],
        expected=checks,
        reference_failure=ReferenceFailure(
            category=_api_category(checks),
            predicate=f"invariant {spec.invariant_id} v{spec.version}"[:500],
            failed_check_ids=[c.id for c in checks if c.id],
        ),
    )
