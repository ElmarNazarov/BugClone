# SPDX-License-Identifier: Apache-2.0
"""Unit tests of the native demo driver ``scripts/demo/run_native_demo.py`` (no device, no API).

The stack runs are in ``.github/workflows/demo-native.yml``; these tests cover what the driver records and prints
when a step does not go as expected.
"""

from __future__ import annotations

import importlib.util
import json
import subprocess
import sys
from pathlib import Path
from types import ModuleType, SimpleNamespace
from typing import Any

import pytest

ROOT = Path(__file__).resolve().parents[2]


@pytest.fixture(scope="module")
def demo() -> ModuleType:
    spec = importlib.util.spec_from_file_location("run_native_demo", ROOT / "scripts" / "demo" / "run_native_demo.py")
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


@pytest.mark.req("FP-18", "FT-14")
def test_log_tails_never_print_download_tokens(demo: ModuleType, tmp_path: Path) -> None:
    log = tmp_path / "api.log"
    log.write_text(
        'INFO: 127.0.0.1:1 - "GET /api/v1/artifacts/a1/download?token=bcd1.eyJhaWQiOi.sig HTTP/1.1" 200 OK\n'
        'INFO: 127.0.0.1:1 - "GET /api/v1/runs/r1?limit=5&token=abc&x=1 HTTP/1.1" 200 OK\n',
        encoding="utf-8",
    )
    stack = demo.LocalStack(home=tmp_path, api_url="http://127.0.0.1:1", token="t", processes=[], logs=[log])
    text = stack.tails()
    assert "eyJhaWQiOi" not in text and "token=abc" not in text
    assert "token=<redacted>" in text and "limit=5" in text and "&x=1" in text


@pytest.mark.req("FP-18", "FT-14")
def test_a_replay_whose_negative_control_matched_is_recorded_with_its_details(
    demo: ModuleType, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    result: dict[str, Any] = {
        "status": "COMPLETED",
        "verdict": "CANDIDATE",
        "matches_capsule": False,
        "results": [{"run_index": i, "outcome": "MATCHED_FAILURE", "notes": ["ok"]} for i in (1, 2, 3)],
        "negative_control": {
            "run_index": 4,
            "negative_control": True,
            "outcome": "MATCHED_FAILURE",
            "notes": ["failure signature matches the reference signature"],
            "failed_assertions": [
                {"id": "rule-total", "phase": "expected", "passed": False, "actual": "81.00", "expected": "90.00"}
            ],
        },
        "limitations": ["device replay on ios 18.5"],
    }

    def fake_run(argv: list[str], **_: Any) -> subprocess.CompletedProcess[str]:
        return subprocess.CompletedProcess(argv, 0, stdout=json.dumps(result), stderr="")

    monkeypatch.setattr(demo.subprocess, "run", fake_run)
    lines: list[str] = []
    args = SimpleNamespace(platform="ios", builds_root=tmp_path / "builds", timeout=600.0)
    runner = demo.NativeDemo(client=None, args=args, out=lines.append)
    s = demo.ScenarioSummary(
        scenario="known-defect",
        expected_verdict="VERIFIED_REPRODUCTION",
        case_build="ios/defect",
        control_build="ios/fixed",
    )
    with pytest.raises(demo.DemoError):
        runner.replay(tmp_path / "x.bcz", tmp_path, None, s)
    assert s.replay_negative_control == "MATCHED_FAILURE"
    assert s.replay_results[-1]["negative_control"] is True
    assert s.replay_results[-1]["failed_assertions"][0]["actual"] == "81.00"
    saved = json.loads((tmp_path / "replay-known-defect.json").read_text(encoding="utf-8"))
    assert saved["negative_control"]["outcome"] == "MATCHED_FAILURE"
    assert any("replay negative control" in line and "81.00" in line for line in lines)
