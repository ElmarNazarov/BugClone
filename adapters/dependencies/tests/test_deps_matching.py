# SPDX-License-Identifier: Apache-2.0
from __future__ import annotations

from datetime import UTC, datetime

import pytest

from bugclone_dependencies.matching import (
    MatcherError,
    PathPattern,
    body_failures,
    jsonpath_get,
    match_value,
    subset_match,
    validate_body_matcher,
    validate_value_matcher,
)
from bugclone_dependencies.templating import TemplateContext, TemplateError, render, validate_template


@pytest.mark.req("FP-10", "FT-08")
def test_path_patterns_capture_params_and_wildcards() -> None:
    p = PathPattern.compile("/orders/{order_id}/items/*")
    assert p.match("/orders/42/items/7") == {"order_id": "42"}
    assert p.match("/orders/42/items") is None
    assert p.match("/orders/42/items/7/extra") is None
    rest = PathPattern.compile("/files/**")
    assert rest.match("/files/a/b/c") == {"**": "a/b/c"}
    assert PathPattern.compile("/").match("/") == {}


@pytest.mark.req("FP-10")
@pytest.mark.parametrize("bad", ["orders", "/a/**/b", "/a?b=1", "/a/{bad-name}", "/a/{x"])
def test_invalid_path_patterns_rejected(bad: str) -> None:
    with pytest.raises(MatcherError):
        PathPattern.compile(bad)


@pytest.mark.req("FP-10", "FT-08")
def test_value_operators() -> None:
    assert match_value("abc", {"contains": "b"})
    assert match_value(5, {"gt": 3}) and not match_value(5, {"lt": 3})
    assert match_value("7", {"ge": 7})
    assert match_value("X-12", {"matches": r"X-\d+"})
    assert not match_value("X-12a", {"matches": r"X-\d+"})
    assert match_value("a", {"one_of": ["a", "b"]})
    assert match_value(None, {"exists": False}, present=False)
    assert match_value(None, {"absent": True}, present=False)
    assert not match_value(None, "x", present=False)
    assert match_value("3", 3, stringly=True)
    assert match_value(True, True) and not match_value(1, True)
    assert match_value([1, 2], {"contains": 2})
    assert match_value({"a": 1}, {"not_equals": {"a": 2}})


@pytest.mark.req("FP-10")
def test_invalid_value_matchers_rejected() -> None:
    with pytest.raises(MatcherError):
        validate_value_matcher({"matches": "(" * 2})
    with pytest.raises(MatcherError):
        validate_value_matcher({"matches": "a" * 500})
    with pytest.raises(MatcherError):
        validate_value_matcher({"gt": "ten"})
    with pytest.raises(MatcherError):
        validate_body_matcher({"$.a": 1, "plain": 2})
    with pytest.raises(MatcherError):
        validate_body_matcher({"$..a": 1})


@pytest.mark.req("FP-10", "FT-08")
def test_body_matchers_jsonpath_and_subset() -> None:
    body = {"order": {"id": 7, "items": [{"sku": "A", "qty": 3}]}, "note": None}
    assert jsonpath_get(body, "$.order.items[0].qty") == 3
    assert jsonpath_get(body, "$.order.missing", default="d") == "d"
    assert body_failures(body, {"$.order.items[0].qty": {"ge": 3}, "$.order.id": 7}) == []
    assert body_failures(body, {"$.order.items[0].qty": 4}) == ["body:$.order.items[0].qty"]
    assert body_failures(body, {"$.order.ghost": {"exists": False}}) == []
    assert subset_match(body, {"order": {"items": [{"sku": "A"}]}})
    assert not subset_match(body, {"order": {"items": [{"sku": "B"}]}})
    assert body_failures(body, {"order": {"id": 8}}) == ["body:subset"]


@pytest.mark.req("FP-10")
def test_templates_render_typed_values_and_reject_unknown_expressions() -> None:
    ctx = TemplateContext(
        method="POST",
        path="/charges/9",
        path_params={"id": "9"},
        query={"mode": "fast"},
        headers={"x-trace": "t1"},
        body={"amount": 30, "items": [{"qty": 2}]},
        states={"default": "started"},
        scenario="default",
        hits=2,
        seq=5,
        now=datetime(2025, 1, 1, tzinfo=UTC),
        seed=1,
    )
    out = render(
        {
            "id": "ch_{{ request.path_params.id }}",
            "amount": "{{request.body.amount}}",
            "qty": "{{ request.body.items[0].qty }}",
            "state": "{{state}}",
            "at": "{{now}}",
            "trace": "{{request.headers.X-Trace}}",
            "hits": "{{hits}}",
        },
        ctx,
    )
    assert out == {
        "id": "ch_9",
        "amount": 30,
        "qty": 2,
        "state": "started",
        "at": "2025-01-01T00:00:00Z",
        "trace": "t1",
        "hits": 2,
    }
    assert render("{{uuid}}", ctx) == render("{{uuid}}", ctx)
    with pytest.raises(TemplateError):
        validate_template({"x": "{{ __import__('os') }}"})
    with pytest.raises(TemplateError):
        validate_template("{{request.secret}}")
