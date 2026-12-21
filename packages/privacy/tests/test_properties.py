# SPDX-License-Identifier: Apache-2.0
"""Property tests: redacted output never contains the planted secret, canary or sensitive value."""

from __future__ import annotations

import base64
import io
import json
import logging
import re
import string

import pytest
from hypothesis import HealthCheck, given, settings
from hypothesis import strategies as st

from bugclone_privacy import RedactingLogFilter, scan_json, scan_text
from bugclone_privacy.validators import luhn_valid

PLACEHOLDER = re.compile(r"\[REDACTED:[a-z0-9_]+\]")
SETTINGS = settings(max_examples=150, deadline=None, database=None, suppress_health_check=[HealthCheck.too_slow])

ALNUM = string.ascii_letters + string.digits
HEX = "0123456789abcdef"

filler = st.text(
    alphabet=st.characters(codec="utf-8", exclude_categories=("Cs", "Cc"), exclude_characters="\x00"),
    max_size=80,
)
separator = st.sampled_from([" ", "\n", "\t", " | ", " ; ", ", ", " (", ") ", "\n\n"])


def _visible(redacted: str) -> str:
    """Placeholders become an opaque marker so text on both sides cannot join into the secret."""
    return PLACEHOLDER.sub("\x00", redacted)


canaries = st.text(alphabet=HEX, min_size=16, max_size=40).map(lambda h: f"bcx_canary_{h}")


def _visa(digits: str) -> str:
    body = "4" + digits
    for check in "0123456789":
        if luhn_valid(body + check):
            return body + check
    raise AssertionError("unreachable")


secrets_st = st.one_of(
    canaries,
    st.text(alphabet=string.ascii_uppercase + string.digits, min_size=16, max_size=16).map(lambda s: "AKIA" + s),
    st.text(alphabet=ALNUM, min_size=36, max_size=40).map(lambda s: "ghp_" + s),
    st.text(alphabet=ALNUM + "_-", min_size=20, max_size=30).map(lambda s: "glpat-" + s),
    st.text(alphabet=ALNUM, min_size=12, max_size=30).map(lambda s: "xoxb-" + s),
    st.tuples(
        st.text(alphabet=ALNUM + "_-", min_size=8, max_size=30),
        st.text(alphabet=ALNUM + "_-", min_size=8, max_size=30),
        st.text(alphabet=ALNUM + "_-", min_size=8, max_size=30),
    ).map(lambda t: f"eyJ{t[0]}.eyJ{t[1]}.{t[2]}"),
    st.tuples(
        st.text(alphabet=string.ascii_lowercase + string.digits, min_size=10, max_size=20),
        st.text(alphabet=string.ascii_lowercase, min_size=4, max_size=10),
        st.sampled_from(["io", "com", "net", "de", "co.uk"]),
    ).map(lambda t: f"{t[0]}@{t[1]}mail.{t[2]}"),
    st.text(alphabet=string.digits, min_size=14, max_size=14).map(_visa),
)


@pytest.mark.req("T-10", "NFR-24", "TH-05")
@SETTINGS
@given(before=filler, sep1=separator, secret=secrets_st, sep2=separator, after=filler)
def test_planted_secret_never_survives_redaction(before: str, sep1: str, secret: str, sep2: str, after: str) -> None:
    result = scan_text(before + sep1 + secret + sep2 + after)
    assert secret not in _visible(result.redacted)
    assert result.findings


@pytest.mark.req("T-10", "TH-05")
@SETTINGS
@given(before=filler, canary=canaries, after=filler)
def test_canary_glued_to_arbitrary_text_is_removed(before: str, canary: str, after: str) -> None:
    result = scan_text(before + canary + after)
    assert canary not in _visible(result.redacted)
    assert result.blocked


secret_values = st.text(alphabet=ALNUM + " -_.", min_size=6, max_size=24).filter(
    lambda v: v.strip() and v.lower() not in "[redacted:sensitive_value]"
)


@pytest.mark.req("T-10", "FR-05")
@SETTINGS
@given(before=filler, value=secret_values, after=filler)
def test_sensitive_value_exact_match_is_removed(before: str, value: str, after: str) -> None:
    result = scan_text(before + value + after, sensitive_values=[value])
    assert value.lower() not in _visible(result.redacted).lower()


json_keys = st.text(alphabet=string.ascii_letters + "_", min_size=1, max_size=10)
json_leaves = st.one_of(st.none(), st.booleans(), st.integers(), st.text(max_size=20))


@pytest.mark.req("T-10", "TH-05")
@SETTINGS
@given(
    tree=st.recursive(
        json_leaves,
        lambda children: st.one_of(st.lists(children, max_size=4), st.dictionaries(json_keys, children, max_size=4)),
        max_leaves=20,
    ),
    canary=canaries,
    path_choice=st.integers(min_value=0, max_value=3),
)
def test_canary_anywhere_in_nested_json_is_removed(tree: object, canary: str, path_choice: int) -> None:
    containers = [
        {"data": tree, "secret_here": f"value {canary} tail"},
        [tree, {"nested": [canary]}],
        {"embedded": json.dumps({"x": [tree, canary]})},
        {"blob": base64.b64encode(f"token: {canary}".encode()).decode(), "other": tree},
    ]
    result = scan_json(containers[path_choice])
    assert canary not in json.dumps(result.redacted, ensure_ascii=False)
    assert result.blocked


@pytest.mark.req("TH-13", "T-10")
@SETTINGS
@given(message=filler, canary=canaries)
def test_log_filter_output_never_contains_canary(message: str, canary: str) -> None:
    stream = io.StringIO()
    handler = logging.StreamHandler(stream)
    handler.addFilter(RedactingLogFilter())
    logger = logging.getLogger("bctest.property")
    logger.handlers = [handler]
    logger.propagate = False
    logger.warning("%s %s", message, canary)
    assert canary not in stream.getvalue()
