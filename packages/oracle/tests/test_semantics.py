# SPDX-License-Identifier: Apache-2.0
"""Shared check semantics: JSONPath subset, comparison, regex safety, normalization (FR-21, FR-22)."""

from __future__ import annotations

from typing import Any

import pytest
from hypothesis import given, settings
from hypothesis import strategies as st

from bugclone_domain.models.oracle import validate_jsonpath
from bugclone_oracle import JsonPathError, JsonPathNotFound, jsonpath_find, jsonpath_get
from bugclone_oracle.semantics import (
    DYNAMIC_PLACEHOLDER,
    NotComparable,
    bounded,
    canonical,
    compare_values,
    describe_check,
    mask_text,
    mask_value,
    regex_rejection_reason,
    values_equal,
)

DOC: dict[str, Any] = {
    "id": 7,
    "items": [{"qty": 2, "sku": "A"}, {"qty": 0, "sku": "B"}],
    "meta": {"total-price": 12.5, "_tag": None},
    "flag": False,
}


@pytest.mark.req("FR-21")
@pytest.mark.parametrize(
    ("path", "expected"),
    [
        ("$", DOC),
        ("$.id", 7),
        ("$.items[0].qty", 2),
        ("$.items[1].sku", "B"),
        ("$.meta.total-price", 12.5),
        ("$.meta._tag", None),
        ("$.flag", False),
    ],
)
def test_jsonpath_get_supported_subset(path: str, expected: Any) -> None:
    assert jsonpath_get(DOC, path) == expected
    assert jsonpath_find(DOC, path) == (True, expected)


@pytest.mark.req("FR-21")
@pytest.mark.parametrize("path", ["$.missing", "$.items[2]", "$.items[0].qty.deeper", "$.id[0]", "$[0]", "$.meta.x"])
def test_jsonpath_missing_is_not_found(path: str) -> None:
    assert jsonpath_find(DOC, path) == (False, None)
    with pytest.raises(JsonPathNotFound):
        jsonpath_get(DOC, path)


@pytest.mark.req("FR-21")
@pytest.mark.parametrize(
    "path",
    ["", "id", "$.", "$..id", "$.items[*]", "$['id']", "$.items[-1]", "$.1abc", "@.id", "$.a b", "$.items[0", " $"],
)
def test_jsonpath_rejects_unsupported_syntax(path: str) -> None:
    with pytest.raises(JsonPathError):
        jsonpath_get(DOC, path)
    with pytest.raises(ValueError):
        validate_jsonpath(path)


@pytest.mark.req("FR-21")
def test_jsonpath_does_not_treat_strings_as_sequences() -> None:
    assert jsonpath_find({"s": "abc"}, "$.s[0]") == (False, None)
    assert jsonpath_find([[1, 2]], "$[0][1]") == (True, 2)
    assert jsonpath_find({"a": 1}, "$[99999999999999999999999]") == (False, None)


_PATH_ALPHABET = st.sampled_from(list("$.[]0123456789_-aZ ٣\n*'@"))


@pytest.mark.req("FR-21")
@settings(max_examples=400, deadline=None)
@given(st.text(_PATH_ALPHABET, max_size=16))
def test_jsonpath_accepts_exactly_the_domain_subset(path: str) -> None:
    try:
        validate_jsonpath(path)
        domain_ok = True
    except ValueError:
        domain_ok = False
    try:
        jsonpath_find(DOC, path)
        ours_ok = True
    except JsonPathError:
        ours_ok = False
    assert ours_ok == domain_ok


@pytest.mark.req("FR-21")
@pytest.mark.parametrize(
    ("op", "left", "right", "result"),
    [
        ("eq", 1, 1.0, True),
        ("eq", "1", 1, True),
        ("eq", "1", "1.0", False),
        ("eq", True, 1, False),
        ("eq", None, None, True),
        ("eq", {"a": [1, 2]}, {"a": [1.0, 2]}, True),
        ("ne", {"a": 1}, {"a": 1, "b": 2}, True),
        ("lt", -80, 0, True),
        ("ge", -80, 0, False),
        ("ge", "10.50", 10.5, True),
        ("gt", "2026-01-02T00:00:00Z", "2026-01-01T23:59:59+00:00", True),
        ("lt", "apple", "banana", True),
        ("contains", "hello world", "world", True),
        ("contains", [1, 2, 3], 2.0, True),
        ("not_contains", ["a"], "b", True),
        ("contains", {"k": 1}, "k", True),
        ("matches", "ORD-123", r"^ORD-[0-9]+$", True),
        ("matches", 42, r"^4", True),
    ],
)
def test_compare_values(op: str, left: Any, right: Any, result: bool) -> None:
    assert compare_values(op, left, right) is result


@pytest.mark.req("FR-21")
@pytest.mark.parametrize(
    ("op", "left", "right"),
    [
        ("lt", {"a": 1}, 1),
        ("ge", None, 0),
        ("contains", 5, 1),
        ("contains", "abc", 1),
        ("matches", None, "x"),
        ("matches", "x", 1),
        ("matches", "aaaa", "(a+)+$"),
        ("between", 1, 2),
    ],
)
def test_compare_values_not_comparable(op: str, left: Any, right: Any) -> None:
    with pytest.raises(NotComparable):
        compare_values(op, left, right)


@pytest.mark.req("FR-21", "NFR-22")
@pytest.mark.parametrize(
    ("pattern", "safe"),
    [
        (r"^[0-9]+\.[0-9]{2}$", True),
        (r"(?:foo)+bar", True),
        (r"(ab)+", True),
        (r"(?i)total", True),
        (r"[(a+)+]", True),
        (r"(a+)+$", False),
        (r"(a|ab)*c", False),
        (r"(x{2,})*", False),
        (r"((a)*)+", False),
        (r"(a)\1", False),
        (r"(?P<x>a)(?P=x)", False),
        ("a" * 201, False),
        (r"(unclosed", False),
    ],
)
def test_regex_safety(pattern: str, safe: bool) -> None:
    assert (regex_rejection_reason(pattern) is None) is safe


@pytest.mark.req("FR-22")
def test_mask_text_and_value() -> None:
    applied: set[str] = set()
    text = "order 7c0e9a2e-1d2b-4e8a-9b55-3c1c1f0e2a11 at 2026-01-01T12:00:00.123Z trace deadbeefcafebabe0123"
    masked = mask_text(text, ("uuid", "timestamp", "hex_id"), applied)
    assert masked == "order <uuid> at <timestamp> trace <hex_id>"
    assert applied == {"pattern:uuid", "pattern:timestamp", "pattern:hex_id"}
    assert mask_text("2026-01-01 only a date", ("timestamp",), set()) == "2026-01-01 only a date"

    applied = set()
    value = {"id": 41, "order_id": "42", "customerId": 3, "total": -80, "items": [{"id": 1, "note": "x"}]}
    out = mask_value(value, ("integer_id",), ("$.total", "$.items[0].note", "$.nope"), applied)
    assert out == {
        "id": "<integer_id>",
        "order_id": "<integer_id>",
        "customerId": "<integer_id>",
        "total": DYNAMIC_PLACEHOLDER,
        "items": [{"id": "<integer_id>", "note": DYNAMIC_PLACEHOLDER}],
    }
    assert value["total"] == -80, "mask_value must not mutate its input"
    assert applied == {"pattern:integer_id", "dynamic_field:$.total", "dynamic_field:$.items[0].note"}
    assert mask_value(5, (), ("$",), set()) == DYNAMIC_PLACEHOLDER


@pytest.mark.req("FR-22", "NFR-20")
def test_bounded_and_canonical_are_deterministic() -> None:
    big = {"b": "x" * 1000, "a": list(range(100)), "nested": {"l1": {"l2": {"l3": {"l4": {"l5": {"l6": {"l7": 1}}}}}}}}
    reduced = bounded(big)
    assert len(reduced["b"]) < 300
    assert len(reduced["a"]) <= 21
    assert canonical(reduced) == canonical(bounded(dict(reversed(list(big.items())))))
    assert canonical({"b": 1, "a": [True, None]}) == '{"a":[true,null],"b":1}'


@pytest.mark.req("FR-21")
@pytest.mark.parametrize(
    ("check", "text"),
    [
        ({"kind": "http_status", "request": "r"}, "status(r) is 2xx"),
        ({"kind": "http_status", "request": "r", "equals": 200}, "status(r) == 200"),
        ({"kind": "json_field", "request": "r", "path": "$.a", "exists": True}, "json(r)$.a exists"),
        ({"kind": "sql_value", "observation": "o", "path": "$[0]", "operator": "eq", "value": 0}, "sql(o)$[0] eq 0"),
        ({"kind": "command_exit", "command": "c", "equals": 0}, "exit(c) == 0"),
    ],
)
def test_describe_check(check: dict[str, Any], text: str) -> None:
    assert describe_check(check) == text


@pytest.mark.req("FR-21")
@settings(max_examples=200, deadline=None)
@given(
    st.recursive(
        st.none() | st.booleans() | st.integers() | st.text(max_size=5),
        lambda children: st.lists(children, max_size=3) | st.dictionaries(st.text(max_size=3), children, max_size=3),
        max_leaves=10,
    )
)
def test_values_equal_is_reflexive_and_eq_ne_are_complementary(value: Any) -> None:
    assert values_equal(value, value)
    assert compare_values("eq", value, value) is not compare_values("ne", value, value)
