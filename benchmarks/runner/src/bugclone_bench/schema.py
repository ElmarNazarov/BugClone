# SPDX-License-Identifier: Apache-2.0
"""JSON Schema of the benchmark report (committed as ``benchmarks/schemas/bench-report.v1.json``)."""

from __future__ import annotations

import json
from typing import Any

from bugclone_bench.baseline import Baseline
from bugclone_bench.results import BenchReport
from bugclone_bench.version import BENCH_BASELINE_SCHEMA, BENCH_REPORT_SCHEMA

SCHEMA_FILE = "bench-report.v1.json"
BASELINE_SCHEMA_FILE = "bench-baseline.v1.json"


def report_schema() -> dict[str, Any]:
    schema = BenchReport.model_json_schema(mode="serialization")
    schema["$schema"] = "https://json-schema.org/draft/2020-12/schema"
    schema["$id"] = f"https://bugclone.dev/schemas/{SCHEMA_FILE}"
    schema["description"] = f"BugClone benchmark report ({BENCH_REPORT_SCHEMA})"
    return schema


def baseline_schema() -> dict[str, Any]:
    schema = Baseline.model_json_schema(mode="serialization")
    schema["$schema"] = "https://json-schema.org/draft/2020-12/schema"
    schema["$id"] = f"https://bugclone.dev/schemas/{BASELINE_SCHEMA_FILE}"
    schema["description"] = f"BugClone benchmark baseline ({BENCH_BASELINE_SCHEMA})"
    return schema


def _text(schema: dict[str, Any]) -> str:
    return json.dumps(schema, indent=2, sort_keys=True, ensure_ascii=False) + "\n"


def report_schema_text() -> str:
    return _text(report_schema())


def baseline_schema_text() -> str:
    return _text(baseline_schema())
