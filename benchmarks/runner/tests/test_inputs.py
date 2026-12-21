# SPDX-License-Identifier: Apache-2.0
"""Case inputs: deterministic canaries and keys, bound oracles, trigger hints, dataset transforms,
demo-repository maps and the suite loader's refusals."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from bugclone_bench.backends.base import BenchBlocked
from bugclone_bench.demo_repos import UNAVAILABLE_COMMIT, load_demo_repos_file, parse_demo_repos
from bugclone_bench.inputs import (
    CANARY_PLACEHOLDER,
    build_case_input,
    build_scenario_input,
    canary_for,
    idempotency_key,
)
from bugclone_bench.loader import LoadedSuite, SuiteLoadError, bind_oracle, load_oracle, parse_suite
from bugclone_bench.materialize import DatasetBuildError, materialize
from bugclone_bench.suite import (
    BenchCase,
    DatasetVariant,
    DiscoverySuite,
    Label,
    ReproductionSuite,
    Revision,
    RowFilter,
    SetValues,
    SwapKey,
)
from bugclone_domain.enums import DiscoveryStrategy
from bugclone_privacy import CANARY_PATTERN, contains_canary

ORDER_ORACLE = "benchmarks/suites/bugclone-bench/oracles/order-overshipment.yaml"


def _case(suite: LoadedSuite, case_id: str) -> BenchCase:
    assert isinstance(suite.suite, ReproductionSuite)
    return next(c for c in suite.suite.expand() if c.id == case_id)


@pytest.mark.req("NFR-24", "FR-05")
def test_canaries_are_deterministic_and_detectable() -> None:
    first = canary_for(7, "case-a", 0)
    assert first == canary_for(7, "case-a", 0)
    assert first != canary_for(8, "case-a", 0) != canary_for(7, "case-a", 1)
    assert CANARY_PATTERN.fullmatch(first)
    assert contains_canary(f"log line token={first} end")
    assert idempotency_key("run", 1, "case", "plan") == idempotency_key("run", 1, "case", "plan")
    assert idempotency_key("run", 1, "case", "plan") != idempotency_key("run", 2, "case", "plan")
    assert len(idempotency_key("r" * 300, 1, "x" * 300)) <= 128


@pytest.mark.req("NFR-24", "FP-29")
def test_privacy_case_substitutes_canaries_into_evidence(repro_suite: LoadedSuite) -> None:
    case = _case(repro_suite, "order-privacy-canary--log")
    item = build_case_input(case, suite_id="bugclone-bench", suite_dir=repro_suite.directory, run_label="r", seed=5)
    assert item.canaries, "the privacy case seeds at least one canary"
    for evidence in item.evidence:
        assert CANARY_PLACEHOLDER.encode() not in evidence.data
        if evidence.canary:
            assert evidence.canary.encode() in evidence.data
    again = build_case_input(case, suite_id="bugclone-bench", suite_dir=repro_suite.directory, run_label="r", seed=5)
    assert again.canaries == item.canaries


@pytest.mark.req("FP-29", "T-08")
def test_trigger_hint_only_for_positive_style_plans(repro_suite: LoadedSuite) -> None:
    positive = build_case_input(
        _case(repro_suite, "order-overshipment--base"),
        suite_id="s",
        suite_dir=repro_suite.directory,
        run_label="r",
        seed=1,
    )
    assert positive.predicates and positive.root_tables == ["public.orders"]
    assert positive.oracle is not None and positive.oracle.variables.get("order_id") == 1042
    decoy = build_case_input(
        _case(repro_suite, "order-trigger-removed--raised-quantity"),
        suite_id="s",
        suite_dir=repro_suite.directory,
        run_label="r",
        seed=1,
    )
    assert decoy.predicates == [] and decoy.root_tables == []
    assert decoy.reference is not None and decoy.reference.rows > 0
    unknown = build_case_input(
        _case(repro_suite, "order-unknown-vague"), suite_id="s", suite_dir=repro_suite.directory, run_label="r", seed=1
    )
    assert unknown.oracle is None and unknown.case.label == Label.UNKNOWN


@pytest.mark.req("FP-29", "T-08")
def test_data_decoys_and_flaky_plans_carry_no_trigger_predicates(repro_suite: LoadedSuite) -> None:
    """Regression for ad24c02cf78c: data decoys (bugged revision, reference data without the trigger) and flaky
    cases handed the demo's trigger predicates to the plan, so a correct product could synthesize the trigger
    and turn a decoy into a false VERIFIED."""
    assert isinstance(repro_suite.suite, ReproductionSuite)
    cases = list(repro_suite.suite.expand())
    data_decoys = [
        c for c in cases if c.label == Label.NEGATIVE and c.revision == Revision.BUGGED and c.uses_reference_dataset
    ]
    flaky = [c for c in cases if c.label == Label.FLAKY]
    assert {c.id for c in data_decoys} >= {
        "order-trigger-removed--raised-quantity",
        "order-misattributed--order-1100",
        "invoice-trigger-removed--discount-set",
        "invoice-misattributed--invoice-2078",
        "revenue-trigger-removed",
        "warehouse-allocation-trigger-removed",
    }
    assert len(flaky) >= 4
    for case in data_decoys + flaky:
        assert case.plan.trigger_hint is False, case.id
        item = build_case_input(case, suite_id="s", suite_dir=repro_suite.directory, run_label="r", seed=1)
        assert item.predicates == [] and item.root_tables == [], case.id
    # Positive cases on the same reference data keep the hint (the field defaults to true).
    positive = _case(repro_suite, "order-overshipment--seed-11")
    assert positive.plan.trigger_hint is True


@pytest.mark.req("BD-22", "DT-07")
def test_scenario_input_resolves_invariants_and_planted_defects(discovery_suite: LoadedSuite) -> None:
    suite = discovery_suite.suite
    assert isinstance(suite, DiscoverySuite)
    for scenario in suite.expand():
        item = build_scenario_input(scenario, suite, suite_dir=discovery_suite.directory, run_label="r", seed=3)
        assert [i.invariant_id for i in item.invariants]
        assert {d.id for d in item.planted} == set(scenario.truth.planted_defects)
        assert set(item.defect_classes) == set(scenario.truth.planted_defects)
        if scenario.ai_assisted:
            assert DiscoveryStrategy.AI_GUIDED in scenario.spec.strategies


@pytest.mark.req("FP-29")
def test_bind_oracle_rejects_unknown_keys() -> None:
    oracle = load_oracle(ORDER_ORACLE)
    bound = bind_oracle(oracle, {"order_id": 1100})
    assert bound.variables["order_id"] == 1100
    with pytest.raises(ValueError):
        bind_oracle(oracle, {"no_such_key": 1})


@pytest.mark.req("T-08", "T-09")
def test_dataset_transforms_relocate_drop_set_and_scale() -> None:
    swapped = materialize("demo-order-system", DatasetVariant(swap=SwapKey(table="public.orders", a=1042, b=1100)))
    orders = {o["id"]: o for o in swapped.tables["public.orders"]}
    shipped = sum(s["quantity"] for s in swapped.tables["public.shipments"] if s["order_id"] == 1100)
    assert orders[1100]["ordered_quantity"] == 15 and shipped == 12
    dropped = materialize(
        "demo-order-system", DatasetVariant(drop=[RowFilter(table="public.orders", where={"id": 1042})])
    )
    assert all(s["order_id"] != 1042 for s in dropped.tables["public.shipments"]), "FK dependents are dropped"
    changed = materialize(
        "demo-order-system",
        DatasetVariant(set=[SetValues(table="public.orders", where={"id": 1042}, values={"status": "fulfilled"})]),
    )
    assert next(o for o in changed.tables["public.orders"] if o["id"] == 1042)["status"] == "fulfilled"
    scaled = materialize(
        "demo-order-system",
        DatasetVariant(scale=2, trigger_rows=[RowFilter(table="public.orders", where={"id": 1042})]),
    )
    ids = [o["id"] for o in scaled.tables["public.orders"]]
    assert len(ids) == len(set(ids)) and ids.count(1042) == 1
    with pytest.raises(DatasetBuildError):
        materialize("demo-order-system", DatasetVariant(drop=[RowFilter(table="public.nope", where={"id": 1})]))
    with pytest.raises(DatasetBuildError):
        materialize("demo-order-system", DatasetVariant(swap=SwapKey(table="public.orders", a=1042, b=999999)))


@pytest.mark.req("FP-29")
def test_demo_repo_map_parsing(tmp_path: Path) -> None:
    sha_a, sha_b = "a" * 40, "b" * 40
    repos = parse_demo_repos(
        {
            "demo-api": {"path": "/tmp/demo-api", "bugged_sha": sha_a, "fixed_sha": sha_b},
            "not-a-demo": {"path": "x"},
        }
    )
    assert set(repos) == {"demo-api"}
    repo = repos["demo-api"]
    assert repo.commit(Revision.BUGGED) == sha_a and repo.commit(Revision.FIXED) == sha_b
    assert repo.commit(Revision.UNAVAILABLE) == UNAVAILABLE_COMMIT
    with pytest.raises(ValueError):
        parse_demo_repos({"demo-api": {"path": "x", "bugged_sha": "short", "fixed_sha": sha_b}})
    bad = tmp_path / "repos.json"
    bad.write_text("not json", encoding="utf-8")
    with pytest.raises(BenchBlocked):
        load_demo_repos_file(bad)
    good = tmp_path / "ok.json"
    good.write_text(json.dumps({"demo-api": {"path": "p", "bugged_sha": sha_a, "fixed_sha": sha_b}}), encoding="utf-8")
    assert load_demo_repos_file(good)["demo-api"].fixed_sha == sha_b


@pytest.mark.req("FP-29", "FT-25")
def test_suite_loader_refuses_invalid_ground_truth() -> None:
    with pytest.raises(SuiteLoadError):
        parse_suite({"schema_version": "bugclone.bench-suite.v1", "kind": "reproduction"}, source="x.yaml")
    with pytest.raises(SuiteLoadError):
        parse_suite({"kind": "something-else"}, source="y.yaml")
