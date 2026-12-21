# SPDX-License-Identifier: Apache-2.0
"""Finding -> reproduction handoff (BD-17, §21.7 step 7).

The violated rule and the first failing episode become an ``OracleSpec``: the episode prefix replays as
``setup`` (each request's originally observed status is a precondition, so a diverging replay is
INCONCLUSIVE instead of a false match), the triggering step is the ``actions`` phase, and the
violated invariant is the expected check. The reference failure names the rule, the trigger operation
and the failing check ids; the negative control is the invariant's approved recipe. No model is
needed to replay it.
"""

from __future__ import annotations

import re
from collections.abc import Mapping
from typing import Any

from bugclone_domain.errors import UnsupportedError
from bugclone_domain.models.dataset import ScopedPredicate
from bugclone_domain.models.discovery import InvariantSpec
from bugclone_domain.models.oracle import (
    Action,
    Check,
    CompareCheck,
    FixtureStrategy,
    HttpAction,
    HttpRequestSpec,
    HttpStatusCheck,
    JsonFieldCheck,
    NegativeControl,
    Normalization,
    OracleSpec,
    PlanProvenance,
    ReferenceFailure,
    SqlObservation,
    SqlObserveAction,
    SqlValueCheck,
    TestPlan,
    ValueRef,
)

HANDOFF_RULES = frozenset(
    {
        "store",
        "api",
        "no_server_error",
        "response_schema",
        "authz_disclosure",
        "idempotency",
        "input_validation",
        "undeclared_status",
    }
)
_SCHEMA_REQUIRED = re.compile(r"^(\$[A-Za-z0-9_.\[\]]*)\.([A-Za-z_][A-Za-z0-9_]*): required$")


def _oracle_id(text: str) -> str:
    slug = re.sub(r"[^a-z0-9_\-]+", "-", text.lower()).strip("-")
    return (slug or "discovery")[:64].rstrip("-") or "discovery"


def handoff_supported(payload: Mapping[str, Any]) -> bool:
    try:
        derive_oracle(payload)
    except UnsupportedError:
        return False
    return True


def _request(action: Mapping[str, Any]) -> HttpRequestSpec:
    return HttpRequestSpec(
        method=str(action["method"]),  # type: ignore[arg-type]
        path=str(action["path"]),
        operation_id=action.get("operation_id"),
        query={str(k): str(v) for k, v in (action.get("query") or {}).items()},
        body=action.get("body"),
        actor=action.get("actor"),
    )


def derive_oracle(payload: Mapping[str, Any]) -> OracleSpec:
    """Build the reproduction oracle from a finding's stored spec payload (``EngineFinding.spec_payload``)."""
    rule = str(payload.get("rule_kind") or "")
    if rule not in HANDOFF_RULES:
        raise UnsupportedError(
            f"findings of rule '{rule}' are classifications, not reproducible failures",
            details={"rule_kind": rule},
        )
    invariant_id = str(payload.get("invariant_id") or "discovery")
    version = payload.get("invariant_version")
    if rule == "api":
        raw = payload.get("api_invariant")
        if not isinstance(raw, Mapping):
            raise UnsupportedError("API invariant finding lacks its invariant spec")
        return _api_oracle(InvariantSpec.model_validate(raw), payload)
    occurrence = payload.get("first_occurrence")
    if not isinstance(occurrence, Mapping) or not occurrence.get("actions"):
        raise UnsupportedError("finding has no recorded action sequence to replay")
    trigger_step = int(occurrence.get("trigger_step") or 0)
    actions_data = [a for a in occurrence["actions"] if isinstance(a, Mapping)]
    requests: dict[str, HttpRequestSpec] = {}
    sql_observations: dict[str, SqlObservation] = {}
    setup: list[Action] = []
    preconditions: list[Check] = []
    actions: list[Action] = []
    trigger_ops: list[str] = []
    for item in actions_data:
        name = str(item["name"])
        step = int(item.get("step") or 0)
        if item.get("kind") == "sql":
            if step == trigger_step and item.get("sql"):
                sql_observations[name] = SqlObservation(sql=str(item["sql"]))
                actions.append(SqlObserveAction(observation=name))
            continue
        requests[name] = _request(item)
        if step < trigger_step:
            setup.append(HttpAction(request=name))
            if isinstance(item.get("status"), int):
                preconditions.append(HttpStatusCheck(id=f"pre-{name}", request=name, equals=int(item["status"])))
        elif step == trigger_step:
            actions.append(HttpAction(request=name))
            trigger_ops.append(str(item.get("operation_id") or ""))
    if not any(isinstance(a, HttpAction) for a in actions):
        raise UnsupportedError("the triggering step has no request to replay")
    request_name = payload.get("request_name")
    trigger_op = payload.get("operation_id") or (trigger_ops[-1] if trigger_ops else None)
    last_op = next((op for op in reversed(trigger_ops) if op), None)
    details = payload.get("details") if isinstance(payload.get("details"), Mapping) else {}
    observe: list[Action] = []
    expected: list[Check]
    category: str
    status: int | None = None
    operation: str | None = trigger_op
    if rule == "store":
        sql = payload.get("probe_sql")
        if not isinstance(sql, str):
            raise UnsupportedError("store finding lacks its compiled probe")
        baseline = int(details.get("baseline") or 0)
        sql_observations["violation"] = SqlObservation(sql=sql)
        observe.append(SqlObserveAction(observation="violation"))
        check_id = _oracle_id(f"inv-{payload.get('probe_predicate_id') or invariant_id}")
        expected = [
            SqlValueCheck(id=check_id, observation="violation", path="$[0].violations", operator="le", value=baseline)
        ]
        category, operation = "invariant_violation", last_op
    elif rule == "idempotency":
        snaps = [n for n in sql_observations if n.endswith("snap_a") or n.endswith("snap_b")]
        if len(snaps) != 2:
            raise UnsupportedError("idempotency finding lacks its before/after replay snapshots")
        before, after = sorted(snaps)
        expected = [
            CompareCheck(
                id="replay-has-no-effect",
                left=ValueRef(source="sql", ref=before, path="$[0]"),
                operator="eq",
                right=ValueRef(source="sql", ref=after, path="$[0]"),
            )
        ]
        category, operation = "invariant_violation", last_op
    else:
        if not isinstance(request_name, str) or request_name not in requests:
            raise UnsupportedError("finding does not name its triggering request")
        status = payload.get("http_status") if isinstance(payload.get("http_status"), int) else None
        declared = [int(s) for s in details.get("declared_statuses") or [] if str(s).isdigit()]
        if rule == "no_server_error":
            allowed = [s for s in declared if s < 500] or [200, 201, 204, 400, 401, 403, 404, 409, 422]
            expected = [HttpStatusCheck(id="no-server-error", request=request_name, one_of=allowed)]
            category = "http_error"
        elif rule == "undeclared_status":
            if not declared:
                raise UnsupportedError("undeclared-status finding lacks the declared statuses")
            expected = [HttpStatusCheck(id="declared-status", request=request_name, one_of=declared)]
            category, status = "contract_violation", None
        elif rule == "input_validation":
            expected = [
                CompareCheck(
                    id="invalid-input-rejected",
                    left=ValueRef(source="status", ref=request_name),
                    operator="ge",
                    right=ValueRef(source="literal", value=400),
                )
            ]
            category, status = "contract_violation", None
        elif rule == "authz_disclosure":
            fields = [str(f) for f in details.get("fields") or [] if re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]*", str(f))]
            if not fields:
                raise UnsupportedError("disclosure finding lacks the leaked field names")
            expected = [
                JsonFieldCheck(id=f"no-leak-{f}", request=request_name, path=f"$.{f}", exists=False) for f in fields[:5]
            ]
            category = "contract_violation"
        else:  # response_schema
            paths = [m for e in details.get("schema_errors") or [] if (m := _SCHEMA_REQUIRED.match(str(e)))]
            if not paths:
                raise UnsupportedError(
                    "only missing-field schema violations are expressible as oracle checks; review the type mismatch"
                )
            expected = [
                JsonFieldCheck(
                    id=_oracle_id(f"field-{m.group(2)}"),
                    request=request_name,
                    path=f"{m.group(1)}.{m.group(2)}",
                    exists=True,
                )
                for m in paths[:5]
            ]
            category, status = "contract_violation", None
    recipe = payload.get("negative_control_recipe")
    return OracleSpec(
        oracle_id=_oracle_id(f"disc-{invariant_id}"),
        description=f"discovered violation of {invariant_id}" + (f" v{version}" if version else ""),
        requests=requests,
        sql_observations=sql_observations,
        setup=setup,
        preconditions=preconditions,
        actions=actions,
        observe=observe,
        expected=expected,
        reference_failure=ReferenceFailure(
            category=category,  # type: ignore[arg-type]
            predicate=str(payload.get("predicate") or invariant_id)[:500],
            operation_id=operation,
            http_status=status,
            failed_check_ids=[c.id for c in expected if c.id],
        ),
        negative_control=NegativeControl(
            fixture_ref="generated:negative",
            description=str(recipe)[:500] if recipe else "replay the sequence without the violating step",
        ),
        repetitions=3,
        normalization=Normalization(patterns=["timestamp", "uuid"]),
    )


def _api_oracle(spec: InvariantSpec, payload: Mapping[str, Any]) -> OracleSpec:
    from bugclone_discovery.invariants import api_invariant_oracle

    oracle = api_invariant_oracle(spec)
    recipe = payload.get("negative_control_recipe") or spec.negative_control_recipe
    return oracle.model_copy(
        update={
            "negative_control": NegativeControl(
                fixture_ref="generated:negative",
                description=str(recipe)[:500] if recipe else "the same requests by an authorized actor",
            ),
            "normalization": Normalization(patterns=["timestamp", "uuid"]),
        }
    )


def build_test_plan(
    *, plan_id: str, case_id: str, payload: Mapping[str, Any], app_spec_hash: str | None = None
) -> TestPlan:
    """TestPlan for the reproduction engine (planner ``discovery``)."""
    oracle = derive_oracle(payload)
    predicates: list[dict[str, Any]] = []
    raw_pred = payload.get("scoped_predicate")
    if isinstance(raw_pred, Mapping):
        predicates.append(ScopedPredicate.model_validate(raw_pred).model_dump(mode="json"))
    return TestPlan(
        plan_id=plan_id,
        case_id=case_id,
        oracle=oracle,
        app_spec_hash=app_spec_hash,
        fixture_strategy=FixtureStrategy(data_mode="synthetic_only", predicates=predicates),
        provenance=PlanProvenance(planner="discovery"),
    )
