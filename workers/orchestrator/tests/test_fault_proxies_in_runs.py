# SPDX-License-Identifier: Apache-2.0
"""FP-14 fault proxies declared by the approved oracle in reproduction, replay and fix verification runs.

The oracle names the approved fault profiles (§19.3 FP-14, FT-09). The workflow puts them into the launch
manifest (so the runner places the proxies at provision time and the launch approval covers them), starts a
fresh proxy attempt before every evaluation, records the proxies' fault events in the run and packages them in
the capsule; a replay and a fix verification of that capsule place the same proxies again. A backend without
fault proxies fails the run with a typed reason instead of evaluating the oracle without its faults.
"""

from __future__ import annotations

import json
import zipfile
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import orch_testkit
import pytest
import yaml
from orch_testkit import FakeRunner, demo_oracle
from sqlalchemy import select

from bugclone_api.db.models import Artifact, Capsule, Run
from bugclone_api.services.artifacts import to_ref
from bugclone_domain.enums import FixVerdict, RunStatus, Verdict
from bugclone_domain.models.faults import FaultEventLog, FaultProfile
from bugclone_domain.models.oracle import OracleSpec
from bugclone_orchestrator import replay_capsule, verify_fix_capsule

PROFILE = FaultProfile.model_validate(
    {
        "target_service": "api",
        "direction": "outbound",
        "seed": 11,
        "scenarios": [{"kind": "delay", "delay_ms": 1, "methods": ["GET"], "path_prefix": "/orders/"}],
    }
)


def faulted_oracle() -> OracleSpec:
    return demo_oracle().model_copy(update={"fault_proxies": [PROFILE]})


@dataclass
class FaultRunner(FakeRunner):
    """FakeRunner with the Docker runner's fault proxy surface (begin_fault_attempt, fault_event_logs)."""

    placed: dict[str, list[FaultProfile]] = field(default_factory=dict)
    counters: dict[str, int] = field(default_factory=dict)
    pending: dict[str, int | None] = field(default_factory=dict)
    executed: list[tuple[str, int | None]] = field(default_factory=list)
    begin_calls: list[tuple[str, tuple[str, ...]]] = field(default_factory=list)

    async def provision(self, approved: Any, lease: Any, *, snapshot_dir: Path | None) -> Any:
        ref = await super().provision(approved, lease, snapshot_dir=snapshot_dir)
        self.placed[ref.runtime_id] = list(approved.manifest.fault_proxies)
        return ref

    async def begin_fault_attempt(self, runtime_id: str, services: Any = None) -> dict[str, Any]:
        placed = [p.target_service for p in self.placed.get(runtime_id, [])]
        chosen = [s for s in placed if services is None or s in services]
        self.begin_calls.append((runtime_id, tuple(services or ())))
        if not chosen:
            return {"attempt": None, "services": []}
        number = self.counters.get(runtime_id, 0) + 1
        self.counters[runtime_id] = number
        self.pending[runtime_id] = number
        return {"attempt": number, "services": chosen}

    async def execute_plan(self, runtime_id: str, plan: Any, **kwargs: Any) -> Any:
        self.executed.append((runtime_id, self.pending.pop(runtime_id, None)))
        return await super().execute_plan(runtime_id, plan, **kwargs)

    async def fault_event_logs(self, runtime_id: str) -> dict[str, FaultEventLog]:
        out: dict[str, FaultEventLog] = {}
        for profile in self.placed.get(runtime_id, []):
            events = [
                {
                    "seq": 0,
                    "at_ms": 1,
                    "scenario": "delay",
                    "scenario_index": 0,
                    "action": "delayed",
                    "attempt": n,
                    "method": "GET",
                    "path": "/orders/1",
                    "delay_ms": 1,
                }
                for n in range(1, self.counters.get(runtime_id, 0) + 1)
            ]
            out[profile.target_service] = FaultEventLog(profile_fingerprint=profile.fingerprint(), events=events)
        return out


async def _reproduce(stack: Any) -> str:
    project = await stack.project()
    source = await stack.source(project, stack.repo.bugged_sha)
    case = await stack.case(project, source)
    plan_id, _ = await stack.submit_plan(case)
    run_id = await stack.start_run(case, plan_id=plan_id)
    await stack.drain()
    return run_id


async def _capsule_file(stack: Any, run_id: str, dest: Path) -> Path:
    async with stack.ctx.database.session() as session:
        capsule = (await session.execute(select(Capsule).where(Capsule.run_id == run_id))).scalar_one()
        artifact = await session.get(Artifact, capsule.capsule_artifact_id)
        assert artifact is not None
        ref = to_ref(artifact)
    bcz = dest / "capsule.bcz"
    await stack.ctx.artifacts.copy_to_path(ref, bcz)
    return bcz


@pytest.mark.req("FP-14", "FT-09", "FR-24")
async def test_a_reproduction_places_the_oracles_fault_proxies_and_records_their_events(
    stack_factory: Any, short_tmp: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(orch_testkit, "demo_oracle", faulted_oracle)
    runner = FaultRunner()
    async with stack_factory(runner=runner) as stack:
        run_id = await _reproduce(stack)
        run = await stack.run(run_id)
        assert run["verdict"] == Verdict.VERIFIED_REPRODUCTION.value, await stack.explain(run_id)

        # the runner placed the declared proxies at provision time, in every sandbox of the run
        assert runner.placed and all(p == [PROFILE] for p in runner.placed.values())
        # every evaluation ran in a fresh proxy attempt of the declared target only
        assert runner.executed and all(n is not None for _, n in runner.executed)
        assert len({(rt, n) for rt, n in runner.executed}) == len(runner.executed)
        assert {services for _, services in runner.begin_calls} == {("api",)}

        async with stack.ctx.database.session() as session:
            stored = await session.get(Run, run_id)
            assert stored is not None
            report = dict(stored.report or {})
        section = report["fault_proxies"]
        assert [p["target_service"] for p in section] == ["api"]
        entry = section[0]
        assert entry["profile_fingerprint"] == PROFILE.fingerprint()
        assert entry["event_count"] >= 4 and entry["actions"] == {"delayed": entry["event_count"]}
        attempts = entry["evaluation_attempts"]
        assert sum(1 for k in attempts if k.startswith("eval:verify:")) >= 3
        assert len(set(attempts.values())) == len(attempts)
        assert any(k.startswith("eval:negative") for k in attempts)
        async with stack.ctx.database.session() as session:
            artifact = await session.get(Artifact, entry["artifact_id"])
            assert artifact is not None and artifact.media_type == "application/json"

        bcz = await _capsule_file(stack, run_id, short_tmp)
        with zipfile.ZipFile(bcz) as archive:
            names = archive.namelist()
            events_names = [n for n in names if n.endswith("evidence/fault-events-api.json")]
            assert len(events_names) == 1, names
            log = FaultEventLog.model_validate(json.loads(archive.read(events_names[0])))
            assert log.profile_fingerprint == PROFILE.fingerprint() and log.events
            oracle_names = [n for n in names if "/oracle." in f"/{n}" and "negative" not in n]
            assert len(oracle_names) == 1, names
            packaged = OracleSpec.model_validate(yaml.safe_load(archive.read(oracle_names[0])))
            assert packaged.fault_proxies == [PROFILE]
            template = yaml.safe_load(archive.read("app/launch-template.yaml"))
            assert [p["target_service"] for p in template["fault_proxies"]] == ["api"]


@pytest.mark.req("FP-14", "FT-09", "FR-29", "FR-30")
async def test_replay_and_fix_verification_place_the_capsules_fault_proxies_again(
    stack_factory: Any, short_tmp: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(orch_testkit, "demo_oracle", faulted_oracle)
    async with stack_factory(runner=FaultRunner()) as stack:
        run_id = await _reproduce(stack)
        assert (await stack.run(run_id))["verdict"] == Verdict.VERIFIED_REPRODUCTION.value, await stack.explain(run_id)
        bcz = await _capsule_file(stack, run_id, short_tmp)
        bugged = stack.repo.checkout(stack.repo.bugged_sha, short_tmp / "bugged")
        fixed = stack.repo.checkout(stack.repo.fixed_sha, short_tmp / "fixed")

        replay_runner = FaultRunner()
        replay = await replay_capsule(bcz, source=bugged, home=stack.home, runner=replay_runner)
        assert replay.verdict == Verdict.VERIFIED_REPRODUCTION, replay.message
        assert replay_runner.placed and all(p == [PROFILE] for p in replay_runner.placed.values())
        assert replay_runner.executed and all(n is not None for _, n in replay_runner.executed)

        fix_runner = FaultRunner()
        fix = await verify_fix_capsule(bcz, source=fixed, baseline_source=bugged, home=stack.home, runner=fix_runner)
        assert fix.verdict == FixVerdict.VERIFIED_ON_PATCH, fix.message
        assert fix_runner.placed and all(p == [PROFILE] for p in fix_runner.placed.values())
        assert all(n is not None for _, n in fix_runner.executed)


@pytest.mark.req("FP-14", "FT-09", "NFR-06")
async def test_a_backend_without_fault_proxies_fails_the_run_instead_of_dropping_the_faults(
    stack_factory: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(orch_testkit, "demo_oracle", faulted_oracle)
    async with stack_factory(runner=FakeRunner()) as stack:
        run_id = await _reproduce(stack)
        run = await stack.run(run_id)
        assert run["status"] == RunStatus.FAILED.value, await stack.explain(run_id)
        assert run["verdict"] != Verdict.VERIFIED_REPRODUCTION.value
        assert "fault prox" in await stack.explain(run_id)
