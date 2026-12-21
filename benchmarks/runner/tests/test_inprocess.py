# SPDX-License-Identifier: Apache-2.0
"""In-process backend: honest BLOCKED without the orchestrator, and the local capsule replay /
fix-verification hooks calling the orchestrator's public functions (sync or async)."""

from __future__ import annotations

import sys
import types
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from bugclone_bench.backends import inprocess
from bugclone_bench.backends.base import BenchBlocked
from bugclone_bench.backends.inprocess import InProcessBackend, call_public, module_available
from bugclone_bench.backends.stack import SdkBackend, StackOptions
from bugclone_bench.demo_repos import DemoRepo
from bugclone_bench.inputs import build_case_input
from bugclone_bench.loader import LoadedSuite
from bugclone_bench.results import ResultStatus
from bugclone_bench.runner import RunConfig, run_benchmark
from bugclone_bench.suite import ReproductionSuite
from bugclone_domain.enums import ApprovalType, FixVerdict, Verdict

from .conftest import FIXED_START, fixed_env


@pytest.fixture
def no_orchestrator(monkeypatch: pytest.MonkeyPatch) -> None:
    real = inprocess.module_available
    monkeypatch.setattr(
        inprocess, "module_available", lambda name: False if name == inprocess.ORCHESTRATOR else real(name)
    )


@pytest.mark.req("FP-29")
async def test_open_is_blocked_with_remediation_without_the_orchestrator(no_orchestrator: None) -> None:
    backend = InProcessBackend()
    with pytest.raises(BenchBlocked) as info:
        await backend.open()
    assert "bugclone_orchestrator" in info.value.reason
    assert "--in-process" in info.value.remediation or "uv sync" in info.value.remediation
    await backend.close()


@pytest.mark.req("FP-29", "FT-25")
async def test_benchmark_run_reports_every_item_blocked_without_the_orchestrator(no_orchestrator: None) -> None:
    config = RunConfig(patterns=["order-overshipment--base", "wh-clean--s1"], run_label="ip", probe_docker=False)
    report = await run_benchmark(config, InProcessBackend(), clock=lambda: FIXED_START, env=fixed_env("in-process"))
    assert report.reproduction is not None and report.discovery is not None
    items = [*report.reproduction.cases, *report.discovery.scenarios]
    assert len(items) == 2 and all(i.status == ResultStatus.BLOCKED for i in items)
    assert all(i.blocked_reason and "bugclone_orchestrator" in i.blocked_reason for i in items)
    assert not report.simulated
    assert report.overall == "INCOMPLETE"


@pytest.mark.req("FP-29")
def test_module_probe() -> None:
    assert module_available("bugclone_bench")
    assert not module_available("bugclone_definitely_not_a_module")


@pytest.mark.req("FP-29")
async def test_call_public_supports_sync_and_async_functions() -> None:
    def sync(a: int, *, b: int) -> int:
        return a + b

    async def asynchronous(a: int, *, b: int) -> int:
        return a * b

    assert await call_public(sync, 2, b=3) == 5
    assert await call_public(asynchronous, 2, b=3) == 6


@pytest.fixture
def fake_orchestrator(monkeypatch: pytest.MonkeyPatch) -> dict[str, Any]:
    calls: dict[str, Any] = {}
    module = types.ModuleType(inprocess.ORCHESTRATOR)

    def replay_capsule(path: Path, *, source: Path, **kw: Any) -> SimpleNamespace:
        calls["replay"] = (Path(path), kw, source, (source / "app.py").read_text(encoding="utf-8"))
        return SimpleNamespace(verdict="VERIFIED_REPRODUCTION", status=SimpleNamespace(value="COMPLETED"))

    async def verify_fix_capsule(path: Path, *, source: Path, baseline_source: Path, **kw: Any) -> SimpleNamespace:
        calls["fix"] = (Path(path), source, (source / "app.py").read_text(encoding="utf-8"))
        calls["fix_baseline"] = (baseline_source, (baseline_source / "app.py").read_text(encoding="utf-8"))
        calls["fix_kw"] = kw
        return SimpleNamespace(verdict=FixVerdict.VERIFIED_ON_PATCH, status="COMPLETED")

    module.replay_capsule = replay_capsule  # type: ignore[attr-defined]
    module.verify_fix_capsule = verify_fix_capsule  # type: ignore[attr-defined]
    monkeypatch.setitem(sys.modules, inprocess.ORCHESTRATOR, module)
    return calls


@pytest.mark.req("T-17", "T-18")
async def test_local_replay_and_fix_hooks_use_the_public_orchestrator_functions(
    tmp_path: Path, fake_orchestrator: dict[str, Any], demo_repo: DemoRepo, repro_suite: LoadedSuite
) -> None:
    assert isinstance(repro_suite.suite, ReproductionSuite)
    case = next(c for c in repro_suite.suite.expand() if c.id == "order-overshipment--base")
    item = build_case_input(case, suite_id="s", suite_dir=repro_suite.directory, run_label="r", seed=1)
    backend = InProcessBackend(StackOptions(demo_repos={case.app: demo_repo}), home=tmp_path / "h")
    backend._home = tmp_path / "h"
    backend._home.mkdir()
    backend._inner = SdkBackend(client=None, options=backend.options)  # type: ignore[arg-type]
    capsule = tmp_path / "c.bcz"
    capsule.write_bytes(b"PK\x03\x04")

    replay = await backend._replay_locally(capsule, item)
    assert replay.attempted and replay.success and replay.verdict == Verdict.VERIFIED_REPRODUCTION
    path, kw, replay_source, replay_content = fake_orchestrator["replay"]
    assert path == capsule and kw["home"] == backend._home
    assert replay_content == "STATE = 'bugged'\n", "the replay rebuilds the bugged revision"
    assert kw["allow_dependency_egress"] is False, "no build egress unless the operator opted in"
    assert not replay_source.exists(), "the temporary checkout is removed"

    fix = await backend._verify_fix_locally(capsule, item)
    assert fix.attempted and fix.success and fix.fix_verdict == FixVerdict.VERIFIED_ON_PATCH
    path, source, content = fake_orchestrator["fix"]
    assert path == capsule and content == "STATE = 'fixed'\n", "the fixed revision is checked out"
    baseline, baseline_content = fake_orchestrator["fix_baseline"]
    assert baseline_content == "STATE = 'bugged'\n", "the bugged baseline is checked out next to it"
    assert not source.exists() and not baseline.exists(), "the temporary checkouts are removed"


@pytest.mark.req("T-17", "T-18")
async def test_local_replay_may_download_build_dependencies_only_with_the_build_egress_opt_in(
    tmp_path: Path, fake_orchestrator: dict[str, Any], demo_repo: DemoRepo, repro_suite: LoadedSuite
) -> None:
    assert isinstance(repro_suite.suite, ReproductionSuite)
    case = next(c for c in repro_suite.suite.expand() if c.id == "order-overshipment--base")
    item = build_case_input(case, suite_id="s", suite_dir=repro_suite.directory, run_label="r", seed=1)
    options = StackOptions(demo_repos={case.app: demo_repo}, approve=True)
    options.approval_types = options.approval_types | {ApprovalType.ENABLE_DEPENDENCY_EGRESS}
    backend = InProcessBackend(options, home=tmp_path / "h")
    backend._home = tmp_path / "h"
    backend._home.mkdir()
    backend._inner = SdkBackend(client=None, options=backend.options)  # type: ignore[arg-type]
    capsule = tmp_path / "c.bcz"
    capsule.write_bytes(b"PK\x03\x04")
    await backend._replay_locally(capsule, item)
    await backend._verify_fix_locally(capsule, item)
    assert fake_orchestrator["replay"][1]["allow_dependency_egress"] is True
    assert fake_orchestrator["fix_kw"]["allow_dependency_egress"] is True


@pytest.mark.req("T-17")
async def test_local_replay_failure_is_reported_by_class_only(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, repro_suite: LoadedSuite, demo_repo: DemoRepo
) -> None:
    module = types.ModuleType(inprocess.ORCHESTRATOR)

    def replay_capsule(path: Path, **kw: Any) -> None:
        raise RuntimeError("secret-looking detail must not be copied")

    module.replay_capsule = replay_capsule  # type: ignore[attr-defined]
    monkeypatch.setitem(sys.modules, inprocess.ORCHESTRATOR, module)
    assert isinstance(repro_suite.suite, ReproductionSuite)
    case = next(c for c in repro_suite.suite.expand() if c.id == "order-overshipment--base")
    item = build_case_input(case, suite_id="s", suite_dir=repro_suite.directory, run_label="r", seed=1)
    backend = InProcessBackend(StackOptions(demo_repos={case.app: demo_repo}), home=tmp_path)
    backend._home = tmp_path
    backend._inner = SdkBackend(client=None, options=backend.options)  # type: ignore[arg-type]
    replay = await backend._replay_locally(tmp_path / "c.bcz", item)
    assert replay.attempted and replay.success is False
    assert replay.detail == "replay failed: RuntimeError"
    no_fix = await backend._verify_fix_locally(tmp_path / "c.bcz", item)
    assert not no_fix.attempted and "verify_fix_capsule is missing" in no_fix.detail
