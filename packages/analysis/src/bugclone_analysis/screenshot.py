# SPDX-License-Identifier: Apache-2.0
"""Screenshot grounding: an intake screenshot extends an API plan to the page it shows (Master §19.8, FP-09).

The deterministic planner first binds the expected invariant to API fields (for example
``shipped <= ordered`` on ``GET /orders/{order_id}``). This module then looks for the same failure on
a screenshot attached to the case and, when it is grounded, returns what the plan needs to observe it
in a browser as well. Grounding is strict and never guessed:

* the OCR lines of a non-reference screenshot show both fields of the invariant by name, each with a
  number, and those numbers violate the invariant (the screenshot shows the reported failure);
* the source renders each field under exactly one ``data-testid`` hook whose words contain the field
  name (``shipped`` -> ``shipped-qty``);
* exactly one ``GET`` route of the source serves the observed API resource under a prefix
  (``/ui/orders/{order_id}`` for ``/orders/{order_id}``), and every path parameter has a plain value
  in the plan.

Anything missing leaves the plan as it was, with a warning naming the reason. OCR text stays an
observation (``LIKELY`` at best): it selects what the browser checks, the run decides the verdict.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field

from bugclone_analysis.codeindex import CodeIndex, Route, normalize_route
from bugclone_analysis.evidence import EvidenceSet
from bugclone_analysis.predicates import words
from bugclone_domain.models.evidence import CodeReference, Observation

TESTID_RE = re.compile(r"""data-testid\s*=\s*\\?["']([A-Za-z0-9][A-Za-z0-9_\-]{0,79})\\?["']""")
ROUTE_PARAM_RE = re.compile(r"\{[^}/]+\}|:[A-Za-z_]\w*|<(?:[a-z]+:)?[A-Za-z_]\w*>")
PLAIN_VALUE_RE = re.compile(r"^[A-Za-z0-9_.\-]{1,64}$")
_OPS = {
    "lt": lambda a, b: a < b,
    "le": lambda a, b: a <= b,
    "gt": lambda a, b: a > b,
    "ge": lambda a, b: a >= b,
    "eq": lambda a, b: a == b,
    "ne": lambda a, b: a != b,
}


@dataclass(slots=True)
class TestIdHook:
    testid: str
    path: str
    line: int


@dataclass(slots=True)
class ScreenshotGrounding:
    """The page that shows the failure, the hooks of both fields and the OCR evidence behind them."""

    url: str
    route: Route
    hooks: dict[str, TestIdHook]
    ocr_values: dict[str, float]
    evidence_ids: list[str] = field(default_factory=list)
    code_refs: list[CodeReference] = field(default_factory=list)


def screenshot_lines(evidence: EvidenceSet) -> list[Observation]:
    """Usable OCR lines of screenshots that show the observed state (reference screenshots excluded)."""
    out = []
    for obs in evidence.usable():
        extractor = (obs.extractor or "").lower()
        typed = obs.data.get("type") in ("ocr_text", "visual_ocr_text")
        is_ocr = typed or "ocr" in extractor or "tesseract" in extractor
        if is_ocr and not obs.data.get("reference") and obs.source_artifact_id:
            out.append(obs)
    return out


def ocr_value(lines: list[Observation], name: str) -> tuple[float, str] | None:
    """The first number shown right after the label ``name`` (``Shipped 18``, ``Shipped: 18``)."""
    label = r"\b" + r"[\s_\-]+".join(re.escape(w) for w in words(name)) + r"\b"
    pattern = re.compile(label + r"\s*[:=]?\s*(-?\d+(?:[.,]\d+)?)\b", re.IGNORECASE)
    for obs in lines:
        match = pattern.search(obs.text_sanitized)
        if match:
            return float(match.group(1).replace(",", ".")), obs.id
    return None


def testid_hooks(index: CodeIndex) -> list[TestIdHook]:
    hooks = []
    for entry in index.files.values():
        for number, line in enumerate(entry.lines, start=1):
            for match in TESTID_RE.finditer(line):
                hooks.append(TestIdHook(match.group(1), entry.path, number))
    return hooks


def ui_routes(index: CodeIndex, api_path: str) -> list[Route]:
    """``GET`` routes serving ``api_path`` under a prefix, with the same number of path parameters."""
    target = normalize_route(api_path)
    found: dict[str, Route] = {}
    for route in index.routes:
        if route.method not in ("GET", "ANY"):
            continue
        norm = route.normalized
        if norm != target and norm.endswith(target) and norm.count("{}") == target.count("{}"):
            found.setdefault(norm, route)
    return list(found.values())


def fill_route(route: Route, values: list[object]) -> str | None:
    """The route path with its parameters replaced, in order, by plain values (no external navigation)."""
    params = ROUTE_PARAM_RE.findall(route.path)
    if len(params) != len(values):
        return None
    texts = []
    for value in values:
        if isinstance(value, bool) or not isinstance(value, int | str) or not PLAIN_VALUE_RE.match(str(value)):
            return None
        texts.append(str(value))
    parts = iter(texts)
    url = ROUTE_PARAM_RE.sub(lambda _m: next(parts), route.path)
    url = "/" + url.strip("/")
    return url if not url.startswith("//") else None


def ground_screenshot(
    *,
    evidence: EvidenceSet,
    index: CodeIndex | None,
    api_path: str,
    path_values: list[object],
    fields: tuple[str, str],
    operator: str,
    warnings: list[str],
) -> ScreenshotGrounding | None:
    """Ground the invariant ``fields[0] <operator> fields[1]`` of the API resource ``api_path`` on a screenshot."""
    lines = screenshot_lines(evidence)
    if not lines or index is None:
        return None
    values: dict[str, float] = {}
    cited: list[str] = []
    for name in fields:
        found = ocr_value(lines, name)
        if found is None:
            warnings.append(f"screenshot: no legible '{name}' value on the screenshot; the plan stays API only")
            return None
        values[name], obs_id = found
        cited.append(obs_id)
    compare = _OPS.get(operator)
    if compare is None or compare(values[fields[0]], values[fields[1]]):
        warnings.append(
            "screenshot: the values on the screenshot do not violate the expected invariant; the plan stays API only"
        )
        return None
    all_hooks = testid_hooks(index)
    hooks: dict[str, TestIdHook] = {}
    for name in fields:
        name_words = set(words(name))
        matching = {h.testid: h for h in all_hooks if name_words <= set(words(h.testid))}
        if len(matching) != 1:
            warnings.append(
                f"screenshot: {'no' if not matching else 'several'} data-testid hook(s) render '{name}'"
                + (f" ({', '.join(sorted(matching)[:5])})" if matching else "")
                + "; the plan stays API only"
            )
            return None
        hooks[name] = next(iter(matching.values()))
    routes = ui_routes(index, api_path)
    if len(routes) != 1:
        warnings.append(
            f"screenshot: {'no' if not routes else 'several'} page route(s) serve {api_path}; the plan stays API only"
        )
        return None
    url = fill_route(routes[0], path_values)
    if url is None:
        warnings.append(f"screenshot: the page route {routes[0].path} cannot be filled with the plan's values")
        return None
    refs = [r for r in (index.route_reference(routes[0]), *(index.anchor(h.path, h.line) for h in hooks.values())) if r]
    return ScreenshotGrounding(
        url=url,
        route=routes[0],
        hooks=hooks,
        ocr_values=values,
        evidence_ids=list(dict.fromkeys(cited)),
        code_refs=refs,
    )


__all__ = ["ScreenshotGrounding", "ground_screenshot", "screenshot_lines"]
