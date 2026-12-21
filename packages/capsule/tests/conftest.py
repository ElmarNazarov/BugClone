# SPDX-License-Identifier: Apache-2.0
from __future__ import annotations

from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import pytest

from bugclone_capsule import CapsuleInputs, build_capsule, write_bcz
from bugclone_domain.enums import CapsuleVariant, ExportGate, OracleOutcome, SourceKind, Verdict
from bugclone_domain.models.app import AppSpec, ServiceSpec
from bugclone_domain.models.capsule import CapsulePrivacy, CapsuleRuntime, CapsuleSource, CapsuleVerification
from bugclone_domain.models.oracle import OracleResult, OracleSpec

COMMIT = "0123456789abcdef0123456789abcdef01234567"

ORACLE: dict[str, Any] = {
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

LAUNCH_TEMPLATE = {
    "services": [
        {"name": "db", "role": "target_database", "image": "postgres:17.2-alpine"},
        {"name": "api", "role": "backend", "build_context_ref": ".", "internal_port": 8000, "depends_on": ["db"]},
    ],
    "runtime": {"profile": "local_trusted", "network": "isolated"},
}


def make_inputs(**overrides: Any) -> CapsuleInputs:
    oracle = OracleSpec.model_validate(ORACLE)
    results = [
        OracleResult(run_id="run-1", run_index=i, outcome=OracleOutcome.MATCHED_FAILURE, preconditions_pass=True)
        for i in (1, 2, 3)
    ]
    base: dict[str, Any] = {
        "capsule_id": "cap-0001",
        "case_id": "case-0001",
        "run_id": "run-0001",
        "created_at": datetime(2026, 12, 19, 0, 0, tzinfo=UTC),
        "title": "Overshipment: shipped exceeds ordered",
        "expected_result": "Shipping 3 more units of order 1 makes shipped (18) exceed ordered (15).",
        "variant": CapsuleVariant.SOURCE_REFERENCE,
        "verdict": Verdict.VERIFIED_REPRODUCTION,
        "source": CapsuleSource(kind=SourceKind.GIT_REVISION, commit=COMMIT),
        "runtime": CapsuleRuntime(images=["postgres:17.2-alpine"], adapter="fastapi-postgres"),
        "seed": 42,
        "verification": CapsuleVerification(matched_replays=3, total_replays=3, negative_control="PASS"),
        "privacy": CapsulePrivacy(gate=ExportGate.PASSED),
        "app_spec": AppSpec(
            source={"commit": COMMIT},
            adapter="fastapi-postgres",
            services=[ServiceSpec(name="api", role="backend", internal_port=8000)],
        ),
        "launch_template": LAUNCH_TEMPLATE,
        "schema_sql": "CREATE TABLE orders (id int primary key, ordered int, shipped int);\n",
        "fixture_sql": "INSERT INTO orders VALUES (1, 15, 15);\n",
        "dataset_spec": {"seed": 42, "tables": ["orders"]},
        "oracle": oracle,
        "test_api_py": "def test_overshipment():\n    assert True\n",
        "test_ui_spec_ts": "test('ui', async () => {});\n",
        "negative_control_fixture_sql": "INSERT INTO orders VALUES (1, 15, 0);\n",
        "normalized_reference": {"signature_id": "sha256:abc", "kind": "invariant_violation"},
        "replay_results": results,
        "sanitized_screenshots": {"order-1.png": b"\x89PNG\r\n\x1a\nfake"},
        "reproduction_report": {"verdict": "VERIFIED_REPRODUCTION", "summary": "3/3 matched"},
        "privacy_report": {"gate": "PASSED", "scope": "listed-export-files", "findings": []},
        "limitations": ["Demo application only."],
    }
    base.update(overrides)
    return CapsuleInputs.model_validate(base)


@pytest.fixture
def make_capsule_inputs() -> Any:
    return make_inputs


@pytest.fixture
def inputs() -> CapsuleInputs:
    return make_inputs()


@pytest.fixture
def capsule_dir(tmp_path: Path, inputs: CapsuleInputs) -> Path:
    out = tmp_path / "capsule"
    build_capsule(out_dir=out, inputs=inputs)
    return out


@pytest.fixture
def capsule_bcz(tmp_path: Path, capsule_dir: Path) -> Path:
    out = tmp_path / "demo.bcz"
    write_bcz(capsule_dir, out)
    return out
