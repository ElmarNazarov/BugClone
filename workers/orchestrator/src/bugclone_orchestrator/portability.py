# SPDX-License-Identifier: Apache-2.0
"""FP-28 / FT-24: the portability document of a packaged run and its exact checks before a replay.

Packaging (:func:`capsule_portability`) records what the run was verified on: the support profile, the
app and datastore adapters with their exact versions, every image reference, the source snapshot, the
service dependency graph with the digests of the dependency lockfiles, and the fixture set of the
PostgreSQL database service.

Replay (:func:`check_prerequisites`) checks every prerequisite of the document on the replaying host
*before* anything runs and returns typed results; a missing or different prerequisite blocks the
replay with a remediation instead of a simulated or approximate result. Replay never calls a model.
"""

from __future__ import annotations

import inspect
import json
import shutil
from collections.abc import Iterable
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from bugclone_capsule import (
    AdapterRef,
    FileDigest,
    FixtureSet,
    PortabilityDocument,
    SourcePin,
    dependency_graph,
    image_ref,
    lockfile_digests,
    support_profile_id,
)
from bugclone_domain.enums import RunProfile, SupportLevel
from bugclone_domain.errors import IntegrityError
from bugclone_domain.models.app import AppSpec
from bugclone_domain.models.platform import EventPlanBinding
from bugclone_orchestrator.logs import get_logger
from bugclone_orchestrator.models import PrerequisiteCheck
from bugclone_orchestrator.workflow.target import is_postgres

log = get_logger("portability")
POSTGRES = "postgresql"
SCHEMA_FILE = "fixtures/schema.sql"
FIXTURE_FILE = "fixtures/synthetic-data.sql"
NEGATIVE_FILE = "tests/negative-control/synthetic-data.sql"
HOST_COMPONENTS: dict[RunProfile, tuple[str, ...]] = {
    RunProfile.LOCAL_TRUSTED: ("docker-engine", "docker-compose", "runner-image"),
    RunProfile.HARDENED: ("docker-engine", "docker-compose", "runner-image", "runsc"),
}


@dataclass
class PrerequisiteReport:
    checks: list[PrerequisiteCheck] = field(default_factory=list)
    limitations: list[str] = field(default_factory=list)
    event_plans: dict[str, EventPlanBinding] = field(default_factory=dict)

    @property
    def missing(self) -> list[PrerequisiteCheck]:
        return [c for c in self.checks if not c.ok]

    def add(self, **values: Any) -> None:
        self.checks.append(PrerequisiteCheck(**values))


# ------------------------------------------------------------------------------------------ packaging
def datastore_versions() -> dict[str, str]:
    from bugclone_datastores import list_datastore_adapters

    return {m.name: m.version for m in list_datastore_adapters()}


def capsule_portability(
    *,
    app: AppSpec,
    app_dir: Path | None,
    profile: RunProfile,
    runner_image: str | None,
    source_kind: str,
    commit: str | None,
    snapshot_sha256: str | None,
    subdir: str | None,
    with_dataset: bool,
    with_negative: bool,
) -> PortabilityDocument:
    """The portability document of a capsule built from a verified run of ``app``."""
    engine = POSTGRES if is_postgres(app) else None
    adapters = [AdapterRef(kind="app", name=app.adapter, version=app.adapter_version)]
    fixture_sets: list[FixtureSet] = []
    if engine is not None:
        version = datastore_versions().get(engine)
        if version is not None:
            adapters.append(AdapterRef(kind="datastore", name=engine, version=version))
        if with_dataset and app.database_service:
            files = [FileDigest(path=SCHEMA_FILE), FileDigest(path=FIXTURE_FILE)]
            if with_negative:
                files.append(FileDigest(path=NEGATIVE_FILE))
            fixture_sets.append(
                FixtureSet(datastore=app.database_service, engine=engine, adapter_version=version, files=files)
            )
    lockfiles = lockfile_digests(app_dir, app) if app_dir is not None and app_dir.is_dir() else []
    return PortabilityDocument(
        support_profile_ids=[support_profile_id(app.adapter, app.adapter_version, engine, profile)],
        run_profile=profile,
        adapters=adapters,
        images=[image_ref(s) for s in sorted(app.services, key=lambda s: s.name)],
        runner_image=runner_image,
        source=SourcePin(
            kind=source_kind,
            commit=commit,
            snapshot_sha256=snapshot_sha256,
            subdir=subdir,
            requires_authorized_checkout=True,
        ),
        dependency_graph=dependency_graph(app, lockfiles),
        fixture_sets=fixture_sets,
        host_requirements=list(HOST_COMPONENTS.get(profile, HOST_COMPONENTS[RunProfile.LOCAL_TRUSTED])),
    )


# ------------------------------------------------------------------------------------------ replay
def installed_adapters() -> dict[tuple[str, str], set[str]]:
    """``(kind, name) -> versions`` of every adapter this host can load (built-ins and plug-ins)."""
    from bugclone_adapters_apps import list_app_adapters

    out: dict[tuple[str, str], set[str]] = {}
    for m in list_app_adapters():
        out.setdefault(("app", m.name), set()).add(m.version)
    for name, version in datastore_versions().items():
        out.setdefault(("datastore", name), set()).add(version)
    try:
        from bugclone_adapter_sdk import AdapterRegistry

        registry = AdapterRegistry()
        registry.discover()
        for m in registry.manifests(active_only=True):
            kind = str(getattr(m.kind, "value", m.kind)).lower()
            out.setdefault((kind, m.name), set()).add(m.version)
    except Exception as exc:  # a broken plug-in must not hide the built-ins
        log.info("adapter registry unavailable", extra={"error": type(exc).__name__})
    return out


def _check_adapters(doc: PortabilityDocument, report: PrerequisiteReport) -> None:
    installed = installed_adapters()
    for adapter in doc.adapters:
        versions = installed.get((adapter.kind, adapter.name), set())
        ok = adapter.version in versions
        report.add(
            kind="adapter",
            name=f"{adapter.kind}:{adapter.name}",
            required=adapter.version,
            found=", ".join(sorted(versions)) or None,
            ok=ok,
            remediation=None
            if ok
            else f"install the {adapter.kind} adapter {adapter.name} version {adapter.version} on this host",
        )


def _check_profiles(doc: PortabilityDocument, app: AppSpec, profile: RunProfile, report: PrerequisiteReport) -> None:
    engine = POSTGRES if is_postgres(app) else None
    host_id = support_profile_id(app.adapter, app.adapter_version, engine, doc.run_profile)
    for wanted in doc.support_profile_ids:
        ok = wanted == host_id
        report.add(
            kind="support_profile",
            name=wanted,
            required=wanted,
            found=host_id,
            ok=ok,
            remediation=None if ok else "replay the capsule with the adapter set it was verified on",
        )
    if profile != doc.run_profile:
        report.limitations.append(
            f"replayed under the {profile.value} profile; the capsule was verified under {doc.run_profile.value}"
        )


async def _check_host(doc: PortabilityDocument, runner: Any, profile: RunProfile, report: PrerequisiteReport) -> None:
    preflight = getattr(runner, "preflight", None)
    if preflight is None:
        report.limitations.append("host requirements were not checked: the runner offers no preflight")
        return
    reports = {r.component: r for r in await preflight()}
    wanted = list(dict.fromkeys([*doc.host_requirements, *HOST_COMPONENTS.get(profile, ())]))
    # preflight stops early when the CLI or the engine is missing; later components carry that blocker
    blocker = next(
        (
            r
            for r in (reports.get("docker-cli"), reports.get("docker-engine"))
            if r is not None and r.level != SupportLevel.SUPPORTED
        ),
        None,
    )
    for component in wanted:
        found = reports.get(component)
        if found is None and blocker is not None:
            report.add(
                kind="host",
                name=component,
                required="supported",
                found=f"not checked ({blocker.component}: {blocker.level.value})",
                ok=False,
                remediation=blocker.remediation,
            )
            continue
        ok = found is not None and found.level == SupportLevel.SUPPORTED
        report.add(
            kind="host",
            name=component,
            required="supported",
            found=found.level.value if found is not None else None,
            ok=ok,
            remediation=None if ok else (found.remediation if found is not None else f"provide {component}"),
        )


def _check_source(
    doc: PortabilityDocument,
    manifest_snapshot: str | None,
    app: AppSpec,
    app_dir: Path,
    source_verified: bool,
    report: PrerequisiteReport,
) -> None:
    pinned = doc.source.snapshot_sha256
    if pinned and manifest_snapshot and pinned != manifest_snapshot:
        raise IntegrityError("the portability document and the manifest name different source snapshots")
    if pinned:
        report.add(
            kind="source",
            name="snapshot",
            required=pinned,
            found=pinned if source_verified else "unverified directory",
            ok=True,
            remediation=None,
        )
        if not source_verified:
            report.limitations.append(
                "the source is an explicit directory: its snapshot hash was not verified, only its lockfiles"
            )
    recorded = {f.path: f.sha256 for f in doc.dependency_graph.lockfiles}
    present = {f.path: f.sha256 for f in lockfile_digests(app_dir, app)}
    for path in sorted(set(recorded) | set(present)):
        ok = recorded.get(path) == present.get(path)
        report.add(
            kind="lockfile",
            name=path,
            required=recorded.get(path) or "absent",
            found=present.get(path) or "absent",
            ok=ok,
            remediation=None
            if ok
            else "use the source revision the capsule was built from (dependency lockfile differs)",
        )
    graph = dependency_graph(app, doc.dependency_graph.lockfiles)
    same = graph.services == doc.dependency_graph.services and graph.start_order == doc.dependency_graph.start_order
    report.add(
        kind="dependency_graph",
        name="services",
        required=" > ".join(doc.dependency_graph.start_order),
        found=" > ".join(graph.start_order),
        ok=same,
        remediation=None
        if same
        else "the capsule's AppSpec and its portability document disagree; rebuild the capsule",
    )
    for image in doc.images:
        if image.origin == "tag" and image.digest is None:
            report.limitations.append(
                f"image of service {image.service} is tag-pinned ({image.ref}), not digest-pinned"
            )


async def _check_images(doc: PortabilityDocument, runner: Any, report: PrerequisiteReport) -> None:
    """A tag image whose digest was recorded at packaging must resolve to the same local digest
    (INTERFACES 5: ``DockerRunner.image_digest`` / ``image_present``, used when the runner offers them)."""
    recorded = [i for i in doc.images if i.origin != "build" and i.digest and i.ref]
    if not recorded:
        return
    image_digest = getattr(runner, "image_digest", None)
    image_present = getattr(runner, "image_present", None)
    if image_digest is None:
        report.limitations.append("recorded image digests were not compared: the runner offers no image_digest")
        return
    for image in recorded:
        ref = str(image.ref)
        present = await _maybe_await(image_present(ref)) if image_present is not None else True
        local = await _maybe_await(image_digest(ref)) if present else None
        if local is None:
            report.limitations.append(
                f"image {ref} of service {image.service} is not present locally; the runner obtains it at launch"
            )
            continue
        ok = str(image.digest) in str(local)
        report.add(
            kind="image",
            name=image.service,
            required=str(image.digest),
            found=str(local)[:200],
            ok=ok,
            remediation=None if ok else f"pull the recorded image: docker pull {ref.split('@', 1)[0]}@{image.digest}",
        )


async def _maybe_await(value: Any) -> Any:
    return await value if inspect.isawaitable(value) else value


def _check_fixture_sets(doc: PortabilityDocument, app: AppSpec, report: PrerequisiteReport) -> None:
    for fixture_set in doc.fixture_sets:
        loadable = fixture_set.engine == POSTGRES and fixture_set.datastore == app.database_service and is_postgres(app)
        report.add(
            kind="fixture_set",
            name=f"{fixture_set.datastore}:{fixture_set.engine}",
            required=", ".join(f.path for f in fixture_set.files),
            found="loadable" if loadable else "no loader",
            ok=loadable,
            remediation=None
            if loadable
            else (
                "capsule replay loads fixtures only into the application's PostgreSQL database service; "
                f"replay the {fixture_set.engine} fixture set on the BugClone host that reproduced it"
            ),
        )


def _load_events(doc: PortabilityDocument, root: Path, report: PrerequisiteReport) -> None:
    for script in doc.event_scripts:
        path = root.joinpath(*script.file.path.split("/"))
        try:
            binding = EventPlanBinding.model_validate(json.loads(path.read_text(encoding="utf-8")))
        except (OSError, ValueError):
            report.add(
                kind="event",
                name=script.id,
                required="bugclone EventPlanBinding",
                found="unreadable",
                ok=False,
                remediation="rebuild the capsule: the event script is not a valid EventPlanBinding",
            )
            continue
        report.event_plans[script.id] = binding
        report.add(kind="event", name=script.id, required=script.protocol, found=binding.protocol, ok=True)


def _check_devices(doc: PortabilityDocument, report: PrerequisiteReport, which: Any) -> None:
    for device in doc.device_prerequisites:
        missing = [tool for tool in device.host_tools if which(tool) is None]
        found = "tools present" if not missing else "missing: " + ", ".join(missing)
        report.add(
            kind="device",
            name=device.profile_id,
            required=f"{device.platform} {device.os_version} via {device.automation_driver}",
            found=f"{found}; capsule replay has no device runner",
            ok=False,
            remediation=(
                "replay device capsules through the device adapter on a host with "
                + (", ".join(device.host_tools) or "the device toolchain")
                + " (the local capsule replay drives HTTP and browser actions only)"
            ),
        )


async def check_prerequisites(
    doc: PortabilityDocument,
    *,
    root: Path,
    app: AppSpec,
    app_dir: Path,
    manifest_snapshot: str | None,
    source_verified: bool,
    runner: Any,
    profile: RunProfile,
    which: Any = shutil.which,
) -> PrerequisiteReport:
    """Check every prerequisite of ``doc`` on this host (nothing is executed in a sandbox)."""
    report = PrerequisiteReport()
    _check_adapters(doc, report)
    _check_profiles(doc, app, profile, report)
    await _check_host(doc, runner, profile, report)
    _check_source(doc, manifest_snapshot, app, app_dir, source_verified, report)
    await _check_images(doc, runner, report)
    _check_fixture_sets(doc, app, report)
    _load_events(doc, root, report)
    _check_devices(doc, report, which)
    return report


def summarize_missing(missing: Iterable[PrerequisiteCheck]) -> str:
    return "; ".join(f"{c.kind} {c.name}: needs {c.required}, found {c.found or 'nothing'}" for c in missing)
