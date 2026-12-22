# SPDX-License-Identifier: Apache-2.0
"""Pure parts of ``scripts/demo/cluster_api_runs.py`` (the §19.7 cluster load driver of cluster-live)."""

from __future__ import annotations

import importlib.util
import io
import sys
import tarfile
from pathlib import Path
from types import ModuleType
from typing import Any

import pytest
import yaml

REPO_ROOT = Path(__file__).resolve().parents[2]
SCRIPT = REPO_ROOT / "scripts" / "demo" / "cluster_api_runs.py"


def _module() -> ModuleType:
    spec = importlib.util.spec_from_file_location("cluster_api_runs", SCRIPT)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules.setdefault("cluster_api_runs", module)
    spec.loader.exec_module(module)
    return module


@pytest.mark.req("FP-26")
def test_snapshot_rewrite_swaps_only_the_api_build_for_a_prebuilt_image(tmp_path: Path) -> None:
    mod = _module()
    manifest = (REPO_ROOT / "examples" / "demo-api" / "bugclone.app.yaml").read_text(encoding="utf-8")
    src = tmp_path / "src.tar"
    with tarfile.open(src, "w") as tar:
        for name, data in (("bugclone.app.yaml", manifest.encode()), ("src/app.js", b"// synthetic\n")):
            info = tarfile.TarInfo(name)
            info.size = len(data)
            tar.addfile(info, io.BytesIO(data))
    out = mod.rewrite_snapshot(src, tmp_path / "out.tar", service="api", image="bctest/demo-api:dev")
    with tarfile.open(out) as tar:
        names = tar.getnames()
        handle = tar.extractfile("bugclone.app.yaml")
        assert handle is not None
        rewritten = yaml.safe_load(handle.read())
        other = tar.extractfile("src/app.js")
        assert other is not None and other.read() == b"// synthetic\n"
    assert names == ["bugclone.app.yaml", "src/app.js"]
    services = {s["name"]: s for s in rewritten["services"]}
    assert services["api"]["image"] == "bctest/demo-api:dev" and "build" not in services["api"]
    assert services["db"] == {s["name"]: s for s in yaml.safe_load(manifest)["services"]}["db"]
    with pytest.raises(ValueError):
        mod.use_prebuilt_image(manifest, "missing", "x:1")


@pytest.mark.req("FP-26")
def test_summary_counts_verdicts_durations_nodes_and_cleanup() -> None:
    mod = _module()
    runs: list[dict[str, Any]] = [
        {"id": "r1", "status": "COMPLETED", "verdict": "VERIFIED_REPRODUCTION", "duration_s": 10.0, "queue_s": 1.0},
        {"id": "r2", "status": "COMPLETED", "verdict": "VERIFIED_REPRODUCTION", "duration_s": 30.0, "queue_s": 2.0},
        {"id": "r3", "status": "FAILED", "verdict": None, "duration_s": None, "queue_s": None},
    ]
    pods = {
        "bc-1/db": {"namespace": "bc-1", "run_id": "r1", "node": "w1", "runtime_class": None},
        "bc-1/api": {"namespace": "bc-1", "run_id": "r1", "node": "w2", "runtime_class": None},
        "bc-2/db": {"namespace": "bc-2", "run_id": "r2", "node": "w2", "runtime_class": "gvisor"},
    }
    cleanup = {"namespaces_left": 0, "left": [], "waited_s": 4.0}
    result = mod.summarize(runs, pods, wall_s=42.123, cleanup=cleanup)
    assert result["runs"] == 3 and result["completed_with_expected_verdict"] == 2
    assert result["all_runs_reached_a_verdict"] is False
    assert result["verdicts"] == {"VERIFIED_REPRODUCTION": 2, "none": 1}
    assert result["run_duration_s"] == {"min": 10.0, "median": 20.0, "p95": 30.0, "max": 30.0}
    assert result["sandbox_pods_per_node"] == {"w1": 1, "w2": 2}
    assert result["runtime_classes"] == ["default", "gvisor"]
    assert result["runs_with_sandboxes_seen"] == 2 and result["wall_s"] == 42.12
    details = {r["id"]: r for r in result["details"]}
    assert details["r1"]["nodes"] == ["w1", "w2"] and details["r3"]["nodes"] == []
    assert result["cleanup"] == cleanup
