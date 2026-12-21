# SPDX-License-Identifier: Apache-2.0
"""The pure-Python reference agrees with the recorded Rust golden responses (no binary needed)."""

from __future__ import annotations

import json
from collections import Counter
from pathlib import Path
from typing import Any

import pytest

from bugclone_domain.canonical import content_hash
from bugclone_domain.models.dataset import DatasetSchema, Fixture, RowRef
from bugclone_engine import golden, reference


def _by_id(requests: list[dict[str, Any]], request_id: str) -> dict[str, Any]:
    return next(r for r in requests if r["request_id"] == request_id)


def _structural(violations: list[dict[str, Any]]) -> Counter[str]:
    return Counter(
        json.dumps([v["kind"], v["table"], v["row_key"], v["constraint"]], sort_keys=True)
        for v in violations
        if v["kind"] not in {"check_failed", "unsupported_constraint"}
    )


@pytest.mark.req("FR-28", "T-07")
@pytest.mark.parametrize("request_id", ["scc-shop", "scc-cycles"])
def test_scc_matches_rust(
    request_id: str, golden_requests: list[dict[str, Any]], golden_responses: dict[str, dict[str, Any]]
) -> None:
    req = _by_id(golden_requests, request_id)
    assert reference.scc_dict(req["input"]["schema"]) == golden_responses[request_id]["result"]


@pytest.mark.req("FR-28", "T-07")
@pytest.mark.parametrize("request_id", ["validate-ok", "validate-broken", "validate-cycles"])
def test_structural_validation_matches_rust(
    request_id: str, golden_requests: list[dict[str, Any]], golden_responses: dict[str, dict[str, Any]]
) -> None:
    req = _by_id(golden_requests, request_id)["input"]
    rust = golden_responses[request_id]["result"]
    py = reference.validate_dict(req["schema"], req["fixture"])
    assert _structural(py["violations"]) == _structural(rust["violations"])
    assert py["load_order"] == rust["load_order"]
    assert py["deferred_groups"] == rust["deferred_groups"]


@pytest.mark.req("FR-28", "T-07")
def test_broken_fixture_reports_every_structural_defect(
    golden_requests: list[dict[str, Any]], golden_responses: dict[str, dict[str, Any]]
) -> None:
    kinds = {v["kind"] for v in golden_responses["validate-broken"]["result"]["violations"]}
    assert {
        "unknown_table",
        "unknown_column",
        "pk_null",
        "pk_duplicate",
        "unique_violation",
        "type_mismatch",
        "fk_orphan",
        "unsupported_cycle",
        "check_failed",
    } <= kinds
    assert golden_responses["validate-broken"]["result"]["valid"] is False


@pytest.mark.req("FR-28", "T-08")
@pytest.mark.parametrize("request_id", ["closure-parents", "closure-children"])
def test_closure_matches_rust(
    request_id: str, golden_requests: list[dict[str, Any]], golden_responses: dict[str, dict[str, Any]]
) -> None:
    req = _by_id(golden_requests, request_id)["input"]
    py = reference.closure_dict(req["schema"], req["fixture"], req["roots"], req.get("include_children_via", []))
    assert py == golden_responses[request_id]["result"]


@pytest.mark.req("FR-29", "T-08")
def test_first_reduce_candidate_matches_rust(
    golden_requests: list[dict[str, Any]], golden_responses: dict[str, dict[str, Any]]
) -> None:
    req = _by_id(golden_requests, "reduce-first")["input"]
    py = reference.reduce_first_candidate_dict(req["schema"], req["reference_fixture"], req["roots"])
    assert py is not None
    candidate = golden_responses["reduce-first"]["result"]["candidate"]
    assert py == candidate["fixture"]
    assert reference.fixture_hash(py) == (candidate["candidate_hash"], candidate["bytes"])
    step = reference.reduce_first_step_dict(req["schema"], req["reference_fixture"], req["roots"])
    assert step["candidate"] == candidate
    assert step["best"] == golden_responses["reduce-first"]["result"]["best"]


@pytest.mark.req("FR-32", "T-09")
def test_fixture_hash_equals_domain_content_hash(golden_path: Path) -> None:
    cases = json.loads((golden_path / "hashes.json").read_text(encoding="utf-8"))
    for case in cases:
        fx = Fixture.model_validate(case["fixture"])
        assert reference.fixture_hash(fx) == (case["hash"], case["bytes"])
        assert reference.fixture_hash(case["fixture"]) == (case["hash"], case["bytes"])
        assert content_hash(fx) == case["hash"]


@pytest.mark.req("FR-28")
def test_typed_wrappers_return_domain_models() -> None:
    schema = DatasetSchema.model_validate(golden.SHOP_SCHEMA)
    fixture = Fixture.model_validate(golden.SHOP_FIXTURE)
    assert reference.validate(schema, fixture).valid is True
    scc = reference.scc(schema)
    assert [c.tables for c in scc.cycles] == [["public.categories"]]
    closure = reference.closure(schema, fixture, [RowRef(table="public.orders", key=[11])])
    assert closure.row_count == 2
    first = reference.reduce_first_candidate(schema, fixture, [RowRef(table="public.customers", key=[3])])
    assert first is not None and first.tables == {
        "public.customers": [golden.SHOP_FIXTURE["tables"]["public.customers"][2]]
    }


@pytest.mark.req("FR-28", "T-07")
def test_reference_rejects_inconsistent_schemas() -> None:
    bad = {"tables": [{"name": "t", "columns": [{"name": "id", "type": {"kind": "integer"}}], "primary_key": ["nope"]}]}
    with pytest.raises(reference.ReferenceSchemaError):
        reference.scc_dict(bad)
    with pytest.raises(ValueError, match="matches no fixture row"):
        reference.closure_dict(golden.SHOP_SCHEMA, golden.SHOP_FIXTURE, [{"table": "public.orders", "key": [404]}])


@pytest.mark.req("FR-28", "T-07")
def test_reference_scc_is_independent_of_declaration_order() -> None:
    schema = golden.CYCLE_SCHEMA
    reversed_schema = {"tables": list(reversed(schema["tables"]))}
    assert reference.scc_dict(schema)["components"] == reference.scc_dict(reversed_schema)["components"]
