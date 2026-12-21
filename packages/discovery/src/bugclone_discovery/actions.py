# SPDX-License-Identifier: Apache-2.0
"""Action vocabulary and the pre-execution action validator (§21.6 ActionSpec, DT-02).

Every action the planner (or an optional model) proposes is checked here *before* anything runs:
unknown targets, operations or routes outside the approved allowlist, unknown or unauthorized
actors, absolute/cross-origin URLs, shell or SQL fragments, oversized payloads and capability classes
that the campaign did not enable are all denied with a typed POLICY_DENIED error.
"""

from __future__ import annotations

import json
import re
from collections.abc import Iterable, Mapping
from typing import Any

from bugclone_discovery.appmodel import AppModel
from bugclone_domain.enums import ActionKind, DiscoveryCapability
from bugclone_domain.errors import PolicyDeniedError
from bugclone_domain.models.discovery import ActionSpec, DiscoverySpec

MAX_INPUT_BYTES = 16 * 1024
ANONYMOUS = "anonymous"
MAX_DEPTH = 8
_UI_KINDS = frozenset({ActionKind.NAVIGATE, ActionKind.CLICK, ActionKind.FILL, ActionKind.SELECT, ActionKind.SUBMIT})
_INPUT_REF = re.compile(r"^[a-z0-9][a-z0-9_\-:.]{0,127}$")
_DANGEROUS = (
    re.compile(r"[a-z][a-z0-9+.\-]*://", re.IGNORECASE),
    re.compile(r"^//"),
    re.compile(r"\$\(|`|&&|\|\||\x00"),
    re.compile(r";\s*(drop|delete|insert|update|alter|truncate|grant|revoke|copy|create)\b", re.IGNORECASE),
    re.compile(r"\bunion\s+(all\s+)?select\b", re.IGNORECASE),
    re.compile(r"\b(rm|curl|wget|bash|sh|powershell|nc)\s+-", re.IGNORECASE),
)


def _deny(message: str, **details: Any) -> PolicyDeniedError:
    return PolicyDeniedError(message, details={k: str(v)[:200] for k, v in details.items()})


def _scan(value: Any, path: str, depth: int = 0) -> None:
    if depth > MAX_DEPTH:
        raise _deny("action input nests too deeply", path=path)
    if isinstance(value, str):
        for pattern in _DANGEROUS:
            if pattern.search(value):
                raise _deny("action input contains a URL, shell or SQL fragment", path=path)
    elif isinstance(value, Mapping):
        for key, item in value.items():
            _scan(str(key), f"{path}.<key>", depth + 1)
            _scan(item, f"{path}.{key}", depth + 1)
    elif isinstance(value, list):
        for index, item in enumerate(value):
            _scan(item, f"{path}[{index}]", depth + 1)


class ActionValidator:
    """Deterministic policy gate between proposed actions and the sandbox runner."""

    def __init__(self, model: AppModel, spec: DiscoverySpec) -> None:
        self.model = model
        self.spec = spec
        self.capabilities = set(spec.allowed_capabilities)
        self.allowed_operations = set(spec.allowed_operations)
        self.allowed_routes = set(spec.allowed_routes)
        self.accounts = {a.id: a.role for a in model.accounts}
        profiles = set(spec.actor_profiles)
        self.allowed_actors = {a.id for a in model.accounts if not profiles or a.id in profiles or a.role in profiles}

    def operation_allowed(self, operation_id: str) -> bool:
        return not self.allowed_operations or operation_id in self.allowed_operations

    def actors_for_role(self, role: str) -> list[str]:
        return sorted(a for a in self.allowed_actors if self.accounts.get(a) == role)

    def allowed_roles(self) -> list[str]:
        return sorted({self.accounts[a] for a in self.allowed_actors})

    def validate(self, action: ActionSpec) -> ActionSpec:
        if action.actor_id == ANONYMOUS:
            op = self.model.operations.get(action.target_handle.removeprefix("rest:"))
            if op is None or op.secured:
                raise _deny("anonymous actions are limited to unsecured operations", target=action.target_handle)
        elif action.actor_id not in self.accounts:
            raise _deny("unknown actor: only synthetic accounts of the app manifest may act", actor=action.actor_id)
        elif action.actor_id not in self.allowed_actors:
            raise _deny("actor is outside the campaign's approved actor profiles", actor=action.actor_id)
        if action.input_ref is not None and not _INPUT_REF.match(action.input_ref):
            raise _deny("input_ref must be a registry reference, not free text")
        encoded = json.dumps(action.inputs, default=str)
        if len(encoded.encode("utf-8")) > MAX_INPUT_BYTES:
            raise _deny("action inputs exceed the payload limit", limit=MAX_INPUT_BYTES)
        _scan(action.inputs, "$")
        for pre in action.preconditions:
            _scan(pre, "$.preconditions")
        kind = action.kind
        if kind == ActionKind.REST:
            self._validate_rest(action)
        elif kind in _UI_KINDS:
            if DiscoveryCapability.UI_ACTIONS not in self.capabilities:
                raise _deny("UI actions are not enabled for this campaign", kind=kind.value)
            route = action.target_handle.removeprefix("ui:")
            if not action.target_handle.startswith("ui:") or route not in set(self.model.ui_routes):
                raise _deny("unknown UI target: not in the discovered capability registry", target=action.target_handle)
            if self.allowed_routes and route not in self.allowed_routes:
                raise _deny("UI route is outside the approved route allowlist", target=route)
        elif kind == ActionKind.EVENT:
            if DiscoveryCapability.EVENT_SCENARIOS not in self.capabilities:
                raise _deny("event scenarios are not enabled for this campaign")
            self._validate_rest(action)
        elif kind == ActionKind.FAULT:
            raise _deny(
                "fault scenarios need an approved dependency fault profile; none is bound to this campaign",
                kind=kind.value,
            )
        elif kind not in (ActionKind.OBSERVE, ActionKind.RESET):
            raise _deny("unsupported action kind", kind=kind.value)
        return action

    def _validate_rest(self, action: ActionSpec) -> None:
        if DiscoveryCapability.REST_CONTRACT not in self.capabilities:
            raise _deny("REST actions are not enabled for this campaign")
        if not action.target_handle.startswith("rest:"):
            raise _deny("unknown target: REST actions name a registry handle 'rest:<operationId>'")
        op_id = action.target_handle.removeprefix("rest:")
        op = self.model.operations.get(op_id)
        if op is None:
            raise _deny("unknown target: not in the discovered capability registry", target=action.target_handle)
        if not self.operation_allowed(op_id):
            raise _deny("operation is outside the approved operation allowlist", target=op_id)
        path = action.inputs.get("path")
        if path is not None:
            if not isinstance(path, str) or not path.startswith("/") or path.startswith("//"):
                raise _deny("request path must be service-relative", target=op_id)
            if not _path_matches(op.path, path):
                raise _deny("request path does not match the operation's path template", target=op_id)
        headers = action.inputs.get("headers") or {}
        if not isinstance(headers, Mapping) or any(
            str(k).lower() in {"authorization", "cookie", "host", "x-forwarded-host", "proxy-authorization"}
            for k in headers
        ):
            raise _deny("actions may not set credential or routing headers", target=op_id)


def _path_matches(template: str, path: str) -> bool:
    pattern = "^" + re.sub(r"\\\{[^/]+?\\\}", r"[^/]+", re.escape(template)) + "$"
    return re.match(pattern, path.split("?", 1)[0]) is not None


def validate_all(validator: ActionValidator, actions: Iterable[ActionSpec]) -> list[ActionSpec]:
    return [validator.validate(a) for a in actions]
