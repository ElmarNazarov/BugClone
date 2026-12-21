# SPDX-License-Identifier: Apache-2.0
"""0.11 manifest fields filled by the builder: ``portability`` (the same document as
``app/portability.json``), ``negative_control_oracle_path`` and packaged ``experiments``."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest

from bugclone_capsule import (
    PORTABILITY_FILE,
    AdapterRef,
    FileDigest,
    FixtureSet,
    PackagedExperiment,
    PortabilityDocument,
    SourcePin,
    build_capsule,
    dependency_graph,
    image_ref,
    inspect_capsule,
    read_manifest_file,
    support_profile_id,
    write_bcz,
)
from bugclone_domain.enums import RunProfile
from bugclone_domain.models.app import AppSpec, ServiceSpec
from bugclone_domain.models.capsule import CapsuleManifest, ExperimentSummary

FAULT_FP = "sha256:" + "0f" * 32


def _document() -> PortabilityDocument:
    app = AppSpec(
        source={"commit": "0123456789abcdef0123456789abcdef01234567"},
        adapter="fastapi-postgres",
        services=[
            ServiceSpec(name="db", role="target_database", image="postgres:17.2-alpine"),
            ServiceSpec(name="api", role="backend", build_context_ref=".", depends_on=["db"]),
        ],
        database_service="db",
    )
    return PortabilityDocument(
        support_profile_ids=[support_profile_id("fastapi-postgres", "1", "postgresql", RunProfile.LOCAL_TRUSTED)],
        run_profile=RunProfile.LOCAL_TRUSTED,
        adapters=[AdapterRef(kind="app", name="fastapi-postgres", version="1")],
        images=[image_ref(s) for s in app.services],
        source=SourcePin(kind="git_revision", commit="0123456789abcdef0123456789abcdef01234567"),
        dependency_graph=dependency_graph(app),
        fixture_sets=[
            FixtureSet(datastore="db", engine="postgresql", files=[FileDigest(path="fixtures/synthetic-data.sql")])
        ],
    )


def _experiment(experiment_id: str, *, kind: str = "flaky_repeat", events: bytes | None = None) -> PackagedExperiment:
    summary = ExperimentSummary(
        experiment_id=experiment_id,
        kind=kind,  # type: ignore[arg-type]
        strict_verdict="VERIFIED_REPRODUCTION",
        match_count=4,
        sample_count=5,
        confidence_interval=(0.38, 0.96),
        profile_fingerprint="sha256:" + "11" * 32,
        fault_profile_fingerprint=FAULT_FP if events is not None else None,
        result_path="ignored/by/the/builder.json",
    )
    result = {"experiment_id": experiment_id, "kind": kind, "match_count": 4, "sample_count": 5}
    return PackagedExperiment(summary=summary, result=result, fault_events=events)


@pytest.mark.req("FP-28", "FP-07", "FP-14", "T-16")
def test_the_manifest_carries_portability_the_negative_oracle_and_experiments(
    tmp_path: Path, make_capsule_inputs: Any
) -> None:
    events = json.dumps({"schema_version": "bugclone.fault-events.v1", "events": []}).encode()
    inputs = make_capsule_inputs(
        portability=_document(),
        negative_control_files={"oracle.json": b'{"oracle_id": "negative"}\n'},
        experiments=[_experiment("exp01"), _experiment("exp02", kind="fault_injection", events=events)],
    )
    out = tmp_path / "cap"
    manifest = build_capsule(out_dir=out, inputs=inputs)
    listed = {f.path: f for f in manifest.files}

    assert manifest.portability is not None
    stored = json.loads((out / "app" / "portability.json").read_text(encoding="utf-8"))
    assert manifest.portability.model_dump(mode="json") == stored
    assert PORTABILITY_FILE in listed

    assert manifest.negative_control_oracle_path == "tests/negative-control/oracle.json"
    assert manifest.negative_control_oracle_path in listed

    by_id = {e.experiment_id: e for e in manifest.experiments}
    assert by_id["exp01"].result_path == "evidence/experiments/exp01.json"
    assert by_id["exp01"].fault_events_path is None
    assert by_id["exp02"].fault_events_path == "evidence/experiments/exp02.fault-events.json"
    assert by_id["exp02"].fault_profile_fingerprint == FAULT_FP
    for item in manifest.experiments:
        for path in (item.result_path, item.fault_events_path):
            if path is not None:
                assert listed[path].role == "evidence" and not listed[path].executable
    assert (out / "evidence" / "experiments" / "exp02.fault-events.json").read_bytes() == events
    assert "exp02` fault_injection: VERIFIED_REPRODUCTION (4/5 matched)" in (out / "README.md").read_text("utf-8")

    reread = read_manifest_file(out)
    assert reread == manifest and CapsuleManifest.model_validate(reread.model_dump(mode="json")) == manifest
    report = inspect_capsule(out)
    assert report.valid, report.issues
    assert any(r.startswith("Packaged experiments: flaky_repeat:VERIFIED_REPRODUCTION") for r in report.requirements)
    bcz = tmp_path / "cap.bcz"
    write_bcz(out, bcz)
    assert inspect_capsule(bcz).valid


@pytest.mark.req("FP-28", "T-16")
def test_capsules_without_the_new_inputs_keep_the_previous_manifest_shape(
    tmp_path: Path, make_capsule_inputs: Any
) -> None:
    manifest = build_capsule(out_dir=tmp_path / "cap", inputs=make_capsule_inputs())
    data = json.loads((tmp_path / "cap" / "manifest.json").read_text(encoding="utf-8"))
    assert manifest.portability is None and manifest.negative_control_oracle_path is None
    assert manifest.experiments == []
    assert not {"portability", "negative_control_oracle_path", "experiments"} & set(data)


@pytest.mark.req("FP-28", "T-16")
def test_a_manifest_portability_that_differs_from_the_document_fails_inspection(
    tmp_path: Path, make_capsule_inputs: Any
) -> None:
    out = tmp_path / "cap"
    build_capsule(out_dir=out, inputs=make_capsule_inputs(portability=_document()))
    path = out / "app" / "portability.json"
    doc = json.loads(path.read_text(encoding="utf-8"))
    doc["runner_image"] = "bugclone/runner:other"
    path.write_bytes((json.dumps(doc, indent=2, sort_keys=True) + "\n").encode())
    report = inspect_capsule(out)
    codes = {i.code for i in report.issues}
    assert not report.valid
    assert "PORTABILITY_MISMATCH" in codes and codes & {"HASH_MISMATCH", "SIZE_MISMATCH"}


@pytest.mark.req("FP-07", "T-16")
def test_experiment_ids_must_be_safe_file_names() -> None:
    with pytest.raises(ValueError):
        _experiment("../escape")
