# SPDX-License-Identifier: Apache-2.0
"""Fields added in 0.9 are additive on the wire (SDD-04, NFR-21).

Documents written before a field existed must keep their exact JSON form, so content hashes stay
stable and strict consumers that predate the field (Rust ``deny_unknown_fields``, strict TS mirrors)
keep accepting them. The recorded hashes below were computed with the 0.9.0 models before the
additions; they must never change.
"""

from __future__ import annotations

from datetime import UTC, datetime
from typing import Any

import pytest

from bugclone_domain.canonical import content_hash
from bugclone_domain.models.app import AppSpec, LaunchManifest, RuntimeSpec, ServiceSpec
from bugclone_domain.models.dataset import CheckConstraint, DatasetSchema, ForeignKey
from bugclone_domain.models.evidence import CaptureEvent, EvidenceBundle
from bugclone_domain.models.oracle import ExecutionReceipt, Selector, UiObservation
from bugclone_domain.models.policy import ProjectPolicy, UploadLimits

TS = datetime(2026, 12, 20, tzinfo=UTC)


def _schema() -> DatasetSchema:
    return DatasetSchema.model_validate(
        {
            "tables": [
                {
                    "name": "public.orders",
                    "primary_key": ["id"],
                    "columns": [
                        {
                            "name": "id",
                            "type": {"kind": "integer"},
                            "nullable": False,
                            "default": "identity",
                            "default_literal": {"identity": "by_default", "sequence": "public.orders_id_seq"},
                        },
                        {"name": "quantity", "type": {"kind": "integer"}, "nullable": False},
                    ],
                    "checks": [{"name": "orders_quantity_check", "expression": "quantity > 0"}],
                },
                {
                    "name": "public.shipments",
                    "primary_key": ["id"],
                    "columns": [
                        {"name": "id", "type": {"kind": "integer"}, "nullable": False},
                        {"name": "order_id", "type": {"kind": "integer"}, "nullable": False},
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


def _app() -> AppSpec:
    return AppSpec(
        source={"commit": "abcdef1"},
        adapter="fastapi-postgres",
        services=[
            ServiceSpec(name="db", role="target_database"),
            ServiceSpec(name="api", role="backend", internal_port=8000, env_keys=["POSTGRES_PASSWORD"]),
        ],
    )


def _receipt() -> ExecutionReceipt:
    return ExecutionReceipt(
        receipt_id="rc1",
        run_id="r1",
        runtime_id="rt1",
        started_at=TS,
        finished_at=TS,
        ui=[UiObservation(phase="actions", action_index=0, step_index=0, action="click", ok=True)],
    )


def _bundle() -> EvidenceBundle:
    return EvidenceBundle(
        created_at=TS,
        origin_allowlist=["http://localhost:3000"],
        events=[CaptureEvent(event_id="e1", relative_ms=5, type="network", method="GET", status=200)],
    )


@pytest.mark.req("SDD-04", "NFR-21", "T-09")
def test_content_hashes_of_existing_documents_are_unchanged() -> None:
    app = _app()
    launch = LaunchManifest(
        manifest_id="m1",
        project_id="p1",
        run_id="r1",
        app_spec_hash=content_hash(app),
        services=app.services,
        runtime=RuntimeSpec(),
    )
    assert _schema().schema_hash() == "sha256:947b11addf86127a46ff17e287b900cf5663f668405d9aea7fdc27c65c9f2a4b"
    assert content_hash(app) == "sha256:70ee9c04b4eced9b5e2f29b0cffbcedc9d0e906f573d3d6fc82028ac79f0cc75"
    assert content_hash(launch) == "sha256:7e735613fc931a08cb79eeb7b7854a46e62280c7a7587bb8ad982d54275df923"
    assert content_hash(_receipt()) == "sha256:f0f7404612b2a64eb668cc25e2b17aea17dbd875cfbe6042287478dcc1ff00d6"
    assert content_hash(_bundle()) == "sha256:beb298baa6982a53edfce7e02a47ac4d99684b804c4ff2709a108afac086c832"
    assert content_hash(ProjectPolicy()) == "sha256:2844beda74b2c60685300daffc8bb67b9f9545fde8d8aed8bed02772da5cc16e"


def _keys(model: Any) -> set[str]:
    return set(model.model_dump(mode="json"))


@pytest.mark.req("SDD-04", "NFR-21")
def test_additive_fields_are_omitted_while_default_and_serialized_when_set() -> None:
    fk = ForeignKey(name="f", columns=["a"], ref_table="t", ref_columns=["id"])
    assert "origin" not in _keys(fk) and fk.origin == "declared"
    inferred = fk.model_copy(update={"origin": "inferred"})
    assert inferred.model_dump(mode="json")["origin"] == "inferred"

    check = CheckConstraint(name="c", expression="x > 0")
    assert "enforced" not in _keys(check) and check.enforced is True
    assert CheckConstraint(name="c", expression="x > 0", enforced=False).model_dump()["enforced"] is False

    obs = UiObservation(phase="actions", action_index=0, step_index=1, action="fill", ok=True)
    assert not {"value", "count", "selector"} & _keys(obs)
    full = UiObservation(
        phase="actions",
        action_index=0,
        step_index=1,
        action="fill",
        ok=True,
        value="[masked]",
        count=0,
        selector=Selector(testid="qty"),
    )
    dumped = full.model_dump(mode="json")
    assert dumped["value"] == "[masked]" and dumped["count"] == 0 and dumped["selector"]["testid"] == "qty"

    event = CaptureEvent(event_id="e", relative_ms=0, type="console_error")
    assert not {"duration_ms", "message"} & _keys(event)
    assert CaptureEvent(event_id="e", relative_ms=0, type="network", duration_ms=0).model_dump()["duration_ms"] == 0

    limits = UploadLimits()
    assert limits.max_pdf_pages == 500 and "max_pdf_pages" not in _keys(limits)
    assert UploadLimits(max_pdf_pages=50).model_dump()["max_pdf_pages"] == 50

    app = _app()
    assert not {"auth", "shared_env"} & _keys(app)


@pytest.mark.req("SDD-04", "NFR-21")
def test_documents_without_the_new_keys_still_validate_and_round_trip() -> None:
    raw = _schema().model_dump(mode="json")
    again = DatasetSchema.model_validate(raw)
    assert again == _schema()
    assert again.model_dump(mode="json") == raw
    fk = again.table("public.shipments").foreign_keys[0]
    assert fk.origin == "declared"
    assert again.table("public.orders").checks[0].enforced is True

    raw["tables"][1]["foreign_keys"][0]["origin"] = "hint"
    with_new = DatasetSchema.model_validate(raw)
    assert with_new.table("public.shipments").foreign_keys[0].origin == "hint"
    assert with_new.model_dump(mode="json") == raw
    assert with_new.schema_hash() != _schema().schema_hash()


@pytest.mark.req("SDD-04")
def test_unknown_origin_and_negative_counts_are_rejected() -> None:
    with pytest.raises(ValueError):
        ForeignKey.model_validate(
            {"name": "f", "columns": ["a"], "ref_table": "t", "ref_columns": ["i"], "origin": "x"}
        )
    with pytest.raises(ValueError):
        UiObservation(phase="observe", action_index=0, step_index=0, action="wait_for", ok=True, count=-1)
    with pytest.raises(ValueError):
        CaptureEvent(event_id="e", relative_ms=0, type="network", duration_ms=-5)
    with pytest.raises(ValueError):
        UploadLimits(max_pdf_pages=0)
