# SPDX-License-Identifier: Apache-2.0
"""Pure standard-library oracle check semantics shared by the evaluator and generated capsule tests.

Everything between the ``BEGIN EMBED`` and ``END EMBED`` markers is copied verbatim into generated
``tests/test_api.py`` files (:func:`bugclone_oracle.render_pytest`). That region may only import the
standard library and must be self-contained, so that the evaluator inside BugClone and an exported
capsule test apply exactly the same check semantics (JSONPath subset, value comparison, regex
safety, normalization of volatile values, check evaluation).

Checks and observations are plain JSON-shaped mappings here (``model_dump(mode="json")`` of the
``bugclone_domain.models.oracle`` models). Observations are obtained through the :class:`Lookup`
protocol; the evaluator implements it over an ``ExecutionReceipt``, the generated pytest file over
live HTTP/SQL observations.
"""

from __future__ import annotations

import json
import re
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from datetime import datetime
from decimal import Decimal, InvalidOperation
from typing import Any, Literal, Protocol

# --- BEGIN EMBED: bugclone_oracle.semantics ---
Scope = Literal["precondition", "expected"]
CheckStatus = Literal["passed", "failed", "unresolved", "unsupported"]

SCOPE_PHASES: dict[str, tuple[str, ...]] = {"precondition": ("setup",), "expected": ("actions", "observe")}
PHASE_RANK: dict[str, int] = {"setup": 0, "actions": 1, "observe": 2}

# ----------------------------------------------------------------------------------------- JSONPath
# Identical to bugclone_domain.models.oracle.validate_jsonpath (same regex, same ``re.match``).
JSONPATH_PATTERN = re.compile(r"^\$(\.[A-Za-z_][A-Za-z0-9_\-]*|\[\d+\])*$")
_JSONPATH_SEGMENT = re.compile(r"\.([A-Za-z_][A-Za-z0-9_\-]*)|\[(\d+)\]")
_MAX_INDEX_DIGITS = 18


class JsonPathError(ValueError):
    """The path is outside the supported JSONPath subset ``$``, ``$.a.b``, ``$.items[0].qty``."""


class JsonPathNotFound(LookupError):
    """The path is valid but does not resolve inside the document."""


def parse_jsonpath(path: str) -> tuple[str | int, ...]:
    """Split a supported JSONPath into field names and list indexes."""
    if not isinstance(path, str) or JSONPATH_PATTERN.match(path) is None:
        raise JsonPathError("unsupported JSONPath; allowed subset: $, $.field, $.a.b, $.items[0].qty")
    body = path[:-1] if path.endswith("\n") else path
    segments: list[str | int] = []
    for match in _JSONPATH_SEGMENT.finditer(body, 1):
        name, index = match.group(1), match.group(2)
        if name is not None:
            segments.append(name)
        else:
            segments.append(int(index) if len(index) <= _MAX_INDEX_DIGITS else 10**_MAX_INDEX_DIGITS)
    return tuple(segments)


def jsonpath_find(obj: Any, path: str) -> tuple[bool, Any]:
    """Return ``(found, value)``; raises :class:`JsonPathError` for unsupported paths."""
    current = obj
    for segment in parse_jsonpath(path):
        if isinstance(segment, int):
            if isinstance(current, list | tuple) and segment < len(current):
                current = current[segment]
                continue
            return False, None
        if isinstance(current, Mapping) and segment in current:
            current = current[segment]
            continue
        return False, None
    return True, current


def jsonpath_get(obj: Any, path: str) -> Any:
    """Resolve ``path`` in ``obj``; raises :class:`JsonPathNotFound` when it does not resolve."""
    found, value = jsonpath_find(obj, path)
    if not found:
        raise JsonPathNotFound(f"JSONPath {path} does not resolve")
    return value


# ----------------------------------------------------------------------------------------- comparison
class NotComparable(Exception):
    """The operands cannot be compared with the requested operator (the check is unresolved)."""


_NUMERIC_TEXT = re.compile(r"^[+-]?(?:[0-9]+(?:\.[0-9]*)?|\.[0-9]+)(?:[eE][+-]?[0-9]{1,4})?$")


def _as_decimal(value: Any) -> Decimal | None:
    if isinstance(value, bool):
        return None
    if isinstance(value, int):
        return Decimal(value)
    if isinstance(value, float):
        if value != value or value in (float("inf"), float("-inf")):
            return None
        return Decimal(repr(value))
    if isinstance(value, Decimal):
        return value if value.is_finite() else None
    return None


def _decimal_from_text(text: str) -> Decimal | None:
    stripped = text.strip()
    if len(stripped) > 64 or _NUMERIC_TEXT.match(stripped) is None:
        return None
    try:
        return Decimal(stripped)
    except InvalidOperation:
        return None


def _numeric_pair(left: Any, right: Any) -> tuple[Decimal, Decimal] | None:
    """Numbers compare numerically; a numeric string is coerced only when the other side is a number."""
    dl, dr = _as_decimal(left), _as_decimal(right)
    if dl is not None and dr is not None:
        return dl, dr
    if dl is not None and isinstance(right, str):
        dr = _decimal_from_text(right)
    elif dr is not None and isinstance(left, str):
        dl = _decimal_from_text(left)
    if dl is not None and dr is not None:
        return dl, dr
    return None


def values_equal(left: Any, right: Any, *, wildcard: str | None = None) -> bool:
    """Deep JSON equality; numbers compare numerically (``1 == 1.0 == "1"``), booleans never equal numbers.

    With ``wildcard`` set, a value equal to that placeholder on either side matches anything (used for
    registered dynamic fields after normalization).
    """
    if wildcard is not None and (
        (isinstance(left, str) and left == wildcard) or (isinstance(right, str) and right == wildcard)
    ):
        return True
    pair = _numeric_pair(left, right)
    if pair is not None:
        return pair[0] == pair[1]
    if isinstance(left, bool) or isinstance(right, bool):
        return isinstance(left, bool) and isinstance(right, bool) and left is right
    if left is None or right is None:
        return left is None and right is None
    if isinstance(left, str) and isinstance(right, str):
        return left == right
    if isinstance(left, Mapping) and isinstance(right, Mapping):
        return set(left.keys()) == set(right.keys()) and all(
            values_equal(left[k], right[k], wildcard=wildcard) for k in left
        )
    if isinstance(left, list | tuple) and isinstance(right, list | tuple):
        return len(left) == len(right) and all(
            values_equal(a, b, wildcard=wildcard) for a, b in zip(left, right, strict=True)
        )
    return False


def _parse_datetime(text: str) -> datetime | None:
    if len(text) < 10 or len(text) > 40 or not text[:4].isdigit():
        return None
    try:
        return datetime.fromisoformat(text[:-1] + "+00:00" if text.endswith(("Z", "z")) else text)
    except ValueError:
        return None


def _order(left: Any, right: Any) -> int:
    pair = _numeric_pair(left, right)
    if pair is not None:
        return (pair[0] > pair[1]) - (pair[0] < pair[1])
    if isinstance(left, str) and isinstance(right, str):
        dl, dr = _parse_datetime(left), _parse_datetime(right)
        if dl is not None and dr is not None and (dl.tzinfo is None) == (dr.tzinfo is None):
            return (dl > dr) - (dl < dr)
        return (left > right) - (left < right)
    raise NotComparable(f"cannot order {type(left).__name__} and {type(right).__name__}")


def _contains(container: Any, item: Any) -> bool:
    if isinstance(container, str):
        if not isinstance(item, str):
            raise NotComparable("a string can only contain a string")
        return item in container
    if isinstance(container, list | tuple):
        return any(values_equal(element, item) for element in container)
    if isinstance(container, Mapping):
        if not isinstance(item, str):
            raise NotComparable("an object can only contain a key (string)")
        return item in container
    raise NotComparable(f"{type(container).__name__} cannot contain values")


def compare_values(operator: str, left: Any, right: Any) -> bool:
    """Apply a ``CompareOp``; raises :class:`NotComparable` for incompatible operands."""
    if operator == "eq":
        return values_equal(left, right)
    if operator == "ne":
        return not values_equal(left, right)
    if operator in ("lt", "le", "gt", "ge"):
        order = _order(left, right)
        return {"lt": order < 0, "le": order <= 0, "gt": order > 0, "ge": order >= 0}[operator]
    if operator == "contains":
        return _contains(left, right)
    if operator == "not_contains":
        return not _contains(left, right)
    if operator == "matches":
        if not isinstance(right, str):
            raise NotComparable("the right operand of 'matches' must be a regex string")
        if isinstance(left, bool) or not isinstance(left, str | int | float):
            raise NotComparable("only strings and numbers can be matched against a regex")
        return regex_search(right, left if isinstance(left, str) else repr(left))
    raise NotComparable(f"unknown operator {operator!r}")


# ----------------------------------------------------------------------------------------- regex safety
MAX_REGEX_LENGTH = 200
MAX_REGEX_SUBJECT = 10_000
_BACKREFERENCE = re.compile(r"\\[1-9]|\(\?P=|\\g<")
_COUNTED = re.compile(r"\{[0-9]+(?:,[0-9]*)?\}|\{,[0-9]+\}")
_GROUP_PREFIX = re.compile(r"\(\?(?:[:=!>]|<[=!]|P?<[A-Za-z_][A-Za-z0-9_]*>|[aiLmsux\-]+:?|#[^)]*)")


def regex_rejection_reason(pattern: str) -> str | None:
    """Return why ``pattern`` is unsafe/invalid for evaluation, or ``None`` when it may be used.

    Rejected: patterns longer than 200 characters, backreferences, and repeated groups that contain
    a quantifier or an alternation (``(a+)+``, ``(a|ab)*``): the constructs behind catastrophic
    backtracking in a backtracking engine.
    """
    if not isinstance(pattern, str):
        return "regex must be a string"
    if len(pattern) > MAX_REGEX_LENGTH:
        return f"regex longer than {MAX_REGEX_LENGTH} characters"
    if _BACKREFERENCE.search(pattern):
        return "regex backreferences are not allowed"
    stack: list[bool] = [False]  # per open group: does it contain a quantifier or alternation?
    i, n = 0, len(pattern)
    while i < n:
        char = pattern[i]
        if char == "\\":
            i += 2
            continue
        if char == "[":
            i += 1
            if i < n and pattern[i] == "^":
                i += 1
            if i < n and pattern[i] == "]":
                i += 1
            while i < n and pattern[i] != "]":
                i += 2 if pattern[i] == "\\" else 1
            i += 1
            continue
        if char == "(":
            stack.append(False)
            prefix = _GROUP_PREFIX.match(pattern, i)
            i = prefix.end() if prefix is not None else i + 1
            continue
        if char == ")":
            inner = stack.pop() if len(stack) > 1 else False
            i += 1
            repeated = i < n and (pattern[i] in "*+" or _COUNTED.match(pattern, i) is not None)
            if repeated and inner:
                return "repeated groups containing quantifiers or alternation are not allowed (backtracking risk)"
            if inner or repeated or (i < n and pattern[i] == "?"):
                stack[-1] = True
            continue
        if char in "*+?|" or (char == "{" and _COUNTED.match(pattern, i) is not None):
            stack[-1] = True
        i += 1
    try:
        re.compile(pattern)
    except re.error:
        return "invalid regex"
    return None


def regex_search(pattern: str, text: str) -> bool:
    """Bounded ``re.search``; raises :class:`NotComparable` for rejected patterns."""
    reason = regex_rejection_reason(pattern)
    if reason is not None:
        raise NotComparable(reason)
    return re.search(pattern, text[:MAX_REGEX_SUBJECT]) is not None


# ----------------------------------------------------------------------------------------- normalization
VOLATILE_PATTERNS: dict[str, re.Pattern[str]] = {
    "uuid": re.compile(
        r"(?<![0-9A-Za-z])[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}(?![0-9A-Za-z])"
    ),
    "timestamp": re.compile(
        r"(?<![0-9])[0-9]{4}-[0-9]{2}-[0-9]{2}[T ][0-9]{2}:[0-9]{2}(?::[0-9]{2}(?:[.,][0-9]+)?)?"
        r"(?:Z|[+-][0-9]{2}(?::?[0-9]{2})?)?(?![0-9])"
    ),
    "hex_id": re.compile(
        r"(?<![0-9A-Za-z])(?=[0-9a-fA-F]*[a-fA-F])(?=[0-9a-fA-F]*[0-9])[0-9a-fA-F]{16,}(?![0-9A-Za-z])"
    ),
}
TEXT_PATTERN_ORDER: tuple[str, ...] = ("uuid", "timestamp", "hex_id")
_ID_KEY = re.compile(r"^(?:id|.*_id|.*[a-z0-9]Id)$")
DYNAMIC_PLACEHOLDER = "<dynamic>"


def mask_text(text: str, patterns: Sequence[str], applied: set[str]) -> str:
    """Replace registered volatile patterns (uuid, timestamp, hex_id) by placeholders."""
    for name in TEXT_PATTERN_ORDER:
        if name in patterns:
            masked = VOLATILE_PATTERNS[name].sub(f"<{name}>", text)
            if masked != text:
                applied.add(f"pattern:{name}")
                text = masked
    return text


def _is_integer_like(value: Any) -> bool:
    if isinstance(value, bool):
        return False
    return isinstance(value, int) or (isinstance(value, str) and value.isascii() and value.isdigit())


def _mask_recursive(value: Any, patterns: Sequence[str], applied: set[str]) -> Any:
    if isinstance(value, Mapping):
        out: dict[Any, Any] = {}
        for key, item in value.items():
            if "integer_id" in patterns and isinstance(key, str) and _ID_KEY.match(key) and _is_integer_like(item):
                out[key] = "<integer_id>"
                applied.add("pattern:integer_id")
            else:
                out[key] = _mask_recursive(item, patterns, applied)
        return out
    if isinstance(value, list | tuple):
        return [_mask_recursive(item, patterns, applied) for item in value]
    if isinstance(value, str):
        return mask_text(value, patterns, applied)
    return value


def _mask_path(root: Any, path: str, applied: set[str]) -> Any:
    try:
        segments = parse_jsonpath(path)
    except JsonPathError:
        return root
    if not segments:
        applied.add(f"dynamic_field:{path}")
        return DYNAMIC_PLACEHOLDER
    parent = root
    for segment in segments[:-1]:
        if isinstance(segment, int):
            if not (isinstance(parent, list) and segment < len(parent)):
                return root
        elif not (isinstance(parent, dict) and segment in parent):
            return root
        parent = parent[segment]
    last = segments[-1]
    if isinstance(last, int) and isinstance(parent, list) and last < len(parent):
        parent[last] = DYNAMIC_PLACEHOLDER
        applied.add(f"dynamic_field:{path}")
    elif isinstance(last, str) and isinstance(parent, dict) and last in parent:
        parent[last] = DYNAMIC_PLACEHOLDER
        applied.add(f"dynamic_field:{path}")
    return root


def mask_value(value: Any, patterns: Sequence[str], dynamic_fields: Sequence[str], applied: set[str]) -> Any:
    """Return a masked copy: registered patterns and the registered dynamic JSONPaths become placeholders."""
    masked = _mask_recursive(value, patterns, applied)
    for path in dynamic_fields:
        masked = _mask_path(masked, path, applied)
    return masked


_MAX_REPORT_STR = 256
_MAX_REPORT_ITEMS = 20
_MAX_REPORT_DEPTH = 6


def bounded(value: Any, depth: int = 0) -> Any:
    """Bounded, JSON-safe copy of a value for reports (long strings / collections are truncated)."""
    if depth > _MAX_REPORT_DEPTH:
        return "<nested>"
    if isinstance(value, str):
        if len(value) > _MAX_REPORT_STR:
            return value[:_MAX_REPORT_STR] + f"...(+{len(value) - _MAX_REPORT_STR} chars)"
        return value
    if isinstance(value, bool) or value is None or isinstance(value, int):
        return value
    if isinstance(value, float):
        return value if value == value and value not in (float("inf"), float("-inf")) else repr(value)
    if isinstance(value, Decimal):
        return str(value)
    if isinstance(value, Mapping):
        items = list(value.items())
        out = {str(k): bounded(v, depth + 1) for k, v in items[:_MAX_REPORT_ITEMS]}
        if len(items) > _MAX_REPORT_ITEMS:
            out["..."] = f"+{len(items) - _MAX_REPORT_ITEMS} keys"
        return out
    if isinstance(value, list | tuple):
        head = [bounded(v, depth + 1) for v in value[:_MAX_REPORT_ITEMS]]
        if len(value) > _MAX_REPORT_ITEMS:
            head.append(f"...(+{len(value) - _MAX_REPORT_ITEMS} items)")
        return head
    return bounded(str(value), depth)


def canonical(value: Any) -> str:
    """Compact deterministic JSON text (sorted keys) used in check descriptions and marker corpora."""
    return json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=False, default=str)


# ----------------------------------------------------------------------------------------- descriptions
def describe_selector(selector: Any) -> str:
    if not isinstance(selector, Mapping):
        return canonical(selector)
    return canonical({k: v for k, v in selector.items() if v is not None})


def describe_ref(ref: Any) -> str:
    """Stable textual form of a ValueRef mapping, e.g. ``response.get_order.$.shipped``."""
    if not isinstance(ref, Mapping):
        return canonical(ref)
    source = ref.get("source")
    if source == "literal":
        return canonical(ref.get("value"))
    text = f"{source}.{ref.get('ref')}"
    path = ref.get("path")
    return f"{text}.{path}" if path else text


def describe_check(check: Mapping[str, Any]) -> str:
    """Stable textual form of a check (without its id); used as ``expected`` and in signature predicates."""
    kind = check.get("kind")
    if kind == "http_status":
        request = check.get("request")
        parts = []
        if check.get("equals") is not None:
            parts.append(f"status({request}) == {check['equals']}")
        if check.get("one_of") is not None:
            parts.append(f"status({request}) in {canonical(sorted(check['one_of']))}")
        return " and ".join(parts) if parts else f"status({request}) is 2xx"
    if kind == "json_field":
        subject = f"json({check.get('request')}){check.get('path')}"
        parts = []
        if check.get("exists") is not None:
            parts.append(f"{subject} {'exists' if check['exists'] else 'is absent'}")
        if check.get("equals") is not None:
            parts.append(f"{subject} == {canonical(check['equals'])}")
        return " and ".join(parts) if parts else f"{subject} exists"
    if kind == "compare":
        return f"{describe_ref(check.get('left'))} {check.get('operator')} {describe_ref(check.get('right'))}"
    if kind == "ui_visible":
        state = "visible" if check.get("visible", True) else "hidden"
        return f"ui({describe_selector(check.get('target'))}) is {state}"
    if kind == "ui_text":
        subject = f"text({describe_selector(check.get('target'))})"
        parts = []
        if check.get("equals") is not None:
            parts.append(f"{subject} == {canonical(check['equals'])}")
        if check.get("contains") is not None:
            parts.append(f"{subject} contains {canonical(check['contains'])}")
        if check.get("regex") is not None:
            parts.append(f"{subject} matches {canonical(check['regex'])}")
        return " and ".join(parts) if parts else f"{subject} is present"
    if kind == "sql_value":
        path = check.get("path") or "$[0]"
        return f"sql({check.get('observation')}){path} {check.get('operator', 'eq')} {canonical(check.get('value'))}"
    if kind == "command_exit":
        return f"exit({check.get('command')}) == {check.get('equals', 0)}"
    if kind == "command_json":
        return (
            f"json(command {check.get('command')}){check.get('path')} "
            f"{check.get('operator', 'eq')} {canonical(check.get('value'))}"
        )
    if kind == "no_marker":
        source = check.get("source", "logs")
        where = check.get("service") or check.get("request")
        scope = f"{source}({where})" if where else str(source)
        return f"{canonical(check.get('marker'))} absent from {scope}"
    return f"unsupported check kind {canonical(kind)}"


# ----------------------------------------------------------------------------------------- evaluation
class Lookup(Protocol):
    """Read-only access to the observations of one scenario execution (JSON-shaped mappings)."""

    def http(self, request: str, scope: Scope) -> Mapping[str, Any] | None: ...

    def http_all(self, scope: Scope) -> list[Mapping[str, Any]]: ...

    def sql(self, name: str, scope: Scope) -> Mapping[str, Any] | None: ...

    def command(self, name: str, scope: Scope) -> Mapping[str, Any] | None: ...

    def ui_for_selector(self, selector: Mapping[str, Any], scope: Scope) -> list[Mapping[str, Any]]: ...

    def ui_ref(self, ref: str, scope: Scope) -> Mapping[str, Any] | None: ...

    def logs(self, service: str | None) -> Mapping[str, str] | None: ...

    def variable(self, name: str) -> tuple[bool, Any]: ...

    def unsupported_reason(self, source: str) -> str | None: ...


@dataclass
class EvalContext:
    """Normalization settings of the oracle plus the record of normalizations actually applied."""

    patterns: tuple[str, ...] = ()
    dynamic_fields: tuple[str, ...] = ()
    applied: set[str] = field(default_factory=set)

    def report(self, value: Any) -> Any:
        return bounded(mask_value(value, self.patterns, (), self.applied))


@dataclass(frozen=True)
class CheckResult:
    check_id: str
    status: CheckStatus
    expected: str
    actual: Any = None
    message: str = ""
    evidence: str | None = None


class Unresolved(Exception):
    """A check cannot be decided from the available observations (never a rule violation)."""


ABSENT = "<absent>"
MAX_MARKER_CORPUS = 262_144


def _http_observation(lookup: Lookup, request: Any, scope: Scope) -> Mapping[str, Any]:
    if not isinstance(request, str) or not request:
        raise Unresolved("check does not name a request")
    obs = lookup.http(request, scope)
    if obs is None:
        raise Unresolved(f"no observation of request {request!r} in the {scope} scope")
    if obs.get("error"):
        raise Unresolved(f"request {request!r} did not complete")
    return obs


def _sql_rows(lookup: Lookup, name: Any, scope: Scope) -> list[Any]:
    if not isinstance(name, str) or not name:
        raise Unresolved("check does not name a SQL observation")
    obs = lookup.sql(name, scope)
    if obs is None:
        raise Unresolved(f"no result of SQL observation {name!r} in the {scope} scope")
    if obs.get("error"):
        raise Unresolved(f"SQL observation {name!r} failed")
    rows = obs.get("rows")
    if not isinstance(rows, list):
        raise Unresolved(f"SQL observation {name!r} returned no rows list")
    return rows


def _command_observation(lookup: Lookup, name: Any, scope: Scope) -> Mapping[str, Any]:
    if not isinstance(name, str) or not name:
        raise Unresolved("check does not name a command")
    obs = lookup.command(name, scope)
    if obs is None:
        raise Unresolved(f"no result of command {name!r} in the {scope} scope")
    if obs.get("timed_out"):
        raise Unresolved(f"command {name!r} timed out")
    return obs


def _at_path(root: Any, path: str, ctx: EvalContext, normalized: bool) -> Any:
    if normalized:
        root = mask_value(root, ctx.patterns, ctx.dynamic_fields, ctx.applied)
    try:
        found, value = jsonpath_find(root, path)
    except JsonPathError as exc:
        raise Unresolved(str(exc)) from exc
    if not found:
        raise Unresolved(f"path {path} not found")
    return value


_ROW_PATH = re.compile(r"^\$\[\d+\]$")


def _sql_at_path(rows: list[Any], path: str, ctx: EvalContext, normalized: bool) -> Any:
    value = _at_path(rows, path, ctx, normalized)
    if _ROW_PATH.match(path) and isinstance(value, Mapping) and len(value) == 1:
        return next(iter(value.values()))  # single-column row resolves to its only value
    return value


def resolve_ref(ref: Mapping[str, Any], lookup: Lookup, scope: Scope, ctx: EvalContext, normalized: bool) -> Any:
    """Resolve a ValueRef mapping; raises :class:`Unresolved`."""
    source = ref.get("source")
    path = ref.get("path")
    if source == "literal":
        value = ref.get("value")
        return mask_value(value, ctx.patterns, (), ctx.applied) if normalized else value
    name = ref.get("ref")
    if not isinstance(name, str) or not name:
        raise Unresolved(f"{source} reference without a name")
    if source == "response":
        obs = _http_observation(lookup, name, scope)
        body = obs.get("json_body")
        if body is None:
            text = obs.get("text_excerpt")
            if path in (None, "$") and text is not None:
                return text
            raise Unresolved(f"response of {name!r} has no JSON body")
        return _at_path(body, path or "$", ctx, normalized)
    if source == "status":
        status = _http_observation(lookup, name, scope).get("status")
        if status is None:
            raise Unresolved(f"request {name!r} has no HTTP status")
        return status
    if source == "sql":
        return _sql_at_path(_sql_rows(lookup, name, scope), path or "$", ctx, normalized)
    if source == "command":
        obs = _command_observation(lookup, name, scope)
        body = obs.get("json_body")
        if path:
            if body is None:
                raise Unresolved(f"command {name!r} produced no JSON")
            return _at_path(body, path, ctx, normalized)
        if body is not None:
            return mask_value(body, ctx.patterns, (), ctx.applied) if normalized else body
        if obs.get("exit_code") is None:
            raise Unresolved(f"command {name!r} has no exit code")
        return obs.get("exit_code")
    if source == "var":
        found, value = lookup.variable(name)
        if not found:
            raise Unresolved(f"variable {name!r} is not defined")
        return _at_path(value, path or "$", ctx, normalized)
    if source == "ui":
        ui_obs = lookup.ui_ref(name, scope)
        if ui_obs is None:
            raise Unresolved(f"no UI observation for {name!r} in the {scope} scope")
        data = {key: ui_obs.get(key) for key in ("text", "visible", "url", "ok")}
        if path:
            return _at_path(data, path, ctx, False)
        if data["text"] is None:
            raise Unresolved(f"UI observation {name!r} has no text")
        return data["text"]
    raise Unresolved(f"unsupported value source {source!r}")


def _is_structured(value: Any) -> bool:
    return isinstance(value, Mapping | list | tuple)


def _compare_refs(
    operator: str,
    left_ref: Mapping[str, Any],
    right_ref: Mapping[str, Any],
    lookup: Lookup,
    scope: Scope,
    ctx: EvalContext,
) -> tuple[bool, Any]:
    left = resolve_ref(left_ref, lookup, scope, ctx, False)
    right = resolve_ref(right_ref, lookup, scope, ctx, False)
    actual = {"left": ctx.report(left), "right": ctx.report(right)}
    if operator in ("eq", "ne") and (_is_structured(left) or _is_structured(right)):
        left = resolve_ref(left_ref, lookup, scope, ctx, True)
        right = resolve_ref(right_ref, lookup, scope, ctx, True)
        return values_equal(left, right, wildcard=DYNAMIC_PLACEHOLDER) == (operator == "eq"), actual
    try:
        return compare_values(operator, left, right), actual
    except NotComparable as exc:
        raise Unresolved(f"values not comparable: {exc}") from exc


def _sources_of(check: Mapping[str, Any]) -> tuple[str, ...]:
    kind = check.get("kind")
    if kind in ("http_status", "json_field"):
        return ("http",)
    if kind in ("ui_visible", "ui_text"):
        return ("ui",)
    if kind == "sql_value":
        return ("sql",)
    if kind in ("command_exit", "command_json"):
        return ("command",)
    if kind == "no_marker":
        return ("logs",) if check.get("source", "logs") == "logs" else ("http",)
    if kind == "compare":
        mapping = {"response": "http", "status": "http", "sql": "sql", "command": "command", "ui": "ui"}
        sources = []
        for side in ("left", "right"):
            ref = check.get(side)
            source = mapping.get(ref.get("source", "")) if isinstance(ref, Mapping) else None
            if source is not None and source not in sources:
                sources.append(source)
        return tuple(sources)
    return ()


def _evaluate(check: Mapping[str, Any], lookup: Lookup, scope: Scope, ctx: EvalContext) -> tuple[bool, Any, Any]:
    """Return ``(passed, actual, evidence)`` or raise :class:`Unresolved`."""
    kind = check.get("kind")
    if kind == "http_status":
        obs = _http_observation(lookup, check.get("request"), scope)
        status = obs.get("status")
        if not isinstance(status, int) or isinstance(status, bool):
            raise Unresolved("no HTTP status observed")
        equals, one_of = check.get("equals"), check.get("one_of")
        passed = True
        if equals is not None:
            passed = passed and status == equals
        if one_of is not None:
            passed = passed and status in one_of
        if equals is None and one_of is None:
            passed = 200 <= status < 300
        return passed, status, None
    if kind == "json_field":
        obs = _http_observation(lookup, check.get("request"), scope)
        body = obs.get("json_body")
        path = str(check.get("path"))
        try:
            found, value = jsonpath_find(body, path) if body is not None else (False, None)
        except JsonPathError as exc:
            raise Unresolved(str(exc)) from exc
        equals, exists = check.get("equals"), check.get("exists")
        passed = True
        if exists is not None:
            passed = passed and found == bool(exists)
        if equals is not None:
            if found and (_is_structured(value) or _is_structured(equals)):
                normalized = _at_path(body, path, ctx, True)
                expected_n = mask_value(equals, ctx.patterns, (), ctx.applied)
                passed = passed and values_equal(normalized, expected_n, wildcard=DYNAMIC_PLACEHOLDER)
            else:
                passed = passed and found and values_equal(value, equals)
        if exists is None and equals is None:
            passed = found
        return passed, ctx.report(value) if found else ABSENT, None
    if kind == "compare":
        left, right = check.get("left"), check.get("right")
        if not isinstance(left, Mapping) or not isinstance(right, Mapping):
            raise Unresolved("compare check needs left and right value references")
        passed, actual = _compare_refs(str(check.get("operator")), left, right, lookup, scope, ctx)
        return passed, actual, None
    if kind == "sql_value":
        rows = _sql_rows(lookup, check.get("observation"), scope)
        path = check.get("path") or "$[0]"
        value = _sql_at_path(rows, path, ctx, False)
        expected = check.get("value")
        operator = str(check.get("operator", "eq"))
        if operator in ("eq", "ne") and (_is_structured(value) or _is_structured(expected)):
            value_n = _sql_at_path(rows, path, ctx, True)
            expected_n = mask_value(expected, ctx.patterns, (), ctx.applied)
            passed = values_equal(value_n, expected_n, wildcard=DYNAMIC_PLACEHOLDER) == (operator == "eq")
        else:
            try:
                passed = compare_values(operator, value, expected)
            except NotComparable as exc:
                raise Unresolved(f"values not comparable: {exc}") from exc
        return passed, ctx.report(value), None
    if kind == "command_exit":
        obs = _command_observation(lookup, check.get("command"), scope)
        exit_code = obs.get("exit_code")
        if not isinstance(exit_code, int) or isinstance(exit_code, bool):
            raise Unresolved("command has no exit code")
        return exit_code == check.get("equals", 0), exit_code, None
    if kind == "command_json":
        obs = _command_observation(lookup, check.get("command"), scope)
        body = obs.get("json_body")
        if body is None:
            raise Unresolved("command produced no JSON")
        value = _at_path(body, str(check.get("path")), ctx, False)
        try:
            passed = compare_values(str(check.get("operator", "eq")), value, check.get("value"))
        except NotComparable as exc:
            raise Unresolved(f"values not comparable: {exc}") from exc
        return passed, ctx.report(value), None
    if kind == "no_marker":
        marker = check.get("marker")
        if not isinstance(marker, str) or not marker:
            raise Unresolved("no_marker check without a marker")
        texts: list[str] = []
        if check.get("source", "logs") == "logs":
            service = check.get("service")
            logs = lookup.logs(service if isinstance(service, str) else None)
            if logs is None:
                raise Unresolved("service logs were not collected")
            texts = [str(text) for text in logs.values()]
        else:
            request = check.get("request")
            observations = (
                [_http_observation(lookup, request, scope)]
                if request
                else [obs for obs in lookup.http_all(scope) if not obs.get("error")]
            )
            for obs in observations:
                body = obs.get("json_body")
                texts.append(str(obs.get("text_excerpt") or "") + ("" if body is None else canonical(body)))
        present = any(marker in text[:MAX_MARKER_CORPUS] for text in texts)
        return not present, "present" if present else "absent", None
    if kind == "ui_visible":
        target = check.get("target")
        if not isinstance(target, Mapping):
            raise Unresolved("ui check without a selector")
        for obs in reversed(lookup.ui_for_selector(target, scope)):
            if obs.get("visible") is not None:
                visible = bool(obs.get("visible"))
            elif obs.get("step_action") == "expect_visible":
                visible = bool(obs.get("ok"))
            else:
                continue
            return visible == bool(check.get("visible", True)), visible, obs.get("screenshot_ref")
        raise Unresolved(f"no UI observation reports the visibility of {describe_selector(target)}")
    if kind == "ui_text":
        target = check.get("target")
        if not isinstance(target, Mapping):
            raise Unresolved("ui check without a selector")
        for obs in reversed(lookup.ui_for_selector(target, scope)):
            text = obs.get("text")
            if text is None:
                continue
            text = str(text)
            passed = True
            if check.get("equals") is not None:
                passed = passed and text == check["equals"]
            if check.get("contains") is not None:
                passed = passed and str(check["contains"]) in text
            if check.get("regex") is not None:
                try:
                    passed = passed and regex_search(str(check["regex"]), text)
                except NotComparable as exc:
                    raise Unresolved(str(exc)) from exc
            return passed, ctx.report(text), obs.get("screenshot_ref")
        raise Unresolved(f"no UI observation reports the text of {describe_selector(target)}")
    raise Unresolved(f"unsupported check kind {kind!r}")


def evaluate_check(check: Mapping[str, Any], lookup: Lookup, scope: Scope, ctx: EvalContext) -> CheckResult:
    """Evaluate one check (``check['id']`` must be assigned) against the observations of ``scope``."""
    check_id = str(check.get("id") or "")
    expected = describe_check(check)
    for source in _sources_of(check):
        reason = lookup.unsupported_reason(source)
        if reason is not None:
            return CheckResult(check_id, "unsupported", expected, None, reason)
    try:
        passed, actual, evidence = _evaluate(check, lookup, scope, ctx)
    except Unresolved as exc:
        return CheckResult(check_id, "unresolved", expected, None, str(exc))
    if passed:
        return CheckResult(check_id, "passed", expected, actual, "passed", evidence)
    return CheckResult(check_id, "failed", expected, actual, f"violated: {expected}", evidence)


SERVER_ERROR_PREFIX = "server-error:"


def server_error_checks(checks: Sequence[Mapping[str, Any]], lookup: Lookup, scope: Scope) -> list[CheckResult]:
    """Implicit failures: a 5xx response of a request that no ``http_status`` check of the scope governs."""
    governed = {c.get("request") for c in checks if c.get("kind") == "http_status"}
    first: dict[str, int] = {}
    for obs in lookup.http_all(scope):
        request, status = obs.get("request"), obs.get("status")
        if (
            isinstance(request, str)
            and request not in governed
            and request not in first
            and isinstance(status, int)
            and not isinstance(status, bool)
            and status >= 500
        ):
            first[request] = status
    return [
        CheckResult(
            f"{SERVER_ERROR_PREFIX}{request}",
            "failed",
            f"status({request}) < 500",
            first[request],
            f"unexpected server error {first[request]} from request {request!r}",
        )
        for request in sorted(first)
    ]


# --- END EMBED: bugclone_oracle.semantics ---
