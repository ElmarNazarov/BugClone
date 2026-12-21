# SPDX-License-Identifier: Apache-2.0
"""Composite dataset contracts (FP-06, FT-04): LogicalEntityMap, provenance and the barrier report."""

from __future__ import annotations

import pytest
from pydantic import ValidationError

from bugclone_domain.canonical import content_hash
from bugclone_domain.models.platform import (
    LOGICAL_IDENTITY_RE,
    CompositeBarrierReport,
    ConsistencyFinding,
    CrossStoreReference,
    EntityBinding,
    FixtureProvenance,
    FixtureSet,
    LogicalEntity,
    LogicalEntityMap,
    StorePlan,
)
from bugclone_domain.schemas import SCHEMAS
from bugclone_domain.version import PROTOCOL_VERSIONS


def _map(**overrides: object) -> LogicalEntityMap:
    data: dict[str, object] = {
        "map_id": "shop",
        "stores": ["pg", "cache"],
        "entities": [
            LogicalEntity(
                name="customer",
                bindings=[
                    EntityBinding(store_id="pg", locator="public.customers", key_field="id"),
                    EntityBinding(store_id="cache", locator="shop:customer:{id}", key_field="$key"),
                ],
            ),
            LogicalEntity(
                name="order", bindings=[EntityBinding(store_id="cache", locator="shop:order:{id}", key_field="$key")]
            ),
        ],
        "references": [
            CrossStoreReference(
                store_id="cache",
                locator="shop:order:{id}",
                field="customer_id",
                target_entity="customer",
                target_store_id="pg",
            )
        ],
    }
    data.update(overrides)
    return LogicalEntityMap.model_validate(data)


@pytest.mark.req("FP-06", "FT-04")
def test_logical_entity_map_round_trips_and_resolves_bindings() -> None:
    entity_map = _map()
    again = LogicalEntityMap.model_validate_json(entity_map.model_dump_json())
    assert again == entity_map
    assert entity_map.schema_version == "bugclone.logical-entity-map.v1" == PROTOCOL_VERSIONS["logical_entity_map"]
    binding = entity_map.binding("customer", "pg")
    assert binding is not None and binding.locator == "public.customers"
    assert entity_map.binding("order", "pg") is None
    assert entity_map.binding("nobody", "pg") is None


@pytest.mark.req("FP-06", "FT-04")
@pytest.mark.parametrize(
    ("overrides", "message"),
    [
        ({"stores": ["pg"]}, "at least 2"),
        ({"stores": ["pg", "pg"]}, "duplicate store ids"),
        ({"stores": ["pg", "cache", "mongo"]}, "without any entity binding"),
        (
            {
                "entities": [
                    LogicalEntity(name="customer", bindings=[EntityBinding(store_id="pg", locator="t", key_field="id")]),
                    LogicalEntity(name="customer", bindings=[EntityBinding(store_id="cache", locator="k:{id}", key_field="$key")]),
                ],
                "references": [],
            },
            "duplicate entity names",
        ),
        (
            {"entities": [LogicalEntity(name="customer", bindings=[EntityBinding(store_id="x", locator="t", key_field="id")])]},
            "undeclared store",
        ),
        (
            {"references": [CrossStoreReference(store_id="pg", locator="t", field="f", target_entity="customer", target_store_id="pg")]},
            "another store",
        ),
        (
            {"references": [CrossStoreReference(store_id="pg", locator="t", field="f", target_entity="order", target_store_id="pg")]},
            "another store",
        ),
        (
            {"references": [CrossStoreReference(store_id="pg", locator="t", field="f", target_entity="order", target_store_id="mongo")]},
            "no binding",
        ),
        (
            {"references": [CrossStoreReference(store_id="nope", locator="t", field="f", target_entity="customer", target_store_id="pg")]},
            "undeclared store",
        ),
    ],
)  # fmt: skip
def test_logical_entity_map_rejects_open_or_ambiguous_maps(overrides: dict[str, object], message: str) -> None:
    with pytest.raises(ValidationError, match=message):
        _map(**overrides)


@pytest.mark.req("FP-06", "FT-04")
def test_bindings_are_unique_per_store_and_redis_templates_have_one_placeholder() -> None:
    with pytest.raises(ValidationError, match="same store twice"):
        LogicalEntity(
            name="customer",
            bindings=[
                EntityBinding(store_id="pg", locator="a", key_field="id"),
                EntityBinding(store_id="pg", locator="b", key_field="id"),
            ],
        )
    with pytest.raises(ValidationError, match="exactly one"):
        EntityBinding(store_id="cache", locator="shop:customer", key_field="$key")
    with pytest.raises(ValidationError, match="exactly one"):
        EntityBinding(store_id="cache", locator="{id}:{id}", key_field="$key")
    with pytest.raises(ValidationError):
        LogicalEntity(name="Customer", bindings=[EntityBinding(store_id="pg", locator="a", key_field="id")])


@pytest.mark.req("FP-06", "FT-04")
def test_fixture_set_additions_stay_off_the_wire_until_used() -> None:
    plain = FixtureSet(
        fixture_set_id="fs1", plans=[StorePlan(store_id="pg", engine="postgresql", payload_ref="a.sql", format="sql")]
    )
    dumped = plain.model_dump(mode="json")
    assert set(dumped) == {
        "fixture_set_id",
        "plans",
        "identity_map",
        "seed",
        "reset_strategy",
        "verification_checks",
    }
    before = content_hash(dumped)
    assert content_hash(FixtureSet.model_validate(dumped).model_dump(mode="json")) == before

    composite = plain.model_copy(
        update={
            "logical_entity_map_ref": "shop",
            "provenance": FixtureProvenance(generator="bugclone-engine", generator_version="0.9.0", seed=7),
            "seed_versions": {"pg": "v1"},
            "identity_map": {"customer:c1": {"pg": "1", "cache": "1"}},
        }
    )
    wire = composite.model_dump(mode="json")
    assert wire["provenance"]["source"] == "synthetic"
    assert FixtureSet.model_validate(wire) == composite
    with pytest.raises(ValidationError):
        FixtureProvenance.model_validate({"source": "production", "generator": "x", "generator_version": "1"})


@pytest.mark.req("FP-06", "FT-04")
def test_logical_identity_key_format() -> None:
    assert LOGICAL_IDENTITY_RE.fullmatch("customer:c-1.a_b")
    for bad in ("customer", "Customer:c1", "customer:", ":c1", "customer:c 1", "customer:c1:x"):
        assert not LOGICAL_IDENTITY_RE.fullmatch(bad), bad


@pytest.mark.req("FP-06", "FT-04")
def test_barrier_report_bounds_samples_and_is_published() -> None:
    report = CompositeBarrierReport(
        fixture_set_id="fs1",
        map_id="shop",
        generation=1,
        state="failed",
        barrier_digest="sha256:" + "0" * 64,
        findings=[ConsistencyFinding(code="dangling_reference", store_id="cache", sample_ids=["9"])],
    )
    assert CompositeBarrierReport.model_validate_json(report.model_dump_json()) == report
    with pytest.raises(ValidationError):
        ConsistencyFinding(code="missing_identity", store_id="pg", sample_ids=[str(i) for i in range(6)])
    with pytest.raises(ValidationError):
        ConsistencyFinding(code="guessed", store_id="pg")  # type: ignore[arg-type]
    assert SCHEMAS["logical-entity-map.v1.json"] is LogicalEntityMap
    assert SCHEMAS["composite-barrier-report.v1.json"] is CompositeBarrierReport
    assert PROTOCOL_VERSIONS["composite_barrier"] == "bugclone.composite-barrier.v1"
