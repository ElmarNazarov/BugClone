# SPDX-License-Identifier: Apache-2.0
"""Portable multi-runtime capsule document (FP-28): written, hashed, inspected, refused when inconsistent."""

from __future__ import annotations

import hashlib
import json
from pathlib import Path
from typing import Any

import pytest

from bugclone_capsule import (
    PORTABILITY_FILE,
    AdapterRef,
    DevicePrerequisite,
    EventScript,
    FileDigest,
    FixtureSet,
    PortabilityDocument,
    SourcePin,
    build_capsule,
    dependency_graph,
    image_ref,
    inspect_capsule,
    lockfile_digests,
    read_portability,
    support_profile_id,
    write_bcz,
)
from bugclone_capsule.models import ExtraFile
from bugclone_domain.enums import RunProfile
from bugclone_domain.errors import ValidationFailedError
from bugclone_domain.models.app import AppSpec, ServiceSpec

DIGEST = "sha256:" + "ab" * 32


def _app() -> AppSpec:
    return AppSpec(
        source={"commit": "0123456789abcdef0123456789abcdef01234567"},
        adapter="fastapi-postgres",
        services=[
            ServiceSpec(name="db", role="target_database", image=f"postgres@{DIGEST}"),
            ServiceSpec(name="cache", role="dependency", image="redis:7.4-alpine"),
            ServiceSpec(name="api", role="backend", build_context_ref=".", depends_on=["db", "cache"]),
        ],
        database_service="db",
    )


def _document(**overrides: Any) -> PortabilityDocument:
    app = _app()
    base: dict[str, Any] = {
        "support_profile_ids": [support_profile_id("fastapi-postgres", "1", "postgresql", RunProfile.LOCAL_TRUSTED)],
        "run_profile": RunProfile.LOCAL_TRUSTED,
        "adapters": [
            AdapterRef(kind="app", name="fastapi-postgres", version="1"),
            AdapterRef(kind="datastore", name="postgresql", version="1.0.0"),
        ],
        "images": [image_ref(s) for s in app.services],
        "runner_image": "bugclone/runner:dev",
        "source": SourcePin(kind="git_revision", commit="0123456789abcdef0123456789abcdef01234567"),
        "dependency_graph": dependency_graph(app, [FileDigest(path="requirements.txt", sha256="cd" * 32)]),
        "fixture_sets": [
            FixtureSet(
                datastore="db",
                engine="postgresql",
                adapter_version="1.0.0",
                files=[FileDigest(path="fixtures/schema.sql"), FileDigest(path="fixtures/synthetic-data.sql")],
            )
        ],
    }
    base.update(overrides)
    return PortabilityDocument.model_validate(base)


@pytest.mark.req("FP-28")
def test_image_refs_and_the_dependency_graph_are_exact() -> None:
    app = _app()
    refs = {r.service: r for r in (image_ref(s) for s in app.services)}
    assert refs["db"].origin == "digest" and refs["db"].digest == DIGEST
    assert refs["cache"].origin == "tag" and refs["cache"].digest is None
    assert refs["api"].origin == "build" and refs["api"].build_context == "." and refs["api"].dockerfile == "Dockerfile"
    graph = dependency_graph(app)
    assert graph.start_order.index("db") < graph.start_order.index("api")
    assert graph.start_order.index("cache") < graph.start_order.index("api")
    cyclic = app.model_copy(
        update={
            "services": [
                ServiceSpec(name="a", role="backend", image="x:1", depends_on=["b"]),
                ServiceSpec(name="b", role="backend", image="y:1", depends_on=["a"]),
            ]
        }
    )
    with pytest.raises(ValidationFailedError):
        dependency_graph(cyclic)


@pytest.mark.req("FP-28", "FT-24")
def test_the_document_is_listed_hashed_and_its_files_resolved(tmp_path: Path, make_capsule_inputs: Any) -> None:
    event = json.dumps({"plan": {"plan_id": "carrier-events", "events": []}}).encode()
    inputs = make_capsule_inputs(
        portability=_document(
            event_scripts=[EventScript(id="carrier-events", file=FileDigest(path="tests/events-carrier.json"))],
            device_prerequisites=[
                DevicePrerequisite(
                    profile_id="pixel-7-api-34",
                    platform="android",
                    os_version="14",
                    automation_driver="uiautomator2",
                    host_tools=["adb", "emulator"],
                )
            ],
        ),
        extra_files=[ExtraFile(directory="tests", name="events-carrier.json", content=event)],
    )
    out = tmp_path / "cap"
    manifest = build_capsule(out_dir=out, inputs=inputs)
    listed = {f.path: f for f in manifest.files}
    assert listed[PORTABILITY_FILE].role == "other"
    assert manifest.runtime.support_profile_ids == ["fastapi-postgres@1/postgresql/local_trusted"]
    doc = read_portability(out)
    assert doc is not None and doc.requires_model_provider is False
    digests = {f.path: f.sha256 for f in doc.capsule_files()}
    assert digests["fixtures/schema.sql"] == listed["fixtures/schema.sql"].sha256
    assert digests["tests/events-carrier.json"] == hashlib.sha256(event).hexdigest()
    report = inspect_capsule(out)
    assert report.valid, report.issues
    assert any(r.startswith("Support profiles: fastapi-postgres@1") for r in report.requirements)
    assert any("host tools: adb, emulator" in r for r in report.requirements)
    bcz = tmp_path / "cap.bcz"
    write_bcz(out, bcz)
    assert inspect_capsule(bcz).valid


@pytest.mark.req("FP-28", "T-16")
def test_a_tampered_document_or_named_file_fails_inspection(tmp_path: Path, make_capsule_inputs: Any) -> None:
    out = tmp_path / "cap"
    build_capsule(out_dir=out, inputs=make_capsule_inputs(portability=_document()))
    path = out / "app" / "portability.json"
    doc = json.loads(path.read_text(encoding="utf-8"))
    doc["fixture_sets"][0]["files"][0]["sha256"] = "00" * 32
    path.write_bytes((json.dumps(doc, indent=2, sort_keys=True) + "\n").encode())
    report = inspect_capsule(out)
    codes = {i.code for i in report.issues}
    assert not report.valid
    assert "HASH_MISMATCH" in codes  # the document itself is covered by the manifest
    assert "PORTABILITY_DIGEST_MISMATCH" in codes


@pytest.mark.req("FP-28")
def test_documents_naming_absent_files_or_contradicting_the_runtime_are_refused(
    tmp_path: Path, make_capsule_inputs: Any
) -> None:
    missing = _document(
        fixture_sets=[FixtureSet(datastore="db", engine="postgresql", files=[FileDigest(path="fixtures/none.sql")])]
    )
    with pytest.raises(ValidationFailedError):
        build_capsule(out_dir=tmp_path / "a", inputs=make_capsule_inputs(portability=missing))
    with pytest.raises(ValidationFailedError):
        build_capsule(
            out_dir=tmp_path / "b", inputs=make_capsule_inputs(portability=_document(run_profile=RunProfile.HARDENED))
        )


@pytest.mark.req("FP-28")
def test_lockfile_digests_cover_build_contexts_only(tmp_path: Path) -> None:
    (tmp_path / "requirements.txt").write_bytes(b"fastapi==0.115.0\n")
    (tmp_path / "web").mkdir()
    (tmp_path / "web" / "package-lock.json").write_bytes(b"{}\n")
    (tmp_path / "other").mkdir()
    (tmp_path / "other" / "poetry.lock").write_bytes(b"x\n")
    app = _app().model_copy(
        update={
            "services": [
                *_app().services,
                ServiceSpec(name="web", role="frontend", build_context_ref="web"),
            ]
        }
    )
    digests = lockfile_digests(tmp_path, app)
    assert [d.path for d in digests] == ["requirements.txt", "web/package-lock.json"]
    assert digests[0].sha256 == hashlib.sha256(b"fastapi==0.115.0\n").hexdigest()
    (tmp_path / "requirements.txt").write_bytes(b"fastapi==0.115.0\r\n")
    assert lockfile_digests(tmp_path, app)[0].sha256 == digests[0].sha256, "CRLF checkouts match"
    (tmp_path / "requirements.txt").write_bytes(b"fastapi==0.116.0\n")
    assert lockfile_digests(tmp_path, app)[0].sha256 != digests[0].sha256
