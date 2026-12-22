# SPDX-License-Identifier: Apache-2.0
"""Composite multi-store datasets behind a load barrier (FP-06, FT-04), with in-memory stores.

The Docker test (test_docker_composite.py) runs the same barrier against PostgreSQL and MongoDB.
"""

from __future__ import annotations

import json
from collections.abc import Callable
from typing import Any

import pytest

from bugclone_datastores.composite import BarrierState, LoadBarrier, check_consistency, validate_composite
from bugclone_domain.errors import PolicyDeniedError, ValidationFailedError
from bugclone_domain.models.platform import (
    CrossStoreReference,
    EntityBinding,
    FixtureProvenance,
    FixtureSet,
    LogicalEntity,
    LogicalEntityMap,
    StorePlan,
)

Events = list[tuple[str, str]]


class MemoryStore:
    """A CompositeStore over dicts: locator -> rows; the payload is JSON {locator: [rows]}."""

    def __init__(self, store_id: str, events: Events, *, fail: str | None = None) -> None:
        self.store_id = store_id
        self.engine = "memory"
        self.events = events
        self.fail = fail
        self.tables: dict[str, list[dict[str, Any]]] = {"stale": [{"id": "old"}]}

    async def reset(self) -> None:
        self.events.append(("reset", self.store_id))
        if self.fail == "reset":
            raise RuntimeError("secret-value-must-not-leak")
        self.tables = {}

    async def load(self, plan: StorePlan, payload: str) -> None:
        self.events.append(("load", self.store_id))
        if self.fail == "load":
            raise RuntimeError("secret-value-must-not-leak")
        for locator, rows in json.loads(payload).items():
            self.tables.setdefault(locator, []).extend(rows)

    async def keys(self, binding: EntityBinding) -> list[str]:
        if self.fail == "keys":
            raise ConnectionError("down")
        return [str(row[binding.key_field]) for row in self.tables.get(binding.locator, [])]

    async def field_values(self, locator: str, field: str) -> list[str | None]:
        return [None if row.get(field) is None else str(row[field]) for row in self.tables.get(locator, [])]


class FakeApp:
    def __init__(self, stores: list[MemoryStore], *, running: bool = False) -> None:
        self.running = running
        self.stores = stores
        self.starts = 0
        self.seen: dict[str, dict[str, list[dict[str, Any]]]] = {}
        self.on_probe: Callable[[], None] | None = None

    async def is_running(self) -> bool:
        if self.on_probe is not None:
            self.on_probe()
        return self.running

    async def start(self) -> None:
        self.starts += 1
        self.running = True
        self.seen = {s.store_id: {k: list(v) for k, v in s.tables.items()} for s in self.stores}


ENTITY_MAP = LogicalEntityMap(
    map_id="shop",
    stores=["pg", "docs"],
    entities=[
        LogicalEntity(
            name="customer",
            bindings=[
                EntityBinding(store_id="pg", locator="public.customers", key_field="id"),
                EntityBinding(store_id="docs", locator="profiles", key_field="_id"),
            ],
        ),
        LogicalEntity(name="order", bindings=[EntityBinding(store_id="docs", locator="orders", key_field="_id")]),
    ],
    references=[
        CrossStoreReference(
            store_id="docs", locator="orders", field="customer_id", target_entity="customer", target_store_id="pg"
        )
    ],
)

PG_ROWS = {"public.customers": [{"id": 1}, {"id": 2}]}
DOC_ROWS = {
    "profiles": [{"_id": "p1"}, {"_id": "p2"}],
    "orders": [{"_id": "o1", "customer_id": 1}, {"_id": "o2", "customer_id": 2}],
}
IDENTITIES = {
    "customer:c1": {"pg": "1", "docs": "p1"},
    "customer:c2": {"pg": "2", "docs": "p2"},
    "order:o1": {"docs": "o1"},
    "order:o2": {"docs": "o2"},
}


def fixture_set(**overrides: Any) -> FixtureSet:
    data: dict[str, Any] = {
        "fixture_set_id": "fs-shop",
        "plans": [
            StorePlan(store_id="pg", engine="postgresql", payload_ref="pg.sql", format="sql"),
            StorePlan(store_id="docs", engine="mongodb", payload_ref="docs.json", format="json_documents"),
        ],
        "identity_map": IDENTITIES,
        "logical_entity_map_ref": "shop",
        "provenance": FixtureProvenance(generator="bctest-synthetic", generator_version="1", seed=3),
        "seed_versions": {"pg": "1", "docs": "1"},
    }
    data.update(overrides)
    return FixtureSet.model_validate(data)


def payloads(pg: Any = None, docs: Any = None) -> dict[str, str]:
    return {
        "pg.sql": json.dumps(PG_ROWS if pg is None else pg),
        "docs.json": json.dumps(DOC_ROWS if docs is None else docs),
    }


def setup(
    *, fs: FixtureSet | None = None, pg: Any = None, docs: Any = None, fail: dict[str, str] | None = None
) -> tuple[LoadBarrier, list[MemoryStore], FakeApp, Events]:
    events: Events = []
    stores = [
        MemoryStore("pg", events, fail=(fail or {}).get("pg")),
        MemoryStore("docs", events, fail=(fail or {}).get("docs")),
    ]
    barrier = LoadBarrier(fs or fixture_set(), ENTITY_MAP, stores, payloads(pg, docs))
    return barrier, stores, FakeApp(stores), events


@pytest.mark.req("FP-06", "FT-04")
async def test_application_starts_only_after_a_released_barrier() -> None:
    barrier, _, app, events = setup()
    assert barrier.state is BarrierState.IDLE
    with pytest.raises(PolicyDeniedError) as early:
        await barrier.start_application(app)
    assert early.value.details["reason"] == "barrier_closed"
    assert app.starts == 0

    report = await barrier.restore(app)
    assert report.state == "released" and report.findings == []
    assert barrier.state is BarrierState.RELEASED
    assert report.generation == 1 and report.barrier_digest.startswith("sha256:")
    assert [(r.store_id, r.reset, r.loaded, r.records) for r in report.stores] == [
        ("pg", True, True, 2),
        ("docs", True, True, 4),
    ]
    # every store is reset before any store is loaded (no store keeps an older generation)
    assert events == [("reset", "pg"), ("reset", "docs"), ("load", "pg"), ("load", "docs")]

    await barrier.start_application(app)
    assert app.starts == 1 and barrier.state is BarrierState.CONSUMED
    assert app.seen["pg"] == PG_ROWS and app.seen["docs"] == DOC_ROWS
    with pytest.raises(PolicyDeniedError):  # one start per restore
        await barrier.start_application(app)


@pytest.mark.req("FP-06", "FT-04")
async def test_restore_is_refused_while_the_application_runs() -> None:
    barrier, stores, app, events = setup()
    app.running = True
    with pytest.raises(PolicyDeniedError) as denied:
        await barrier.restore(app)
    assert denied.value.details["reason"] == "application_running"
    assert events == [] and stores[0].tables == {"stale": [{"id": "old"}]}
    assert barrier.state is BarrierState.IDLE


@pytest.mark.req("FP-06", "FT-04")
async def test_reset_after_a_run_needs_the_application_stopped_and_restores_the_same_state() -> None:
    barrier, stores, app, _ = setup()
    first = await barrier.restore(app)
    await barrier.start_application(app)
    stores[0].tables["public.customers"].append({"id": 99})  # the application wrote during the run
    with pytest.raises(PolicyDeniedError):
        await barrier.restore(app)
    app.running = False
    second = await barrier.restore(app)
    assert second.state == "released" and second.generation == 2
    assert second.barrier_digest == first.barrier_digest
    await barrier.start_application(app)
    assert app.seen["pg"] == PG_ROWS


@pytest.mark.req("FP-06", "FT-04")
async def test_application_started_during_the_restore_fails_the_barrier() -> None:
    barrier, _, app, _ = setup()
    probes = 0

    def start_behind_our_back() -> None:
        nonlocal probes
        probes += 1
        if probes == 2:  # the re-check after loading
            app.running = True

    app.on_probe = start_behind_our_back
    report = await barrier.restore(app)
    assert report.state == "failed" and barrier.state is BarrierState.FAILED
    assert [f.code for f in report.findings] == ["application_started"]
    with pytest.raises(PolicyDeniedError):
        await barrier.start_application(app)


@pytest.mark.req("FP-06", "FT-04")
@pytest.mark.parametrize(
    ("pg", "docs", "expected"),
    [
        ({"public.customers": [{"id": 1}]}, None, [("missing_identity", "pg", "customer", ["2"])]),
        ({"public.customers": [{"id": 1}, {"id": 2}, {"id": 3}]}, None, [("unmapped_record", "pg", "customer", ["3"])]),
        ({"public.customers": [{"id": 1}, {"id": 2}, {"id": 2}]}, None, [("duplicate_identity", "pg", "customer", ["2"])]),
        (
            None,
            {**DOC_ROWS, "orders": [{"_id": "o1", "customer_id": 1}, {"_id": "o2", "customer_id": 7}]},
            [("dangling_reference", "docs", None, ["7"])],
        ),
        (
            None,
            {**DOC_ROWS, "orders": [{"_id": "o1", "customer_id": 1}, {"_id": "o2", "customer_id": None}]},
            [("dangling_reference", "docs", None, ["<null>"])],
        ),
    ],
)  # fmt: skip
async def test_inconsistent_stores_keep_the_barrier_closed(
    pg: Any, docs: Any, expected: list[tuple[str, str, str | None, list[str]]]
) -> None:
    barrier, _, app, _ = setup(pg=pg, docs=docs)
    report = await barrier.restore(app)
    assert report.state == "failed" and barrier.state is BarrierState.FAILED
    assert [(f.code, f.store_id, f.entity, f.sample_ids) for f in report.findings] == expected
    with pytest.raises(PolicyDeniedError) as denied:
        await barrier.start_application(app)
    assert denied.value.details["reason"] == "barrier_closed"
    assert app.starts == 0


@pytest.mark.req("FP-06", "FT-04")
async def test_findings_bound_their_samples_and_count_everything() -> None:
    many = {"public.customers": [{"id": 1}, {"id": 2}, *({"id": 100 + i} for i in range(9))]}
    barrier, _, app, _ = setup(pg=many)
    report = await barrier.restore(app)
    (finding,) = report.findings
    assert finding.code == "unmapped_record" and finding.count == 9 and len(finding.sample_ids) == 5


@pytest.mark.req("FP-06", "FT-04")
@pytest.mark.parametrize(("store", "stage", "code"), [("docs", "load", "load_failed"), ("pg", "reset", "reset_failed")])
async def test_a_partial_restore_names_the_store_and_never_the_error_text(store: str, stage: str, code: str) -> None:
    barrier, _, app, events = setup(fail={store: stage})
    report = await barrier.restore(app)
    assert report.state == "failed" and barrier.state is BarrierState.FAILED
    assert [(f.code, f.store_id, f.error_type) for f in report.findings] == [(code, store, "RuntimeError")]
    assert "secret-value" not in report.model_dump_json()
    if stage == "reset":
        assert ("load", "pg") not in events and ("load", "docs") not in events
    with pytest.raises(PolicyDeniedError):
        await barrier.start_application(app)


@pytest.mark.req("FP-06", "FT-04")
async def test_an_unobservable_store_fails_the_check() -> None:
    barrier, _, app, _ = setup(fail={"docs": "keys"})
    report = await barrier.restore(app)
    assert report.state == "failed"
    assert {(f.code, f.store_id, f.error_type) for f in report.findings} == {
        ("observe_failed", "docs", "ConnectionError")
    }


@pytest.mark.req("FP-06", "FT-04")
@pytest.mark.parametrize(
    ("overrides", "kind"),
    [
        ({"provenance": None}, "provenance"),
        ({"logical_entity_map_ref": "other"}, "map_mismatch"),
        ({"plans": [StorePlan(store_id="pg", engine="postgresql", payload_ref="pg.sql", format="sql")]}, "store_mismatch"),
        ({"identity_map": {**IDENTITIES, "customer": {"pg": "3", "docs": "p3"}}}, "identity_key"),
        ({"identity_map": {**IDENTITIES, "invoice:i1": {"pg": "1"}}}, "unknown_entity"),
        ({"identity_map": {**IDENTITIES, "customer:c3": {"pg": "3"}}}, "missing_store_id"),
        ({"identity_map": {**IDENTITIES, "order:o3": {"docs": "o3", "pg": "3"}}}, "unbound_store"),
        ({"identity_map": {**IDENTITIES, "customer:c3": {"pg": "1", "docs": "p3"}}}, "duplicate_identity"),
    ],
)  # fmt: skip
def test_static_validation_rejects_a_mismatched_composite_before_any_store_is_touched(
    overrides: dict[str, Any], kind: str
) -> None:
    events: Events = []
    stores = [MemoryStore("pg", events), MemoryStore("docs", events)]
    with pytest.raises(ValidationFailedError) as bad:
        LoadBarrier(fixture_set(**overrides), ENTITY_MAP, stores, payloads())
    assert bad.value.details["kind"] == kind
    assert events == []


@pytest.mark.req("FP-06", "FT-04")
def test_stores_and_payloads_must_match_the_plans() -> None:
    events: Events = []
    with pytest.raises(ValidationFailedError) as bad:
        LoadBarrier(fixture_set(), ENTITY_MAP, [MemoryStore("pg", events)], payloads())
    assert bad.value.details["kind"] == "store_mismatch"
    stores = [MemoryStore("pg", events), MemoryStore("docs", events)]
    with pytest.raises(ValidationFailedError) as missing:
        LoadBarrier(fixture_set(), ENTITY_MAP, stores, {"pg.sql": "{}"})
    assert missing.value.details["kind"] == "missing_payload"
    validate_composite(fixture_set(), ENTITY_MAP)


@pytest.mark.req("FP-06", "FT-04")
async def test_check_consistency_is_clean_on_matching_stores() -> None:
    events: Events = []
    stores = [MemoryStore("pg", events), MemoryStore("docs", events)]
    stores[0].tables, stores[1].tables = json.loads(json.dumps(PG_ROWS)), json.loads(json.dumps(DOC_ROWS))
    findings, counts = await check_consistency(fixture_set(), ENTITY_MAP, {s.store_id: s for s in stores})
    assert findings == [] and counts == {"pg": 2, "docs": 4}
