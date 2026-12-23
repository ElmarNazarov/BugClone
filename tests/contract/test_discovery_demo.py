# SPDX-License-Identifier: Apache-2.0
"""Pure parts of ``scripts/demo/discovery_demo.py`` (Master §19.8: autonomous discovery of an unknown bug
ending in a verified, replayable capsule) and the contract of its CI workflow ``demo-discovery.yml``."""

from __future__ import annotations

import importlib.util
import sys
from collections.abc import Callable
from pathlib import Path
from types import ModuleType
from typing import Any

import pytest

REPO_ROOT = Path(__file__).resolve().parents[2]
SCRIPT = REPO_ROOT / "scripts" / "demo" / "discovery_demo.py"
WORKFLOW = REPO_ROOT / ".github" / "workflows" / "demo-discovery.yml"

LoadYaml = Callable[[Path], Any]


def _module() -> ModuleType:
    spec = importlib.util.spec_from_file_location("discovery_demo", SCRIPT)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules.setdefault("discovery_demo", module)
    spec.loader.exec_module(module)
    return module


def _finding(**overrides: Any) -> dict[str, Any]:
    finding: dict[str, Any] = {
        "id": "fnd-1",
        "invariant_id": "allocation-lte-order-v1",
        "status": "VERIFIED_DEFECT",
        "confidence": "strict",
        "capsule_id": "cap-1",
        "reproduction_run_id": "run-1",
        "verification": {
            "verdict": "VERIFIED_REPRODUCTION",
            "matched_replays": 3,
            "total_replays": 3,
            "negative_control": "PASS",
        },
    }
    finding.update(overrides)
    return finding


def _discovery(**overrides: Any) -> dict[str, Any]:
    summary: dict[str, Any] = {
        "planted_invariants": ["allocation-lte-order-v1"],
        "campaign": {"status": "BUDGET_EXHAUSTED"},
        "findings": [_finding()],
        "negative_campaign": {"status": "BUDGET_EXHAUSTED", "verified_findings": 0},
    }
    summary.update(overrides)
    return summary


@pytest.mark.req("FT-27")
def test_a_verified_planted_finding_with_a_capsule_and_a_clean_control_passes() -> None:
    mod = _module()
    chosen, problems = mod.evaluate_discovery(_discovery())
    assert problems == []
    assert chosen is not None and chosen["id"] == "fnd-1"


@pytest.mark.req("FT-27")
def test_a_candidate_only_campaign_fails_the_demo() -> None:
    mod = _module()
    chosen, problems = mod.evaluate_discovery(_discovery(findings=[_finding(status="CANDIDATE", capsule_id=None)]))
    assert chosen is None
    assert any("VERIFIED_DEFECT" in p for p in problems)


@pytest.mark.req("FT-27")
def test_the_verdict_comes_from_the_verification_gate_not_from_the_finding_alone() -> None:
    mod = _module()
    failing_control = _finding(
        verification={
            "verdict": "VERIFIED_REPRODUCTION",
            "matched_replays": 3,
            "total_replays": 3,
            "negative_control": "FAIL",
        }
    )
    chosen, problems = mod.evaluate_discovery(_discovery(findings=[failing_control]))
    assert chosen is None
    assert any("negative control" in p for p in problems)
    not_verified = _finding(verification={"verdict": "CANDIDATE", "negative_control": "PASS"})
    chosen, problems = mod.evaluate_discovery(_discovery(findings=[not_verified]))
    assert chosen is None and problems


@pytest.mark.req("FT-27")
def test_a_verified_finding_without_a_capsule_fails_the_demo() -> None:
    mod = _module()
    chosen, problems = mod.evaluate_discovery(_discovery(findings=[_finding(capsule_id=None)]))
    assert chosen is None
    assert any("capsule" in p for p in problems)


@pytest.mark.req("FT-27")
def test_a_verified_finding_of_an_unplanted_rule_does_not_count_as_the_discovered_bug() -> None:
    mod = _module()
    chosen, problems = mod.evaluate_discovery(_discovery(findings=[_finding(invariant_id="some-other-rule-v1")]))
    assert chosen is None
    assert any("planted" in p for p in problems)


@pytest.mark.req("FT-27")
def test_a_verified_finding_on_the_fixed_revision_fails_the_negative_control() -> None:
    mod = _module()
    summary = _discovery(negative_campaign={"status": "BUDGET_EXHAUSTED", "verified_findings": 1})
    chosen, problems = mod.evaluate_discovery(summary)
    assert chosen is not None
    assert any("fixed revision" in p for p in problems)
    unanswered = _discovery(negative_campaign={"status": "FAILED", "verified_findings": 0})
    _chosen, problems = mod.evaluate_discovery(unanswered)
    assert any("fixed revision" in p for p in problems)


@pytest.mark.req("FT-27")
def test_a_campaign_that_did_not_answer_fails_the_demo() -> None:
    mod = _module()
    _chosen, problems = mod.evaluate_discovery(_discovery(campaign={"status": "FAILED"}))
    assert any("campaign ended FAILED" in p for p in problems)


def _replay(**overrides: Any) -> dict[str, Any]:
    out: dict[str, Any] = {
        "status": "COMPLETED",
        "verdict": "VERIFIED_REPRODUCTION",
        "signature_verified": True,
        "verification": {"negative_control": "PASS", "matched_replays": 3, "total_replays": 3},
    }
    out.update(overrides)
    return out


def _fix(**overrides: Any) -> dict[str, Any]:
    out: dict[str, Any] = {"status": "COMPLETED", "verdict": "VERIFIED_ON_PATCH", "baseline_still_fails": True}
    out.update(overrides)
    return out


@pytest.mark.req("FT-24", "FT-27")
def test_the_offline_replay_passes_only_when_signed_reproduced_and_fixed_by_the_patch() -> None:
    mod = _module()
    assert mod.evaluate_replay(_replay(), _fix()) == []
    assert any("signature" in p for p in mod.evaluate_replay(_replay(signature_verified=None), _fix()))
    assert any("VERIFIED_REPRODUCTION" in p for p in mod.evaluate_replay(_replay(verdict="NO_REPRODUCTION"), _fix()))
    failing = _replay(verification={"negative_control": "FAIL"})
    assert any("negative control" in p for p in mod.evaluate_replay(failing, _fix()))
    assert any("fixed revision" in p for p in mod.evaluate_replay(_replay(), _fix(verdict="REGRESSION_FOUND")))
    assert any("baseline" in p for p in mod.evaluate_replay(_replay(), _fix(baseline_still_fails=False)))


@pytest.mark.req("FT-27")
def test_the_negative_control_scenario_is_the_same_spec_on_the_fixed_revision() -> None:
    mod = _module()
    item = mod.scenario_input(mod.DEFAULT_SCENARIO, run_label="t", seed=1)
    control = mod.fixed_revision_control(item)
    assert control.scenario.revision.value == "fixed"
    assert control.scenario.spec == item.scenario.spec
    assert [i.invariant_id for i in control.invariants] == [i.invariant_id for i in item.invariants]
    assert control.planted == []
    assert control.key("campaign") != item.key("campaign")
    planted = mod.planted_invariants(item)
    assert "allocation-lte-order-v1" in planted


@pytest.mark.req("FT-27")
def test_a_relative_output_directory_is_made_absolute(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """git archive runs with -C <repo>, so a relative --out would be read against the demo repository."""
    mod = _module()
    monkeypatch.chdir(tmp_path)
    args = mod.parse_args(["replay", "--out", "demo-out"])
    assert args.out.is_absolute()
    assert args.out == (tmp_path / "demo-out").resolve()


@pytest.fixture(scope="module")
def workflow(load_yaml: LoadYaml) -> dict[str, Any]:
    assert WORKFLOW.is_file(), "the discovery demo workflow exists"
    data: dict[str, Any] = load_yaml(WORKFLOW)
    return data


def _steps_text(job: dict[str, Any]) -> str:
    return "\n".join(str(step.get("run", "")) + str(step.get("uses", "")) for step in job.get("steps", []))


@pytest.mark.req("FT-27", "FT-24")
def test_the_demo_workflow_runs_weekly_and_replays_on_a_fresh_runner(workflow: dict[str, Any]) -> None:
    triggers = workflow.get(True, workflow.get("on"))
    assert set(triggers) == {"workflow_dispatch", "schedule"}
    assert workflow["permissions"] == {"contents": "read"}
    jobs = workflow["jobs"]
    assert set(jobs) == {"discover", "replay"}
    discover, replay = jobs["discover"], jobs["replay"]
    assert "scripts/demo/discovery_demo.py run" in _steps_text(discover)
    assert replay["needs"] == "discover", "the capsule is replayed on another, fresh runner"
    assert "scripts/demo/discovery_demo.py replay" in _steps_text(replay)
    for job in (discover, replay):
        assert "scripts/dev/build_images.py" in _steps_text(job)


@pytest.mark.req("FT-27", "FR-07")
def test_a_stack_api_gets_uploaded_snapshots_and_the_in_process_api_local_paths(tmp_path: Path) -> None:
    """A running stack refuses local repository paths from a non-loopback client (POLICY_DENIED), so the
    demo registers its revisions there as scanned workspace snapshots; the source policy is unchanged."""
    module = _module()
    stack = module._make_backend(
        module.parse_args(["run", "--out", str(tmp_path), "--api-url", "http://127.0.0.1:7460"]), tmp_path
    )
    assert stack.options.upload_snapshots is True
    local = module.parse_args(["run", "--out", str(tmp_path)])
    from bugclone_bench.backends.stack import StackOptions

    assert StackOptions().upload_snapshots is False and local.api_url is None
