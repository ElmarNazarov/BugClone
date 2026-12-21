# SPDX-License-Identifier: Apache-2.0
"""Typed EngineClient operations against the real Rust engine (skipped when it cannot run)."""

from __future__ import annotations

import os
import signal
from typing import Any

import pytest

from bugclone_domain.canonical import canonical_json, content_hash
from bugclone_domain.enums import EngineErrorCode, ErrorCode
from bugclone_domain.models.dataset import DatasetSchema, Fixture, RowRef, ScopedPredicate, TableTarget
from bugclone_domain.models.engine import (
    CandidateGenerateInput,
    CandidateScoreInput,
    ReduceLastResult,
    ReduceNextInput,
    ScoreItem,
)
from bugclone_engine import golden
from bugclone_engine.client import EngineCallError, EngineClient

SHOP = DatasetSchema.model_validate(golden.SHOP_SCHEMA)
SHOP_FIXTURE = Fixture.model_validate(golden.SHOP_FIXTURE)
PREDICATES = [ScopedPredicate.model_validate(p) for p in golden.PREDICATES]
TRIGGER_QTY = 999


def _thousand_rows() -> Fixture:
    """100 customers, 300 orders, 591 items, 9 categories; exactly one item has qty 999."""
    categories = [{"id": i, "parent_id": i - 1 if i else None, "label": f"c{i}"} for i in range(9)]
    customers = [{"id": i, "email": f"u{i}@example.test", "name": f"n{i}"} for i in range(100)]
    orders = [
        {
            "id": i,
            "customer_id": i % 100,
            "quantity": 1 + i % 7,
            "status": "paid",
            "placed": "2024-05-01",
            "total": "1.00",
        }
        for i in range(300)
    ]
    items = [
        {"order_id": i % 300, "line": i // 300, "qty": TRIGGER_QTY if i == 417 else 1 + i % 5, "category_id": i % 9}
        for i in range(591)
    ]
    return Fixture.model_validate(
        {
            "tables": {
                "public.categories": categories,
                "public.customers": customers,
                "public.orders": orders,
                "public.order_items": items,
            }
        }
    )


def _triggers(fixture: Fixture) -> bool:
    return any(row.get("qty") == TRIGGER_QTY for row in fixture.tables.get("public.order_items", []))


async def _reduce(engine: EngineClient, fixture: Fixture, roots: list[RowRef]) -> tuple[Any, int]:
    inp = ReduceNextInput.model_validate(
        {"schema": SHOP, "reference_fixture": fixture, "roots": roots, "max_evaluations": 5000, "seed": 3}
    )
    oracle_calls = 0
    while True:
        step = await engine.reduce_next(inp)
        if step.done:
            return step, oracle_calls
        assert step.candidate is not None
        oracle_calls += 1
        candidate = step.candidate
        assert content_hash(candidate.fixture) == candidate.candidate_hash
        outcome = "matched" if _triggers(candidate.fixture) else "not_matched"
        inp = inp.model_copy(
            update={
                "state": step.state,
                "last_result": ReduceLastResult(candidate_hash=candidate.candidate_hash, outcome=outcome),
            }
        )


@pytest.mark.req("FR-28")
async def test_info_reports_versions(engine: EngineClient) -> None:
    info = await engine.info()
    assert info.protocol_version == "bugclone.engine.v1"
    assert info.engine_version == "0.9.0"
    assert len(info.operations) == 7 and "reduce.next_candidate" in info.operations


@pytest.mark.req("FR-28", "T-07")
async def test_validate_scc_and_closure(engine: EngineClient) -> None:
    result = await engine.validate(SHOP, SHOP_FIXTURE)
    assert result.valid
    assert result.load_order[0] == ["public.categories"]
    scc = await engine.scc(SHOP)
    assert [c.tables for c in scc.cycles] == [["public.categories"]]
    closure = await engine.closure(SHOP, SHOP_FIXTURE, [RowRef(table="public.orders", key=[10])], ["items_order_fk"])
    assert closure.row_count == 6
    assert {r.table for r in closure.rows} == {
        "public.categories",
        "public.customers",
        "public.orders",
        "public.order_items",
    }
    no_children = await engine.closure(SHOP, SHOP_FIXTURE, [RowRef(table="public.orders", key=[10])])
    assert no_children.row_count == 2


@pytest.mark.req("FR-29", "T-08")
@pytest.mark.slow
async def test_reduction_isolates_one_trigger_among_1000_rows(engine: EngineClient) -> None:
    fixture = _thousand_rows()
    assert sum(len(rows) for rows in fixture.tables.values()) == 1000
    step, oracle_calls = await _reduce(engine, fixture, [])
    assert step.status == "one_minimal"
    best = step.best
    tables = best.fixture.tables
    assert [r["qty"] for r in tables["public.order_items"]] == [TRIGGER_QTY]
    item = tables["public.order_items"][0]
    assert [r["id"] for r in tables["public.orders"]] == [item["order_id"]]
    assert [r["id"] for r in tables["public.customers"]] == [tables["public.orders"][0]["customer_id"]]
    assert sorted(r["id"] for r in tables["public.categories"]) == list(range(item["category_id"] + 1))
    assert best.candidate_hash == content_hash(best.fixture)
    assert best.bytes == len(canonical_json(best.fixture).encode("utf-8"))
    assert best.row_count == sum(len(rows) for rows in tables.values())
    assert step.evaluations == oracle_calls
    assert step.coverage.tested_removals == step.coverage.total_removals
    assert (await engine.validate(SHOP, best.fixture)).valid


@pytest.mark.req("FR-29", "T-08")
async def test_reduction_with_roots_keeps_the_closure(engine: EngineClient) -> None:
    fixture = _thousand_rows()
    root = RowRef(table="public.order_items", key=[417 % 300, 417 // 300])
    step, _ = await _reduce(engine, fixture, [root])
    assert step.status == "one_minimal"
    assert step.best.row_count == 3 + (417 % 9) + 1


@pytest.mark.req("FR-30", "FR-32", "T-09")
async def test_generation_is_reproducible_and_valid(engine: EngineClient) -> None:
    inp = CandidateGenerateInput.model_validate(
        {
            "schema": SHOP,
            "predicates": PREDICATES,
            "targets": [TableTarget(table="public.orders", min_rows=3)],
            "seed": 1234,
        }
    )
    first = await engine.generate(inp)
    second = await engine.generate(inp)
    assert first.candidate_hash == second.candidate_hash == content_hash(first.fixture)
    assert first.fixture == second.fixture
    assert sorted(first.satisfied) == ["overship", "placed_2024"]
    assert all(v.kind == "unsupported_constraint" for v in first.violations)
    assert first.provenance.seed == 1234 and first.provenance.strategy == "targeted"
    other = await engine.generate(inp.model_copy(update={"seed": 4321}))
    assert other.candidate_hash != first.candidate_hash
    assert (await engine.validate(SHOP, first.fixture)).valid


@pytest.mark.req("FR-30", "FR-33", "T-10")
@pytest.mark.security
async def test_sensitive_and_forbidden_values_never_leak(engine: EngineClient) -> None:
    base_emails = {r["email"] for r in golden.SHOP_FIXTURE["tables"]["public.customers"]}
    for index in range(6):
        inp = CandidateGenerateInput.model_validate(
            {
                "schema": SHOP,
                "predicates": PREDICATES,
                "seed": 99,
                "strategy": "mutation",
                "mutation_index": index,
                "base_fixture": SHOP_FIXTURE,
                "sensitive_columns": ["public.customers.email", "public.customers.name"],
                "forbidden_values": ["sci-fi"],
            }
        )
        out = await engine.generate(inp)
        emails = {r["email"] for r in out.fixture.tables["public.customers"]}
        assert not emails & base_emails
        assert "sci-fi" not in canonical_json(out.fixture)
        assert "Ada" not in canonical_json(out.fixture)


@pytest.mark.req("FR-30", "T-09")
async def test_negative_control_flips_the_trigger(engine: EngineClient) -> None:
    inp = CandidateGenerateInput.model_validate(
        {"schema": SHOP, "predicates": PREDICATES, "strategy": "negative_control", "base_fixture": SHOP_FIXTURE}
    )
    out = await engine.generate(inp)
    assert out.unsatisfied == ["overship"]
    assert (await engine.validate(SHOP, out.fixture)).valid


@pytest.mark.req("FR-31")
async def test_score_prefers_matching_smallest_candidates(engine: EngineClient) -> None:
    items = [
        ScoreItem(candidate_hash="sha256:b", matched=True, constraints_ok=True, safety_ok=True, rows=3, bytes=10),
        ScoreItem(candidate_hash="sha256:a", matched=True, constraints_ok=False, safety_ok=True, rows=1, bytes=1),
        ScoreItem(candidate_hash="sha256:c", matched=True, constraints_ok=True, safety_ok=True, rows=2, bytes=50),
    ]
    out = await engine.score(CandidateScoreInput(candidates=items))
    assert out.ranking == ["sha256:c", "sha256:b", "sha256:a"]
    assert out.best == "sha256:c"


@pytest.mark.req("FR-28", "FR-31", "T-07")
async def test_engine_failures_are_typed(engine: EngineClient) -> None:
    with pytest.raises(EngineCallError) as info:
        await engine.closure(SHOP, SHOP_FIXTURE, [RowRef(table="public.orders", key=[404])])
    assert info.value.code is EngineErrorCode.INVALID_INPUT
    assert info.value.to_bugclone_error().code is ErrorCode.VALIDATION_FAILED
    with pytest.raises(EngineCallError) as info:
        await engine.closure(SHOP, SHOP_FIXTURE, [RowRef(table="public.orders", key=[10])], ["no_such_fk"])
    assert info.value.code is EngineErrorCode.SCHEMA_MISMATCH
    over = CandidateGenerateInput.model_validate(
        {"schema": SHOP, "targets": [TableTarget(table="public.orders", min_rows=50)], "max_rows": 10}
    )
    with pytest.raises(EngineCallError) as info:
        await engine.generate(over)
    assert info.value.code is EngineErrorCode.BUDGET
    assert info.value.details["max_rows"] == 10


@pytest.mark.req("FR-31", "T-11")
@pytest.mark.reliability
async def test_engine_killed_between_calls_is_restarted(engine: EngineClient) -> None:
    await engine.info()
    pid = engine.pid
    assert pid is not None
    os.kill(pid, signal.SIGTERM)
    info = await engine.info()
    assert info.engine_version == "0.9.0"
    assert engine.restarts == 1
    assert engine.pid != pid
