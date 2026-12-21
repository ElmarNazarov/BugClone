# SPDX-License-Identifier: Apache-2.0
from __future__ import annotations

import pytest
from pydantic import ValidationError

from bugclone_domain.canonical import canonical_json, content_hash
from bugclone_domain.enums import CapsuleVariant, RunStatus, Verdict
from bugclone_domain.errors import InvalidStateTransition
from bugclone_domain.ids import is_uuid, new_id
from bugclone_domain.models.app import AppSpec, ServiceSpec
from bugclone_domain.models.approvals import ApprovalScope
from bugclone_domain.models.capsule import CapsuleFile
from bugclone_domain.models.case import CaseSpec
from bugclone_domain.models.dataset import DatasetSchema, Fixture, ScopedPredicate
from bugclone_domain.models.engine import GraphValidateInput
from bugclone_domain.models.oracle import CompareCheck, HttpRequestSpec, OracleSpec, UiStep
from bugclone_domain.state import check_run_transition, is_run_terminal, walk

OVERSHIP_ORACLE = {
    "oracle_id": "overshipment",
    "requests": {
        "get_order": {"method": "GET", "path": "/orders/{order_id}", "operation_id": "get_order"},
        "ship_order": {
            "method": "POST",
            "path": "/orders/{order_id}/ship",
            "operation_id": "ship_order",
            "body": {"quantity": 3},
        },
    },
    "variables": {"order_id": 1},
    "preconditions": [{"kind": "http_status", "request": "get_order", "equals": 200}],
    "actions": [{"kind": "http", "request": "ship_order"}],
    "expected": [
        {
            "kind": "compare",
            "id": "rule-1",
            "left": "response.get_order.shipped",
            "operator": "le",
            "right": "response.get_order.ordered",
        }
    ],
    "reference_failure": {
        "category": "invariant_violation",
        "predicate": "shipped > ordered",
        "stable_markers": ["order_shipment_total"],
        "operation_id": "ship_order",
    },
    "negative_control": {"fixture_ref": "generated:negative"},
}


@pytest.mark.req("FR-21", "SDD-04")
def test_oracle_spec_parses_shorthand_value_refs() -> None:
    spec = OracleSpec.model_validate(OVERSHIP_ORACLE)
    check = spec.expected[0]
    assert isinstance(check, CompareCheck)
    assert check.left.source == "response" and check.left.ref == "get_order" and check.left.path == "$.shipped"
    assert spec.repetitions == 3
    assert spec.spec_hash().startswith("sha256:")


@pytest.mark.req("FR-19", "TH-04")
def test_oracle_rejects_external_urls_and_credential_headers() -> None:
    with pytest.raises(ValidationError):
        HttpRequestSpec(path="https://evil.example/steal")
    with pytest.raises(ValidationError):
        HttpRequestSpec(path="/ok", headers={"Authorization": "Bearer x"})
    with pytest.raises(ValidationError):
        UiStep(action="goto", url="//evil.example")


@pytest.mark.req("FR-21")
def test_unknown_fields_rejected_in_execution_spec() -> None:
    bad = dict(OVERSHIP_ORACLE, shell="rm -rf /")
    with pytest.raises(ValidationError):
        OracleSpec.model_validate(bad)


def test_case_spec_defaults_are_private_and_synthetic() -> None:
    case = CaseSpec(case_id=new_id(), project_id=new_id(), title="Overshipment")
    assert case.external_provider_allowed is False
    assert case.data_mode.value == "synthetic_only"
    assert case.budgets.max_candidates == 100


@pytest.mark.req("FR-39", "T-22")
def test_run_state_machine_terminal_is_immutable() -> None:
    final = walk(
        [
            RunStatus.QUEUED,
            RunStatus.INGESTING,
            RunStatus.PLANNING,
            RunStatus.PROVISIONING,
            RunStatus.BASELINE,
            RunStatus.SEARCHING,
            RunStatus.VERIFYING,
            RunStatus.PACKAGING,
            RunStatus.COMPLETED,
        ]
    )
    assert is_run_terminal(final)
    with pytest.raises(InvalidStateTransition):
        check_run_transition(RunStatus.COMPLETED, RunStatus.QUEUED)
    with pytest.raises(InvalidStateTransition):
        check_run_transition(RunStatus.QUEUED, RunStatus.PACKAGING)
    assert check_run_transition(RunStatus.SEARCHING, RunStatus.CANCELLING) == RunStatus.CANCELLING
    assert check_run_transition(RunStatus.CANCELLING, RunStatus.CANCELLED) == RunStatus.CANCELLED


@pytest.mark.req("TH-11", "T-29")
def test_approval_scope_hash_changes_with_spec() -> None:
    a = ApprovalScope(approval_type="LAUNCH_PLAN", project_id="p", spec_hash="sha256:aa", action="launch_run")
    b = a.model_copy(update={"spec_hash": "sha256:bb"})
    assert a.scope_hash() != b.scope_hash()
    assert a.scope_hash() == ApprovalScope.model_validate(a.model_dump()).scope_hash()


def test_canonical_json_is_order_independent() -> None:
    assert canonical_json({"b": 1, "a": [1, {"d": 2, "c": "é"}]}) == '{"a":[1,{"c":"é","d":2}],"b":1}'
    assert content_hash({"x": 1}) == content_hash({"x": 1})


def test_uuid7_ids_are_time_ordered() -> None:
    ids = [new_id() for _ in range(200)]
    assert all(is_uuid(i) for i in ids)
    assert ids == sorted(ids)
    assert len(set(ids)) == len(ids)


@pytest.mark.req("TH-06", "T-16")
def test_capsule_file_paths_must_be_safe() -> None:
    for bad in ["../x", "/etc/passwd", "a/../../b", "C:/x", "a\\b"]:
        with pytest.raises(ValidationError):
            CapsuleFile(path=bad, sha256="0" * 64, bytes=1)
    assert CapsuleFile(path="fixtures/synthetic-data.sql", sha256="0" * 64, bytes=1).path


def test_fixture_rejects_floats() -> None:
    with pytest.raises(ValidationError):
        Fixture(tables={"public.t": [{"x": 1.5}]})
    assert Fixture(tables={"public.t": [{"x": "1.5"}]}).row_count() == 1


def test_scoped_predicate_and_engine_input_roundtrip() -> None:
    schema = DatasetSchema.model_validate(
        {
            "tables": [
                {
                    "name": "public.orders",
                    "primary_key": ["id"],
                    "columns": [
                        {"name": "id", "type": {"kind": "integer"}, "nullable": False},
                        {"name": "quantity", "type": {"kind": "integer"}, "nullable": False},
                    ],
                },
                {
                    "name": "public.shipments",
                    "primary_key": ["id"],
                    "columns": [
                        {"name": "id", "type": {"kind": "integer"}, "nullable": False},
                        {"name": "order_id", "type": {"kind": "integer"}, "nullable": False},
                        {"name": "qty", "type": {"kind": "integer"}, "nullable": False},
                    ],
                    "foreign_keys": [
                        {
                            "name": "shipments_order_id_fkey",
                            "columns": ["order_id"],
                            "ref_table": "public.orders",
                            "ref_columns": ["id"],
                        }
                    ],
                },
            ]
        }
    )
    pred = ScopedPredicate.model_validate(
        {
            "id": "overship",
            "scope_table": "public.orders",
            "quantifier": "exists",
            "predicate": {
                "kind": "cmp",
                "left": {
                    "kind": "agg",
                    "fn": "sum",
                    "table": "public.shipments",
                    "column": "qty",
                    "via_fk": "shipments_order_id_fkey",
                },
                "op": "gt",
                "right": {"kind": "col", "table": "public.orders", "column": "quantity"},
            },
        }
    )
    assert pred.predicate.kind == "cmp"
    inp = GraphValidateInput.model_validate({"schema": schema.model_dump(mode="json"), "fixture": {"tables": {}}})
    dumped = inp.model_dump(mode="json", by_alias=True)
    assert "schema" in dumped and "db_schema" not in dumped


def test_app_spec_rejects_bad_service_names_and_env_keys() -> None:
    with pytest.raises(ValidationError):
        ServiceSpec(name="Bad Name", role="backend")
    with pytest.raises(ValidationError):
        ServiceSpec(name="api", role="backend", env_keys=["lower-case"])
    spec = AppSpec(
        source={"commit": "abcdef1"},
        adapter="fastapi-postgres",
        services=[ServiceSpec(name="api", role="backend", internal_port=8000)],
    )
    assert spec.runtime.network == "isolated"


def test_enums_are_stable_strings() -> None:
    assert Verdict.VERIFIED_REPRODUCTION.value == "VERIFIED_REPRODUCTION"
    assert CapsuleVariant.SOURCE_REFERENCE == "SOURCE_REFERENCE"


@pytest.mark.req("FR-21", "SDD-04")
@pytest.mark.parametrize("oracle", ["demo-order-system/oracle.yaml", "warehouse-crm/oracle.yaml"])
def test_published_oracle_schema_accepts_the_authored_shorthand(oracle: str) -> None:
    """GAP-01: the YAML oracles use ``left: response.<id>.<path>``; the published schema must accept them as written."""
    import json
    from pathlib import Path

    import jsonschema
    import yaml

    root = Path(__file__).resolve().parents[3]
    raw = yaml.safe_load((root / "examples" / oracle).read_text(encoding="utf-8"))
    schema = json.loads((root / "schemas" / "oracle.v1.json").read_text(encoding="utf-8"))
    jsonschema.Draft202012Validator(schema).validate(raw)
    assert OracleSpec.model_validate(raw).expected
