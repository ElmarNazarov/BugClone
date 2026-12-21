# SPDX-License-Identifier: Apache-2.0
"""Wave-4 experiments end to end with the real Docker runner, runner image and engine image.

(a) fault_injection on the Demo Order System: a verified reproduction, then strict attempts with the
    FP-14 fault proxy (``bugclone/fault-proxy:dev``, built from the current sources) in front of the
    ``api`` service: a delay scenario that acts on every GET and a timeout scenario scoped to a path
    the plan never calls. The fault events are stored as a ``bugclone.fault-events.v1`` artifact.
(b) cross_browser on the demo's UI (``/ui/orders/{id}``): the case is reproduced with the UI oracle,
    then every engine of ``bugclone/browser-runner:dev`` is judged separately. An engine that cannot
    run is reported as a blocked arm naming the exact image.

Every Docker resource carries a unique ``bctest-`` executor label and is force-removed afterwards.
"""

from __future__ import annotations

import asyncio
import dataclasses
import json
import shutil
import subprocess
from pathlib import Path
from typing import Any

import pytest
import yaml
from orch_testkit import DEMO_DIR, FAST_CONFIG, DemoRepo, open_stack

from bugclone_api.db.models import Artifact
from bugclone_api.services.artifacts import to_ref
from bugclone_domain.enums import RunStatus, Verdict
from bugclone_domain.ids import new_id
from bugclone_domain.models.faults import FaultEventLog, FaultProfile

pytestmark = [pytest.mark.docker, pytest.mark.slow, pytest.mark.e2e]

RUNNER_IMAGE = "bugclone/runner:dev"
ENGINE_IMAGE = "bugclone/engine:dev"
FAULT_PROXY_IMAGE = "bugclone/fault-proxy:dev"
BROWSER_IMAGE = "bugclone/browser-runner:dev"
REQUIRED_IMAGES = (RUNNER_IMAGE, ENGINE_IMAGE, "postgres:17.5-alpine", "python:3.12.12-slim-bookworm")
LABEL = "org.bugclone.executor_id"
SCENARIO_TIMEOUT_S = 3600
E2E_CONFIG = dataclasses.replace(
    FAST_CONFIG,
    run_lease_s=300,
    activity_lease_s=900,
    outbox_lease_s=1800,
    cleanup_timeout_s=180,
    max_run_retries=3,
)
FAULT = {
    "target_service": "api",
    "direction": "inbound",
    "seed": 11,
    "scenarios": [
        {"kind": "delay", "delay_ms": 300, "jitter_ms": 100, "methods": ["GET"]},
        {"kind": "failure", "mode": "timeout", "rate": 1.0, "path_prefix": "/orders/9999"},
    ],
}


def _docker(*args: str, timeout: float = 120) -> subprocess.CompletedProcess[str]:
    docker = shutil.which("docker") or "docker"
    return subprocess.run([docker, *args], capture_output=True, text=True, timeout=timeout, check=False)


def _missing(images: tuple[str, ...]) -> str | None:
    if shutil.which("docker") is None:
        return "docker CLI not found"
    try:
        if _docker("info", "--format", "{{.ServerVersion}}", timeout=30).returncode != 0:
            return "Docker engine not reachable"
        for image in images:
            if _docker("image", "inspect", image, "--format", "{{.Id}}", timeout=30).returncode != 0:
                return f"image {image} is not present (build or pull it first)"
    except (OSError, subprocess.TimeoutExpired) as exc:
        return f"docker unavailable: {type(exc).__name__}"
    return None


def _containers(label: str) -> list[str]:
    return [line for line in _docker("ps", "--all", "--quiet", "--filter", f"label={label}").stdout.split() if line]


def _force_remove(label: str) -> None:
    for listing, remove in (
        (["ps", "--all", "--quiet"], ["rm", "--force", "--volumes"]),
        (["network", "ls", "--quiet"], ["network", "rm"]),
        (["volume", "ls", "--quiet"], ["volume", "rm", "--force"]),
        (["image", "ls", "--quiet"], ["image", "rm", "--force"]),
    ):
        ids = [line for line in _docker(*listing, "--filter", f"label={label}").stdout.split() if line]
        if ids:
            _docker(*remove, *ids, timeout=300)


@pytest.fixture(scope="module")
def fault_proxy_image() -> str:
    """``bugclone/fault-proxy:dev`` built from the current sources (layer cache makes it cheap)."""
    reason = _missing(REQUIRED_IMAGES)
    if reason is not None:
        pytest.skip(reason)
    from bugclone_runner.images import build_fault_proxy_image, find_repo_root

    result = asyncio.run(build_fault_proxy_image(find_repo_root(Path(__file__).resolve()), tag=FAULT_PROXY_IMAGE))
    if not result.ok:
        pytest.fail(f"fault proxy image build failed: {result.err_text(4000)}")
    return FAULT_PROXY_IMAGE


async def _reproduce(stack: Any, oracle: dict[str, Any] | None = None) -> str:
    """A verified reproduction of the demo case (a human approves the plan and the build egress)."""
    project = await stack.project()
    source = await stack.source(project, stack.repo.bugged_sha)
    case = await stack.case(project, source)
    if oracle is None:
        plan_id, _ = await stack.submit_plan(case)
    else:
        plan = {
            "plan_id": "overshipment-ui-plan",
            "case_id": case,
            "oracle": oracle,
            "fixture_strategy": {"data_mode": "synthetic_only", "root_tables": ["public.orders"]},
            "provenance": {"planner": "human"},
        }
        out = await stack.post(f"/cases/{case}/plans", {"plan": plan})
        await stack.approve(str(out["plan_approval_id"]))
        plan_id = str(out["plan"]["plan_id"])
    run_id = await stack.start_run(case, plan_id=plan_id)
    for _ in range(5):
        await stack.drain()
        run = await stack.run(run_id)
        if run["status"] != RunStatus.WAITING_APPROVAL.value:
            break
        await stack.approve(run["pending_approval_id"])  # ENABLE_DEPENDENCY_EGRESS for the pinned wheels
    assert run["verdict"] == Verdict.VERIFIED_REPRODUCTION.value, await stack.explain(run_id)
    return case


async def _fault_scenario(stack: Any) -> dict[str, Any]:
    case = await _reproduce(stack)
    created = await stack.post(
        f"/cases/{case}/experiments",
        {"kind": "fault_injection", "attempts": 3, "idempotency_key": "fault", "fault_profile": FAULT},
    )
    await stack.drain()
    experiment = await stack.get(f"/experiments/{created['id']}")
    log = None
    artifact_id = (experiment.get("result") or {}).get("fault_events_artifact_id")
    if artifact_id:
        async with stack.ctx.database.session() as session:
            artifact = await session.get(Artifact, artifact_id)
            assert artifact is not None
            ref = to_ref(artifact)
        target = Path(stack.home) / "fault-events.json"
        await stack.ctx.artifacts.copy_to_path(ref, target)
        log = FaultEventLog.model_validate(json.loads(target.read_text(encoding="utf-8")))
    return {"experiment": experiment, "log": log}


@pytest.mark.req("FP-14", "FT-09", "FT-11", "FR-25")
async def test_fault_injection_runs_the_strict_plan_behind_the_sandbox_proxy(
    short_tmp: Path, demo_repo: DemoRepo, monkeypatch: pytest.MonkeyPatch, fault_proxy_image: str
) -> None:
    monkeypatch.setenv("BUGCLONE_ENGINE_IMAGE", ENGINE_IMAGE)
    monkeypatch.setenv("BUGCLONE_FAULT_PROXY_IMAGE", fault_proxy_image)
    monkeypatch.delenv("BUGCLONE_ENGINE_BIN", raising=False)
    executor_id = f"bctest-w4f-{new_id()[-10:]}"
    try:
        async with open_stack(
            short_tmp / "f",
            demo_repo,
            use_real_backends=True,
            executor_id=executor_id,
            config=E2E_CONFIG,
            runner_image=RUNNER_IMAGE,
        ) as stack:
            outcome = await asyncio.wait_for(_fault_scenario(stack), SCENARIO_TIMEOUT_S)
        leftover = _containers(f"{LABEL}={executor_id}")
    finally:
        _force_remove(f"{LABEL}={executor_id}")
    experiment = outcome["experiment"]
    assert experiment["status"] == "COMPLETED", experiment
    result = experiment["result"]
    assert result["strict_verdict"] == Verdict.VERIFIED_REPRODUCTION.value, result
    assert result["sample_count"] == 3 and result["match_count"] == 3, result
    assert result["parameters"]["negative_control"] == "PASS"
    assert result["parameters"]["negative_control_under_faults"] is True
    profile = FaultProfile.model_validate(FAULT)
    assert result["parameters"]["fault_profile_fingerprint"] == profile.fingerprint()
    delay, timeout = result["parameters"]["scenarios"]
    assert delay["kind"] == "delay" and delay["attempts_acted"] == [1, 2, 3], delay
    assert delay["matched_when_acted"] == 3 and delay["events"].get("delayed", 0) >= 3
    assert timeout["kind"] == "failure" and timeout["attempts_acted"] == [] and timeout["events"] == {}
    log: FaultEventLog = outcome["log"]
    assert log is not None and log.profile_fingerprint == profile.fingerprint()
    delayed = [e for e in log.events if e.action == "delayed"]
    assert {e.attempt for e in delayed} == {1, 2, 3, 4}, "three attempts and the negative control"
    assert all(e.method == "GET" and 200 <= (e.delay_ms or 0) <= 400 for e in delayed)
    assert all("?" not in (e.path or "") for e in log.events)
    assert not [e for e in log.events if e.scenario_index == 1 and e.action != "passed"]
    assert leftover == [], "the experiment sandbox and its proxy were cleaned up"
    summary = {
        "strict_verdict": result["strict_verdict"],
        "match_count": result["match_count"],
        "sample_count": result["sample_count"],
        "negative_control": result["parameters"]["negative_control"],
        "scenarios": result["parameters"]["scenarios"],
        "fault_events": len(log.events),
        "fault_events_artifact_id": bool(result.get("fault_events_artifact_id")),
    }
    print("E2E-SUMMARY", json.dumps(summary, sort_keys=True, default=str))


async def _browser_scenario(stack: Any) -> dict[str, Any]:
    oracle = yaml.safe_load((DEMO_DIR / "oracles" / "overshipment-ui.yaml").read_text(encoding="utf-8"))
    case = await _reproduce(stack, oracle)
    created = await stack.post(
        f"/cases/{case}/experiments",
        {
            "kind": "cross_browser",
            "attempts": 9,
            "browsers": ["chromium", "firefox", "webkit"],
            "idempotency_key": "browsers",
        },
    )
    await stack.drain()
    return dict(await stack.get(f"/experiments/{created['id']}"))


@pytest.mark.req("FP-07", "FT-05", "FR-25")
async def test_cross_browser_judges_each_engine_on_the_demo_ui(
    short_tmp: Path, demo_repo: DemoRepo, monkeypatch: pytest.MonkeyPatch
) -> None:
    reason = _missing((*REQUIRED_IMAGES, BROWSER_IMAGE))
    if reason is not None:
        pytest.skip(reason)
    monkeypatch.setenv("BUGCLONE_ENGINE_IMAGE", ENGINE_IMAGE)
    monkeypatch.setenv("BUGCLONE_BROWSER_IMAGE", BROWSER_IMAGE)
    monkeypatch.delenv("BUGCLONE_ENGINE_BIN", raising=False)
    executor_id = f"bctest-w4b-{new_id()[-10:]}"
    try:
        async with open_stack(
            short_tmp / "b",
            demo_repo,
            use_real_backends=True,
            executor_id=executor_id,
            config=E2E_CONFIG,
            runner_image=RUNNER_IMAGE,
        ) as stack:
            experiment = await asyncio.wait_for(_browser_scenario(stack), SCENARIO_TIMEOUT_S)
        leftover = _containers(f"{LABEL}={executor_id}")
    finally:
        _force_remove(f"{LABEL}={executor_id}")
    assert experiment["status"] == "COMPLETED", experiment
    result = experiment["result"]
    arms = {v["name"]: v for v in result["variants"]}
    assert set(arms) == {"chromium", "firefox", "webkit"}, result
    profiles = result["parameters"]["engine_profiles"]
    runnable = [name for name, arm in arms.items() if arm["sample_count"]]
    for name, arm in arms.items():
        if arm["sample_count"]:
            assert arm["sample_count"] == 9 // len(runnable) and arm["negative_control"] == "PASS", arm
            assert profiles[name]["browser_version"], profiles[name]
            assert arm["profile_fingerprint"], arm
        else:
            # An engine the image cannot run is a blocked arm naming the exact image, never simulated.
            assert arm["strict_verdict"] == Verdict.NOT_EVALUATED.value
            assert any(BROWSER_IMAGE in r for r in arm["blocked_reasons"]), arm
    assert "chromium" in runnable, "the verified plan's engine runs"
    assert arms["chromium"]["strict_verdict"] == Verdict.VERIFIED_REPRODUCTION.value, arms["chromium"]
    assert result["strict_verdict"] == Verdict.VERIFIED_REPRODUCTION.value
    reproduced = set(result["parameters"]["reproduces_on"])
    not_reproduced = set(result["parameters"]["does_not_reproduce_on"])
    assert result["parameters"]["engine_specific"] is bool(reproduced and not_reproduced)
    assert leftover == []
    summary = {
        "strict_verdict": result["strict_verdict"],
        "arms": {
            name: {k: arm.get(k) for k in ("strict_verdict", "match_count", "sample_count", "negative_control")}
            for name, arm in arms.items()
        },
        "engine_profiles": profiles,
        "engine_specific": result["parameters"]["engine_specific"],
    }
    print("E2E-SUMMARY", json.dumps(summary, sort_keys=True, default=str))
