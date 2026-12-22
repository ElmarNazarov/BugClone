# SPDX-License-Identifier: Apache-2.0
"""The Windows/MSVC part of the stage 22 gate harness (``scripts/dev/native_gate.py windows-msvc``).

The datasets and verdicts are checked with the Python reference instead of the MSVC-built engine;
the real run happens on a GitHub Windows runner (.github/workflows/native-ios-windows.yml).
"""

from __future__ import annotations

import argparse
import importlib.util
import json
import sys
from datetime import UTC, datetime, timedelta
from pathlib import Path
from types import ModuleType
from typing import Any

import pytest

from bugclone_domain.models.oracle import CommandObservation
from bugclone_engine import golden, reference


def _load_gate() -> ModuleType:
    """``scripts/dev/native_gate.py`` is a script, not a package: load it by path."""
    path = Path(__file__).resolve().parents[3] / "scripts" / "dev" / "native_gate.py"
    spec = importlib.util.spec_from_file_location("bugclone_native_gate", path)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module  # dataclasses resolve their module through sys.modules
    spec.loader.exec_module(module)
    return module


gate = _load_gate()


def _variant(variant: str, data: dict[str, Any]) -> list[Any]:
    body = gate.validation_body(reference.validate_dict(golden.SHOP_SCHEMA, data))
    rows = []
    for index in range(gate.ATTEMPTS_PER_VARIANT):
        began = datetime(2026, 12, 22, 10, 0, tzinfo=UTC) + timedelta(seconds=index)
        observation = CommandObservation(phase="actions", command=gate.ENGINE_COMMAND, exit_code=0, json_body=body)
        receipt = gate.command_receipt(
            observation,
            candidate_hash=f"dataset:{variant}",
            runtime_id=f"engine-pid-{index}",
            started_at=began,
            finished_at=began + timedelta(milliseconds=40),
        )
        rows.append(gate.Attempt(variant, index, receipt, 0.04))
    return rows


@pytest.mark.req("FR-28", "T-07")
def test_the_defect_dataset_has_exactly_the_orphaned_items_and_the_fixed_one_is_valid() -> None:
    datasets = gate.shop_datasets()
    defect = gate.validation_body(reference.validate_dict(golden.SHOP_SCHEMA, datasets["defect"]))
    fixed = gate.validation_body(reference.validate_dict(golden.SHOP_SCHEMA, datasets["fixed"]))
    assert defect == {
        "valid": False,
        "violations": [{"kind": "fk_orphan", "table": "public.order_items", "constraint": "items_order_fk"}],
    }
    assert fixed == {"valid": True, "violations": []}
    assert "row_key" not in json.dumps(defect)  # no row values reach the oracle


@pytest.mark.req("FR-28", "FR-25", "T-07")
def test_engine_gate_verifies_the_defect_and_not_the_fixed_dataset() -> None:
    datasets = gate.shop_datasets()
    cases = gate.gate_cases(
        gate.engine_oracle(), _variant("defect", datasets["defect"]), _variant("fixed", datasets["fixed"])
    )
    assert cases["known-defect"]["verdict"] == "VERIFIED_REPRODUCTION" and cases["known-defect"]["met"]
    assert cases["negative-control"]["verdict"] == "NO_REPRODUCTION" and cases["negative-control"]["met"]


@pytest.mark.req("FR-28")
def test_windows_msvc_preconditions_are_typed_blocked_reasons(tmp_path: Path) -> None:
    exe = tmp_path / "bugclone-engine.exe"
    exe.write_bytes(b"MZ")
    msvc = {"rustc": "rustc 1.92.0\nhost: x86_64-pc-windows-msvc", "cl": "Microsoft (R) C/C++ Optimizing Compiler"}
    assert gate.windows_preconditions(msvc, exe, "win32") == []
    gnu = {"rustc": "rustc 1.92.0\nhost: x86_64-pc-windows-gnu", "cl": None}
    components = [r["component"] for r in gate.windows_preconditions(gnu, tmp_path / "missing.exe", "linux")]
    assert components == ["windows-host", "msvc", "rust-msvc", "engine"]


@pytest.mark.req("FR-28")
def test_the_rustc_host_line_survives_the_version_excerpt() -> None:
    """``rustc -vV`` prints ``host:`` on its 5th line; the excerpt must keep it (stage 22 run 51032212924)."""
    lines = ["rustc 1.92.0", "binary: rustc", "commit-hash: 0", "commit-date: 2026-12-01"]
    lines += ["host: x86_64-pc-windows-msvc", "release: 1.92.0", "LLVM version: 21.1"]
    script = "print(" + repr("\n".join(lines)) + ")"
    excerpt = gate._tool_line([sys.executable, "-c", script], max_lines=10)
    assert excerpt is not None and "host: x86_64-pc-windows-msvc" in excerpt
    assert "host:" not in (gate._tool_line([sys.executable, "-c", script]) or "")  # the default keeps 4 lines


@pytest.mark.req("FR-28")
async def test_windows_gate_writes_a_blocked_report_when_the_profile_is_incomplete(tmp_path: Path) -> None:
    out = tmp_path / "windows.json"
    args = argparse.Namespace(engine_bin=str(tmp_path / "missing" / "bugclone-engine.exe"), out=out)
    assert await gate.run_windows(args) == gate.EXIT_BLOCKED
    report = json.loads(out.read_text(encoding="utf-8"))
    assert report["status"] == "BLOCKED" and "engine" in [r["component"] for r in report["blocked"]]
    assert "cases" not in report
