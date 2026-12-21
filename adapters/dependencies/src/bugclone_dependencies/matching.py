# SPDX-License-Identifier: Apache-2.0
"""Request matchers shared by the HTTP stub engine and the fault proxy.

* Path patterns: ``/orders/{id}`` captures one segment, ``*`` matches one segment, a trailing ``**``
  matches the rest of the path. Matching is exact otherwise (no regular expressions on paths).
* Value matchers (query, headers, JSON body paths): a literal means equality; an object with exactly one
  operator key (``equals``, ``not_equals``, ``contains``, ``matches``, ``exists``, ``absent``, ``gt``,
  ``ge``, ``lt``, ``le``, ``one_of``) applies that operator. ``matches`` is a bounded ``re.fullmatch``.
* Body matcher: either a mapping of JSONPaths (``$.items[0].qty``) to value matchers, or a plain JSON
  object that must be contained in the request body (recursive subset match).
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Any

from bugclone_domain.models.oracle import validate_jsonpath

_MISSING = object()
_NO_DEFAULT = object()
_OPERATORS = frozenset(
    {"equals", "not_equals", "contains", "matches", "exists", "absent", "gt", "ge", "lt", "le", "one_of"}
)
MAX_REGEX_LEN = 200
_TOKEN_RE = re.compile(r"\.([A-Za-z_][A-Za-z0-9_\-]*)|\[(\d+)\]")


class MatcherError(ValueError):
    """Invalid matcher definition (raised at rule validation time, never at request time)."""


# ------------------------------------------------------------------------------------- JSONPath
def jsonpath_tokens(path: str) -> list[str | int]:
    validate_jsonpath(path)
    tokens: list[str | int] = []
    for m in _TOKEN_RE.finditer(path[1:]):
        name, index = m.groups()
        tokens.append(name if name is not None else int(index))
    return tokens


def jsonpath_get(obj: Any, path: str, default: Any = _NO_DEFAULT) -> Any:
    """Resolve the supported JSONPath subset; returns ``default`` (or raises KeyError) when absent."""
    cur = obj
    for tok in jsonpath_tokens(path):
        if isinstance(tok, int):
            if isinstance(cur, list) and 0 <= tok < len(cur):
                cur = cur[tok]
                continue
        elif isinstance(cur, dict) and tok in cur:
            cur = cur[tok]
            continue
        if default is _NO_DEFAULT:
            raise KeyError(path)
        return default
    return cur


# ------------------------------------------------------------------------------------- paths
@dataclass(frozen=True)
class PathPattern:
    raw: str
    segments: tuple[str, ...]

    @classmethod
    def compile(cls, pattern: str) -> PathPattern:
        if not pattern.startswith("/"):
            raise MatcherError(f"path pattern must start with '/': {pattern!r}")
        if "?" in pattern or "#" in pattern:
            raise MatcherError("path pattern must not contain a query or fragment; use the query matcher")
        segs = tuple(_split(pattern))
        for i, seg in enumerate(segs):
            if seg == "**" and i != len(segs) - 1:
                raise MatcherError("'**' is only allowed as the last path segment")
            if seg.startswith("{") != seg.endswith("}"):
                raise MatcherError(f"malformed path parameter segment {seg!r}")
            if seg.startswith("{") and not re.fullmatch(r"\{[A-Za-z_][A-Za-z0-9_]*\}", seg):
                raise MatcherError(f"invalid path parameter name {seg!r}")
        return cls(raw=pattern, segments=segs)

    def match(self, path: str) -> dict[str, str] | None:
        parts = _split(path)
        params: dict[str, str] = {}
        for i, seg in enumerate(self.segments):
            if seg == "**":
                params["**"] = "/".join(parts[i:])
                return params
            if i >= len(parts):
                return None
            part = parts[i]
            if seg == "*":
                continue
            if seg.startswith("{"):
                params[seg[1:-1]] = part
                continue
            if seg != part:
                return None
        return params if len(parts) == len(self.segments) else None


def _split(path: str) -> list[str]:
    stripped = path.strip("/")
    return stripped.split("/") if stripped else []


# ------------------------------------------------------------------------------------- values
def is_operator(spec: Any) -> bool:
    return isinstance(spec, dict) and len(spec) == 1 and next(iter(spec)) in _OPERATORS


def validate_value_matcher(spec: Any) -> None:
    if not is_operator(spec):
        return
    op, arg = next(iter(spec.items()))
    if op == "matches":
        if not isinstance(arg, str) or len(arg) > MAX_REGEX_LEN:
            raise MatcherError(f"'matches' needs a regex string of at most {MAX_REGEX_LEN} chars")
        try:
            re.compile(arg)
        except re.error as exc:
            raise MatcherError(f"invalid regex: {exc}") from exc
    elif op in ("exists", "absent") and not isinstance(arg, bool):
        raise MatcherError(f"'{op}' needs a boolean")
    elif op == "one_of" and not isinstance(arg, list):
        raise MatcherError("'one_of' needs a list")
    elif op in ("gt", "ge", "lt", "le") and (not isinstance(arg, int | float) or isinstance(arg, bool)):
        raise MatcherError(f"'{op}' needs a number")


def _num(value: Any) -> float | None:
    if isinstance(value, bool):
        return None
    if isinstance(value, int | float):
        return float(value)
    if isinstance(value, str):
        try:
            return float(value)
        except ValueError:
            return None
    return None


def _loose_equal(actual: Any, expected: Any, *, stringly: bool) -> bool:
    if stringly:
        return str(actual) == _to_str(expected)
    if isinstance(actual, bool) or isinstance(expected, bool):
        return actual is expected if isinstance(actual, bool) and isinstance(expected, bool) else False
    if isinstance(actual, int | float) and isinstance(expected, int | float):
        return float(actual) == float(expected)
    return bool(actual == expected)


def _to_str(value: Any) -> str:
    if isinstance(value, bool):
        return "true" if value else "false"
    return str(value)


def match_value(actual: Any, spec: Any, *, present: bool = True, stringly: bool = False) -> bool:
    """Match one value. ``present`` tells whether the value exists at all (query/header/path missing)."""
    if not is_operator(spec):
        return present and _loose_equal(actual, spec, stringly=stringly)
    op, arg = next(iter(spec.items()))
    if op == "exists":
        return present is arg
    if op == "absent":
        return (not present) is arg
    if not present:
        return False
    if op == "equals":
        return _loose_equal(actual, arg, stringly=stringly)
    if op == "not_equals":
        return not _loose_equal(actual, arg, stringly=stringly)
    if op == "contains":
        if isinstance(actual, str):
            return _to_str(arg) in actual
        if isinstance(actual, list):
            return any(_loose_equal(item, arg, stringly=False) for item in actual)
        if isinstance(actual, dict):
            return isinstance(arg, str) and arg in actual
        return False
    if op == "matches":
        return isinstance(actual, str | int | float) and re.fullmatch(str(arg), _to_str(actual)) is not None
    if op == "one_of":
        return any(_loose_equal(actual, item, stringly=stringly) for item in arg)
    left, right = _num(actual), _num(arg)
    if left is None or right is None:
        return False
    return {"gt": left > right, "ge": left >= right, "lt": left < right, "le": left <= right}[op]


# ------------------------------------------------------------------------------------- body
def is_path_matcher(body_matcher: dict[str, Any]) -> bool:
    keys = list(body_matcher)
    path_keys = [k for k in keys if k.startswith("$")]
    if path_keys and len(path_keys) != len(keys):
        raise MatcherError("body matcher mixes JSONPath keys and subset keys; use one style")
    return bool(path_keys)


def validate_body_matcher(body_matcher: dict[str, Any] | None) -> None:
    if not body_matcher:
        return
    if is_path_matcher(body_matcher):
        for path, spec in body_matcher.items():
            try:
                validate_jsonpath(path)
            except ValueError as exc:
                raise MatcherError(str(exc)) from exc
            validate_value_matcher(spec)


def subset_match(actual: Any, expected: Any) -> bool:
    """``expected`` is contained in ``actual`` (dict keys recursively, lists element-wise by position)."""
    if isinstance(expected, dict):
        if not isinstance(actual, dict):
            return False
        return all(k in actual and subset_match(actual[k], v) for k, v in expected.items())
    if isinstance(expected, list):
        if not isinstance(actual, list) or len(actual) < len(expected):
            return False
        return all(subset_match(a, e) for a, e in zip(actual, expected, strict=False))
    return _loose_equal(actual, expected, stringly=False)


def body_failures(body: Any, body_matcher: dict[str, Any] | None) -> list[str]:
    """Names of failing body criteria (paths only, never values)."""
    if not body_matcher:
        return []
    if is_path_matcher(body_matcher):
        failures = []
        for path, spec in body_matcher.items():
            value = jsonpath_get(body, path, default=_MISSING) if body is not None else _MISSING
            present = value is not _MISSING
            if not match_value(None if not present else value, spec, present=present):
                failures.append(f"body:{path}")
        return failures
    return [] if subset_match(body, body_matcher) else ["body:subset"]
