# SPDX-License-Identifier: Apache-2.0
"""Capsule build / pack / inspect / verify throughput on a capsule made from the demo order system
(fictional schema and the minimal synthetic trigger dataset)."""

from __future__ import annotations

import shutil
import tempfile
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from bugclone_bench.loader import load_oracle
from bugclone_bench.materialize import load_generator, materialize
from bugclone_bench.micro.common import measure
from bugclone_bench.paths import examples_dir
from bugclone_bench.results import MicroBenchResult
from bugclone_bench.suite import DatasetVariant
from bugclone_capsule import CapsuleInputs, build_capsule, inspect_capsule, verify_capsule, write_bcz
from bugclone_domain.enums import CapsuleVariant, ExportGate, OracleOutcome, SourceKind, Verdict
from bugclone_domain.models.app import AppSpec, ServiceSpec
from bugclone_domain.models.capsule import CapsulePrivacy, CapsuleRuntime, CapsuleSource, CapsuleVerification
from bugclone_domain.models.oracle import OracleResult

APP = "demo-order-system"
ORACLE = "benchmarks/suites/bugclone-bench/oracles/order-overshipment.yaml"
DEMO_COMMIT = "0" * 39 + "1"
LAUNCH_TEMPLATE: dict[str, Any] = {
    "services": [
        {"name": "db", "role": "target_database", "image": "postgres:17.5-alpine"},
        {"name": "api", "role": "backend", "build_context_ref": ".", "internal_port": 8000, "depends_on": ["db"]},
    ],
    "runtime": {"profile": "local_trusted", "network": "isolated"},
}


def trigger_tables(full: bool) -> dict[str, list[dict[str, Any]]]:
    """The minimal trigger closure of order 1042, or the whole reference dataset."""
    dataset = materialize(APP, DatasetVariant())
    if full:
        return dataset.tables
    order = next(o for o in dataset.tables["public.orders"] if o["id"] == 1042)
    return {
        "public.customers": [c for c in dataset.tables["public.customers"] if c["id"] == order["customer_id"]],
        "public.products": [p for p in dataset.tables["public.products"] if p["id"] == order["product_id"]],
        "public.orders": [order],
        "public.shipments": [s for s in dataset.tables["public.shipments"] if s["order_id"] == 1042],
    }


def capsule_inputs(full: bool) -> CapsuleInputs:
    generator = load_generator(APP)
    schema = generator.dataset_schema()
    tables = trigger_tables(full)
    rows = sum(len(v) for v in tables.values())
    results = [
        OracleResult(run_id="bench-run", run_index=i, outcome=OracleOutcome.MATCHED_FAILURE, preconditions_pass=True)
        for i in (1, 2, 3)
    ]
    return CapsuleInputs.model_validate(
        {
            "capsule_id": "bench-capsule",
            "case_id": "bench-case",
            "run_id": "bench-run",
            "created_at": datetime(2026, 12, 1, 0, 0, tzinfo=UTC),
            "title": "Over-shipment: shipped exceeds ordered",
            "expected_result": "Shipping 6 more units of order 1042 makes shipped (18) exceed ordered (15).",
            "variant": CapsuleVariant.SOURCE_REFERENCE,
            "verdict": Verdict.VERIFIED_REPRODUCTION,
            "source": CapsuleSource(kind=SourceKind.GIT_REVISION, commit=DEMO_COMMIT),
            "runtime": CapsuleRuntime(images=["postgres:17.5-alpine"], adapter="fastapi-postgres"),
            "seed": int(generator.SEED),
            "verification": CapsuleVerification(matched_replays=3, total_replays=3, negative_control="PASS"),
            "privacy": CapsulePrivacy(gate=ExportGate.PASSED),
            "app_spec": AppSpec(
                source={"commit": DEMO_COMMIT},
                adapter="fastapi-postgres",
                services=[ServiceSpec(name="api", role="backend", internal_port=8000)],
            ),
            "launch_template": LAUNCH_TEMPLATE,
            "schema_sql": (examples_dir() / APP / "schema.sql").read_text(encoding="utf-8"),
            "fixture_sql": generator.render_seed_sql(schema, tables, int(generator.SEED)),
            "dataset_spec": {"seed": int(generator.SEED), "tables": sorted(tables), "rows": rows},
            "oracle": load_oracle(ORACLE),
            "reproduction_report": {"verdict": "VERIFIED_REPRODUCTION", "summary": "3/3 matched"},
            "privacy_report": {"gate": "PASSED", "scope": "listed-export-files", "findings": []},
            "replay_results": results,
            "limitations": ["Benchmark capsule built from the fictional demo order system."],
        }
    )


def run_capsule(*, quick: bool) -> MicroBenchResult:
    repeat = 2 if quick else 10
    work = Path(tempfile.mkdtemp(prefix="bugclone-bench-capsule-"))
    try:
        metrics: dict[str, float] = {}
        details: dict[str, Any] = {}
        for label, full in (("minimal", False), ("full", True)):
            if quick and full:
                continue
            inputs = capsule_inputs(full)
            counter = {"n": 0}

            def build(inputs: CapsuleInputs = inputs, counter: dict[str, int] = counter, label: str = label) -> Path:
                counter["n"] += 1
                out = work / f"{label}-{counter['n']}"
                build_capsule(out_dir=out, inputs=inputs)
                return out

            build_timing, capsule_dir = measure(build, repeat=repeat)
            bcz = work / f"{label}.bcz"
            pack_timing, _ = measure(lambda d=capsule_dir, b=bcz: write_bcz(d, b), repeat=repeat)
            inspect_timing, inspection = measure(lambda b=bcz: inspect_capsule(b), repeat=repeat)
            verify_timing, verification = measure(lambda b=bcz: verify_capsule(b), repeat=repeat)
            if not (inspection.valid and verification.valid):
                codes = sorted({i.code for i in verification.issues if i.severity == "error"})
                return MicroBenchResult(
                    name="capsule",
                    status="ERROR",
                    quick=quick,
                    reason=f"benchmark capsule ({label}) does not verify: {', '.join(codes) or 'invalid'}",
                )
            suffix = "" if label == "minimal" else "_full"
            metrics[f"build_per_s{suffix}"] = round(build_timing.per_second, 3)
            metrics[f"pack_per_s{suffix}"] = round(pack_timing.per_second, 3)
            metrics[f"inspect_per_s{suffix}"] = round(inspect_timing.per_second, 3)
            metrics[f"verify_per_s{suffix}"] = round(verify_timing.per_second, 3)
            metrics[f"bcz_bytes{suffix}"] = float(bcz.stat().st_size)
            details[label] = {"rows": sum(len(v) for v in trigger_tables(full).values())}
        return MicroBenchResult(name="capsule", status="OK", quick=quick, metrics=metrics, details=details)
    finally:
        shutil.rmtree(work, ignore_errors=True)
