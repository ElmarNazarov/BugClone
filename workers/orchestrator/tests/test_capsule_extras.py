# SPDX-License-Identifier: Apache-2.0
"""Capsule packaging extras: experiments of the reproduction (FP-07, FP-14), digests of tag images
(FP-28, INTERFACES 5) and the manifest fields of 0.11 on a capsule built by the worker."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest
from orch_testkit import FakeRunner
from sqlalchemy import select

from bugclone_api.db.models import Artifact, Capsule, Experiment
from bugclone_api.services.artifacts import to_ref
from bugclone_capsule import AdapterRef, FileDigest, ImageRef, PortabilityDocument, SourcePin, dependency_graph
from bugclone_domain.enums import RunProfile, RunStatus, Verdict
from bugclone_domain.ids import new_id
from bugclone_domain.models.app import AppSpec, ServiceSpec
from bugclone_orchestrator.portability import PrerequisiteReport, _check_images
from bugclone_orchestrator.replay import open_capsule
from bugclone_orchestrator.workflow.packaging import pin_image_digests

DIGEST = "sha256:" + "5e" * 32
OTHER = "sha256:" + "a1" * 32


class DigestRunner(FakeRunner):
    """Runner double with the INTERFACES 5 image queries (sync, as a plain method)."""

    def __init__(self, digests: dict[str, str | None], present: set[str] | None = None) -> None:
        super().__init__()
        self.digests = digests
        self.present = present if present is not None else set(digests)

    def image_present(self, ref: str) -> bool:
        return ref in self.present

    async def image_digest(self, ref: str) -> str | None:
        return self.digests.get(ref)


def _doc() -> PortabilityDocument:
    app = AppSpec(
        source={"commit": "0" * 40},
        adapter="fastapi-postgres",
        services=[
            ServiceSpec(name="db", role="target_database", image="postgres:17.5-alpine"),
            ServiceSpec(name="api", role="backend", build_context_ref=".", depends_on=["db"]),
        ],
        database_service="db",
    )
    return PortabilityDocument(
        support_profile_ids=["fastapi-postgres@1/postgresql/local_trusted"],
        run_profile=RunProfile.LOCAL_TRUSTED,
        adapters=[AdapterRef(kind="app", name="fastapi-postgres", version="1")],
        images=[
            ImageRef(service="api", origin="build", build_context=".", dockerfile="Dockerfile"),
            ImageRef(service="db", origin="tag", ref="postgres:17.5-alpine"),
        ],
        source=SourcePin(kind="git_revision", commit="0" * 40),
        dependency_graph=dependency_graph(app, [FileDigest(path="requirements.txt", sha256="cd" * 32)]),
    )


async def _verified_run(stack: Any) -> tuple[str, str, str]:
    project = await stack.project()
    source = await stack.source(project, stack.repo.bugged_sha)
    case = await stack.case(project, source)
    plan_id, _ = await stack.submit_plan(case)
    run_id = await stack.start_run(case, plan_id=plan_id)
    await stack.drain()
    assert (await stack.run(run_id))["verdict"] == Verdict.VERIFIED_REPRODUCTION.value, await stack.explain(run_id)
    return project, case, run_id


@pytest.mark.req("FP-28")
async def test_tag_images_get_their_local_digest_when_the_runner_reports_one(stack_factory: Any) -> None:
    async with stack_factory() as stack:
        _, _, run_id = await _verified_run(stack)
        async with stack.ctx.database.session() as session:
            capsule = (await session.execute(select(Capsule).where(Capsule.run_id == run_id))).scalar_one()
            artifact = await session.get(Artifact, capsule.capsule_artifact_id)
            assert artifact is not None
            ref = to_ref(artifact)
        bundle = open_capsule(await _bcz(stack, ref), stack.home / "jail")
    from bugclone_capsule import CapsuleInputs

    base = CapsuleInputs.model_construct(
        portability=_doc(),
        runtime=bundle.manifest.runtime.model_copy(update={"images": ["postgres:17.5-alpine", "redis:7.4-alpine"]}),
        limitations=[],
    )
    runner = DigestRunner({"postgres:17.5-alpine": f"postgres@{DIGEST}", "redis:7.4-alpine": None})
    pinned, notes = await pin_image_digests(runner, base)
    images = {i.service: i for i in pinned.portability.images}
    assert images["db"].digest == DIGEST and images["db"].origin == "tag"
    assert images["api"].digest is None
    assert pinned.runtime.images == [f"postgres:17.5-alpine@{DIGEST}", "redis:7.4-alpine"]
    assert notes == ["image redis:7.4-alpine: no local digest, the capsule keeps the tag reference"]

    absent, notes = await pin_image_digests(DigestRunner({}, present=set()), base)
    assert absent.portability.images == base.portability.images
    assert all("not present on the packaging host" in n for n in notes) and len(notes) == 2

    unchanged, notes = await pin_image_digests(FakeRunner(), base)
    assert unchanged is base
    assert notes == ["image digests not recorded: the runner offers no image_digest (tag images stay tag-pinned)"]


async def _bcz(stack: Any, ref: Any) -> Path:
    bcz = stack.home / "tmp" / f"{new_id()}.bcz"
    bcz.parent.mkdir(parents=True, exist_ok=True)
    await stack.ctx.artifacts.copy_to_path(ref, bcz)
    return bcz


@pytest.mark.req("FP-28", "FT-24")
async def test_replay_compares_recorded_digests_and_blocks_on_a_different_image() -> None:
    doc = _doc()
    doc = doc.model_copy(update={"images": [doc.images[0], doc.images[1].model_copy(update={"digest": DIGEST})]})
    same = PrerequisiteReport()
    await _check_images(doc, DigestRunner({"postgres:17.5-alpine": f"postgres@{DIGEST}"}), same)
    (check,) = same.checks
    assert check.kind == "image" and check.ok and check.required == DIGEST

    moved = PrerequisiteReport()
    await _check_images(doc, DigestRunner({"postgres:17.5-alpine": f"postgres@{OTHER}"}), moved)
    (check,) = moved.missing
    assert check.remediation == f"pull the recorded image: docker pull postgres:17.5-alpine@{DIGEST}"

    absent = PrerequisiteReport()
    await _check_images(doc, DigestRunner({}, present=set()), absent)
    assert absent.checks == [] and "not present locally" in absent.limitations[0]

    legacy = PrerequisiteReport()
    await _check_images(doc, FakeRunner(), legacy)
    assert legacy.checks == [] and "offers no image_digest" in legacy.limitations[0]


@pytest.mark.req("FP-07", "FP-14", "FP-28", "T-16")
async def test_a_rebuilt_capsule_packages_the_experiments_of_its_run(stack_factory: Any) -> None:
    """Experiments of the reproduction (their result names the run) go into the capsule as evidence
    with ``manifest.experiments``; the manifest also carries the portability document."""
    async with stack_factory() as stack:
        project, case, run_id = await _verified_run(stack)
        principal = await stack.ctx.service_principal_id()
        result = {
            "experiment_id": "placeholder",
            "case_id": case,
            "run_ids": [run_id],
            "kind": "flaky_repeat",
            "profile_fingerprint": "sha256:" + "22" * 32,
            "strict_verdict": "VERIFIED_REPRODUCTION",
            "match_count": 5,
            "sample_count": 5,
            "confidence_interval": [0.57, 1.0],
        }
        ids = [new_id(), new_id(), new_id()]
        async with stack.ctx.database.transaction() as session:
            for experiment_id, runs, status in (
                (ids[0], [run_id], RunStatus.COMPLETED),
                (ids[1], ["another-run"], RunStatus.COMPLETED),
                (ids[2], [run_id], RunStatus.FAILED),
            ):
                session.add(
                    Experiment(
                        id=experiment_id,
                        project_id=project,
                        case_id=case,
                        kind="flaky_repeat",
                        status=status,
                        spec={"kind": "flaky_repeat", "attempts": 5},
                        result={**result, "experiment_id": experiment_id, "run_ids": runs},
                        idempotency_key=f"bctest-{experiment_id}",
                        request_hash="sha256:" + "33" * 32,
                        created_by=principal,
                    )
                )
        out = await stack.post(f"/runs/{run_id}/capsules", {"idempotency_key": f"bctest-{new_id()}"})
        await stack.drain()
        async with stack.ctx.database.session() as session:
            capsule = await session.get(Capsule, out["id"])
            assert capsule is not None and capsule.capsule_artifact_id, out
            artifact = await session.get(Artifact, capsule.capsule_artifact_id)
            assert artifact is not None
            ref = to_ref(artifact)
        bundle = open_capsule(await _bcz(stack, ref), stack.home / "jail2")
        manifest = bundle.manifest
        assert [e.experiment_id for e in manifest.experiments] == [ids[0]]
        (packaged,) = manifest.experiments
        assert packaged.result_path == f"evidence/experiments/{ids[0]}.json"
        assert packaged.strict_verdict == "VERIFIED_REPRODUCTION" and packaged.sample_count == 5
        stored = json.loads((bundle.root / "evidence" / "experiments" / f"{ids[0]}.json").read_text("utf-8"))
        assert stored["run_ids"] == [run_id]
        assert manifest.portability is not None
        assert manifest.portability.model_dump(mode="json") == bundle.portability.model_dump(mode="json")
        assert any("offers no image_digest" in item for item in manifest.limitations)


@pytest.mark.security
@pytest.mark.req("FR-33", "T-10")
async def test_a_capsule_of_a_run_whose_gate_blocked_is_marked_blocked(
    stack_factory: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Regression (BugCloneBench order-overshipment--seed-11): the leak gate blocked the run's capsule
    (approved reference rows), a later capsule request failed in the provisional build with
    PolicyDeniedError before the capsule row was updated, and the capsule stayed NOT_RUN: a client
    waiting for the export waited until its own timeout. The capsule is now marked BLOCKED."""
    import bugclone_privacy
    from bugclone_domain.enums import CapsuleVerificationState, ExportGate

    real_gate = bugclone_privacy.leak_gate

    def blocking_gate(*args: Any, **kwargs: Any) -> Any:
        return real_gate(*args, **kwargs).model_copy(update={"gate": ExportGate.BLOCKED})

    monkeypatch.setattr(bugclone_privacy, "leak_gate", blocking_gate)
    async with stack_factory() as stack:
        _, _, run_id = await _verified_run(stack)
        report = await stack.get(f"/runs/{run_id}/report")
        assert any("blocked the capsule" in note for note in report["limitations"]), report["limitations"]
        out = await stack.post(f"/runs/{run_id}/capsules", {"idempotency_key": f"bctest-{new_id()}"})
        await stack.drain()
        async with stack.ctx.database.session() as session:
            capsule = await session.get(Capsule, out["id"])
            assert capsule is not None and capsule.capsule_artifact_id is None
            assert capsule.export_gate == ExportGate.BLOCKED
            assert capsule.verification_state == CapsuleVerificationState.BLOCKED
