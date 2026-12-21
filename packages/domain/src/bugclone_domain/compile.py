# SPDX-License-Identifier: Apache-2.0
"""Deterministic OracleSpec -> ExecutablePlan compiler (shared by the oracle engine and the sandbox runner).

The compiler only knows registered action/check kinds. It assigns stable check ids, validates that
every referenced request / SQL observation / command exists, and derives the explicit execution
phases described in :mod:`bugclone_domain.models.oracle`.
"""

from __future__ import annotations

from typing import Any, Literal

from pydantic import Field

from bugclone_domain.canonical import content_hash
from bugclone_domain.errors import ValidationFailedError
from bugclone_domain.models.common import StrictModel
from bugclone_domain.models.oracle import (
    Action,
    ApprovedCommand,
    Check,
    CommandAction,
    CommandExitCheck,
    CommandJsonCheck,
    CompareCheck,
    HttpAction,
    HttpRequestSpec,
    HttpStatusCheck,
    JsonFieldCheck,
    NoMarkerCheck,
    OracleSpec,
    SqlObservation,
    SqlObserveAction,
    SqlValueCheck,
    UiAction,
)

Phase = Literal["setup", "actions", "observe"]


class ExecutablePlan(StrictModel):
    """What the sandbox executor runs. Contains no secrets; credentials for ``actor`` are injected."""

    plan_hash: str
    oracle_id: str
    requests: dict[str, HttpRequestSpec] = Field(default_factory=dict)
    sql_observations: dict[str, SqlObservation] = Field(default_factory=dict)
    commands: dict[str, ApprovedCommand] = Field(default_factory=dict)
    variables: dict[str, Any] = Field(default_factory=dict)
    setup: list[Action] = Field(default_factory=list)
    actions: list[Action] = Field(default_factory=list)
    observe: list[Action] = Field(default_factory=list)
    has_ui: bool = False

    def phases(self) -> list[tuple[Phase, list[Action]]]:
        return [("setup", self.setup), ("actions", self.actions), ("observe", self.observe)]


def _check_refs(check: Check) -> tuple[set[str], set[str], set[str]]:
    """Return (requests, sql_observations, commands) referenced by a check."""
    reqs: set[str] = set()
    sqls: set[str] = set()
    cmds: set[str] = set()
    if isinstance(check, HttpStatusCheck | JsonFieldCheck):
        reqs.add(check.request)
    elif isinstance(check, CompareCheck):
        for ref in (check.left, check.right):
            if ref.source in ("response", "status") and ref.ref:
                reqs.add(ref.ref)
            elif ref.source == "sql" and ref.ref:
                sqls.add(ref.ref)
            elif ref.source == "command" and ref.ref:
                cmds.add(ref.ref)
    elif isinstance(check, SqlValueCheck):
        sqls.add(check.observation)
    elif isinstance(check, CommandExitCheck | CommandJsonCheck):
        cmds.add(check.command)
    elif isinstance(check, NoMarkerCheck) and check.request:
        reqs.add(check.request)
    return reqs, sqls, cmds


def _produced(actions: list[Action]) -> tuple[set[str], set[str], set[str]]:
    reqs = {a.request for a in actions if isinstance(a, HttpAction)}
    sqls = {a.observation for a in actions if isinstance(a, SqlObserveAction)}
    cmds = {a.command for a in actions if isinstance(a, CommandAction)}
    return reqs, sqls, cmds


def assign_check_ids(spec: OracleSpec) -> OracleSpec:
    """Give every check a stable id (pre-N for preconditions, rule-N for expected)."""
    pre = [c if c.id else c.model_copy(update={"id": f"pre-{i + 1}"}) for i, c in enumerate(spec.preconditions)]
    exp = [c if c.id else c.model_copy(update={"id": f"rule-{i + 1}"}) for i, c in enumerate(spec.expected)]
    ids = [c.id for c in [*pre, *exp]]
    if len(ids) != len(set(ids)):
        raise ValidationFailedError("duplicate check ids in oracle", details={"ids": ids})
    return spec.model_copy(update={"preconditions": pre, "expected": exp})


def _validate_action_refs(spec: OracleSpec, actions: list[Action]) -> None:
    for action in actions:
        if isinstance(action, HttpAction) and action.request not in spec.requests:
            raise ValidationFailedError(f"action references unknown request {action.request!r}")
        if isinstance(action, SqlObserveAction) and action.observation not in spec.sql_observations:
            raise ValidationFailedError(f"action references unknown sql observation {action.observation!r}")
        if isinstance(action, CommandAction) and action.command not in spec.commands:
            raise ValidationFailedError(f"action references unknown command {action.command!r}")


def compile_executable_plan(spec: OracleSpec) -> tuple[OracleSpec, ExecutablePlan]:
    """Return the spec with assigned check ids and its executable plan. Raises ValidationFailedError."""
    spec = assign_check_ids(spec)
    for phase_actions in (spec.setup, spec.actions, spec.observe):
        _validate_action_refs(spec, phase_actions)

    def refs(checks: list[Check]) -> tuple[set[str], set[str], set[str]]:
        r: set[str] = set()
        s: set[str] = set()
        c: set[str] = set()
        for check in checks:
            a, b, d = _check_refs(check)
            r |= a
            s |= b
            c |= d
        return r, s, c

    pre_r, pre_s, pre_c = refs(spec.preconditions)
    exp_r, exp_s, exp_c = refs(spec.expected)
    for name in pre_r | exp_r:
        if name not in spec.requests:
            raise ValidationFailedError(f"check references unknown request {name!r}")
    for name in pre_s | exp_s:
        if name not in spec.sql_observations:
            raise ValidationFailedError(f"check references unknown sql observation {name!r}")
    for name in pre_c | exp_c:
        if name not in spec.commands:
            raise ValidationFailedError(f"check references unknown command {name!r}")

    setup: list[Action] = list(spec.setup)
    s_r, s_s, s_c = _produced(setup)
    setup += [HttpAction(request=n) for n in sorted(pre_r - s_r)]
    setup += [SqlObserveAction(observation=n) for n in sorted(pre_s - s_s)]
    setup += [CommandAction(command=n) for n in sorted(pre_c - s_c)]

    actions: list[Action] = list(spec.actions)
    observe: list[Action] = list(spec.observe)
    a_r, a_s, a_c = _produced(actions)
    o_r, o_s, o_c = _produced(observe)
    # A request used by expected checks is (re-)observed after the actions unless the actions produced it.
    observe += [HttpAction(request=n) for n in sorted(exp_r - a_r - o_r)]
    observe += [SqlObserveAction(observation=n) for n in sorted(exp_s - a_s - o_s)]
    observe += [CommandAction(command=n) for n in sorted(exp_c - a_c - o_c)]

    has_ui = any(isinstance(a, UiAction) for a in [*setup, *actions, *observe])
    body = {
        "oracle_id": spec.oracle_id,
        "requests": spec.requests,
        "sql_observations": spec.sql_observations,
        "commands": spec.commands,
        "variables": spec.variables,
        "setup": setup,
        "actions": actions,
        "observe": observe,
    }
    plan_hash = content_hash({k: _dump(v) for k, v in body.items()})
    plan = ExecutablePlan(
        plan_hash=plan_hash,
        oracle_id=spec.oracle_id,
        requests=spec.requests,
        sql_observations=spec.sql_observations,
        commands=spec.commands,
        variables=spec.variables,
        setup=setup,
        actions=actions,
        observe=observe,
        has_ui=has_ui,
    )
    return spec, plan


def _dump(value: Any) -> Any:
    if isinstance(value, dict):
        return {k: _dump(v) for k, v in value.items()}
    if isinstance(value, list):
        return [_dump(v) for v in value]
    if hasattr(value, "model_dump"):
        return value.model_dump(mode="json")
    return value
