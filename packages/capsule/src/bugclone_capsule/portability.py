# SPDX-License-Identifier: Apache-2.0
"""Portable multi-runtime capsule document (FP-28, FT-24): ``app/portability.json``.

``CapsuleManifest`` (``bugclone.capsule.v1``) carries the runtime profile, image list, adapter name and
version. Everything else a replay on another host needs to check *before* it executes anything lives in
this signed-by-hash extension document (``bugclone.portability.v1``):

* support-profile ids (adapter + datastore + run profile combinations the capsule was verified on);
* every adapter with its exact version (app, datastore, dependency, device);
* every service image reference: digest-pinned, tag or built from the source snapshot (context and
  Dockerfile, which the snapshot hash fixes);
* the source snapshot hash, commit and sub-directory;
* the service dependency graph with a start order and the digests of dependency lockfiles;
* fixture sets per datastore service (capsule files and their digests);
* event scripts (``EventPlanBinding`` JSON files inside the capsule);
* device prerequisites (platform, OS, driver and the host tools they need);
* host requirements and ``requires_model_provider = false`` (replay never calls a model).

The builder resolves the digests of the capsule files the document names, so a document can only
refer to files that are really in the capsule. The file itself is listed in ``manifest.json`` (role
``other``) and therefore covered by the manifest hash and the optional signature.
"""

from __future__ import annotations

import json
import re
from collections.abc import Iterable, Mapping
from pathlib import Path
from typing import Final, Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator

from bugclone_capsule.layout import path_problem
from bugclone_domain.enums import RunProfile
from bugclone_domain.errors import IntegrityError, ValidationFailedError
from bugclone_domain.models.app import AppSpec, ServiceSpec

PORTABILITY_SCHEMA: Final = "bugclone.portability.v1"
PORTABILITY_FILE: Final = "app/portability.json"
_DIGEST = re.compile(r"@(sha256:[0-9a-f]{64})$")
_HEX = re.compile(r"^[0-9a-f]{64}$")
#: Dependency lockfiles whose digests pin a service build (looked up in each build context).
LOCKFILE_NAMES: tuple[str, ...] = (
    "requirements.txt",
    "requirements.lock",
    "poetry.lock",
    "uv.lock",
    "Pipfile.lock",
    "package-lock.json",
    "pnpm-lock.yaml",
    "yarn.lock",
    "go.sum",
    "Cargo.lock",
    "Gemfile.lock",
    "composer.lock",
)


class _Model(BaseModel):
    model_config = ConfigDict(extra="forbid")


class FileDigest(_Model):
    path: str = Field(min_length=1, max_length=240, description="Capsule path, or source path for lockfiles")
    sha256: str | None = Field(default=None, description="Lower-case hex; filled by the builder for capsule files")

    @field_validator("sha256")
    @classmethod
    def _hex(cls, v: str | None) -> str | None:
        if v is not None and not _HEX.match(v):
            raise ValueError("sha256 must be 64 lower-case hex characters")
        return v


class AdapterRef(_Model):
    kind: Literal["app", "datastore", "dependency", "device"]
    name: str = Field(min_length=1, max_length=100)
    version: str = Field(min_length=1, max_length=64)


class ImageRef(_Model):
    service: str
    origin: Literal["digest", "tag", "build"]
    ref: str | None = Field(default=None, description="Image reference as declared")
    digest: str | None = Field(default=None, description="sha256:<hex> when the reference is digest-pinned")
    build_context: str | None = None
    dockerfile: str | None = None


class SourcePin(_Model):
    kind: str
    commit: str | None = None
    snapshot_sha256: str | None = None
    subdir: str | None = None
    requires_authorized_checkout: bool = True


class ServiceNode(_Model):
    name: str
    role: str
    depends_on: list[str] = Field(default_factory=list)


class DependencyGraph(_Model):
    services: list[ServiceNode] = Field(default_factory=list)
    start_order: list[str] = Field(default_factory=list)
    lockfiles: list[FileDigest] = Field(default_factory=list)


class FixtureSet(_Model):
    datastore: str = Field(description="Service name of the datastore")
    engine: str = Field(description="Canonical engine name, e.g. postgresql, mongodb, redis")
    adapter_version: str | None = None
    files: list[FileDigest] = Field(min_length=1)


class EventScript(_Model):
    id: str = Field(min_length=1, max_length=100)
    protocol: str = "http"
    file: FileDigest


class DevicePrerequisite(_Model):
    profile_id: str
    platform: Literal["android", "ios", "electron"]
    os_version: str
    automation_driver: str
    image_ref: str | None = None
    host_tools: list[str] = Field(default_factory=list, description="Executables the host must provide")


class PortabilityDocument(_Model):
    schema_version: Literal["bugclone.portability.v1"] = "bugclone.portability.v1"
    support_profile_ids: list[str] = Field(min_length=1)
    run_profile: RunProfile
    adapters: list[AdapterRef] = Field(min_length=1)
    images: list[ImageRef] = Field(default_factory=list)
    runner_image: str | None = None
    source: SourcePin
    dependency_graph: DependencyGraph
    fixture_sets: list[FixtureSet] = Field(default_factory=list)
    event_scripts: list[EventScript] = Field(default_factory=list)
    device_prerequisites: list[DevicePrerequisite] = Field(default_factory=list)
    host_requirements: list[str] = Field(default_factory=lambda: ["docker-engine", "docker-compose"])
    requires_model_provider: Literal[False] = False

    def capsule_files(self) -> list[FileDigest]:
        """Every capsule file the document names (fixture sets and event scripts)."""
        out = [f for s in self.fixture_sets for f in s.files]
        out.extend(e.file for e in self.event_scripts)
        return out


def support_profile_id(app_adapter: str, app_version: str, engine: str | None, profile: RunProfile) -> str:
    """``<app adapter>@<version>/<engine or none>/<run profile>`` (lower case, deterministic)."""
    return f"{app_adapter}@{app_version}/{engine or 'none'}/{profile.value.lower()}"


def image_ref(service: ServiceSpec) -> ImageRef:
    if service.build_context_ref:
        return ImageRef(
            service=service.name,
            origin="build",
            ref=service.image,
            build_context=service.build_context_ref,
            dockerfile=service.dockerfile or "Dockerfile",
        )
    ref = service.image or ""
    match = _DIGEST.search(ref)
    if match:
        return ImageRef(service=service.name, origin="digest", ref=ref, digest=match.group(1))
    return ImageRef(service=service.name, origin="tag", ref=ref or None)


def dependency_graph(app: AppSpec, lockfiles: Iterable[FileDigest] = ()) -> DependencyGraph:
    """Service nodes plus a deterministic start order (dependencies first); cycles are rejected."""
    names = {s.name for s in app.services}
    nodes = [
        ServiceNode(
            name=s.name, role=str(s.role.value if hasattr(s.role, "value") else s.role), depends_on=sorted(s.depends_on)
        )
        for s in sorted(app.services, key=lambda s: s.name)
    ]
    for node in nodes:
        unknown = [d for d in node.depends_on if d not in names]
        if unknown:
            raise ValidationFailedError("a service depends on an unknown service", details={"service": node.name})
    order: list[str] = []
    state: dict[str, int] = {}
    by_name = {n.name: n for n in nodes}

    def visit(name: str) -> None:
        mark = state.get(name, 0)
        if mark == 2:
            return
        if mark == 1:
            raise ValidationFailedError("the service dependency graph has a cycle", details={"service": name})
        state[name] = 1
        for dep in by_name[name].depends_on:
            visit(dep)
        state[name] = 2
        order.append(name)

    for node in nodes:
        visit(node.name)
    return DependencyGraph(services=nodes, start_order=order, lockfiles=sorted(lockfiles, key=lambda f: f.path))


def resolve_files(doc: PortabilityDocument, contents: Mapping[str, bytes]) -> PortabilityDocument:
    """Fill (or check) the digests of the capsule files the document names; unknown files are refused."""
    import hashlib

    def resolved(item: FileDigest) -> FileDigest:
        problem = path_problem(item.path)
        if problem is not None:
            raise ValidationFailedError(f"portability document names an unsafe path: {problem}")
        data = contents.get(item.path)
        if data is None:
            raise ValidationFailedError(
                "portability document names a file the capsule does not contain", details={"file": item.path}
            )
        digest = hashlib.sha256(data).hexdigest()
        if item.sha256 is not None and item.sha256 != digest:
            raise ValidationFailedError("portability document digest does not match", details={"file": item.path})
        return item.model_copy(update={"sha256": digest})

    fixture_sets = [s.model_copy(update={"files": [resolved(f) for f in s.files]}) for s in doc.fixture_sets]
    events = [e.model_copy(update={"file": resolved(e.file)}) for e in doc.event_scripts]
    return doc.model_copy(update={"fixture_sets": fixture_sets, "event_scripts": events})


def lockfile_digests(app_dir: Path, app: AppSpec) -> list[FileDigest]:
    """LF-normalized digests of known dependency lockfiles in the build contexts of ``app``.

    Paths are relative to the application directory; line endings are normalized so that the same
    revision checked out with ``core.autocrlf`` gives the same digest."""
    import hashlib

    root = app_dir.resolve()
    found: dict[str, str] = {}
    contexts = sorted({s.build_context_ref for s in app.services if s.build_context_ref})
    for context in contexts:
        base = (root / context).resolve()
        try:
            base.relative_to(root)
        except ValueError:
            continue
        for name in LOCKFILE_NAMES:
            path = base / name
            if path.is_file() and not path.is_symlink():
                rel = path.relative_to(root).as_posix()
                # LF-normalized: a CRLF checkout of the same revision (git autocrlf) must match
                found[rel] = hashlib.sha256(path.read_bytes().replace(b"\r\n", b"\n")).hexdigest()
    return [FileDigest(path=p, sha256=d) for p, d in sorted(found.items())]


def read_portability(capsule_dir: Path) -> PortabilityDocument | None:
    """The document of an extracted, verified capsule (``None`` for capsules built without one)."""
    path = capsule_dir.joinpath(*PORTABILITY_FILE.split("/"))
    if not path.is_file():
        return None
    try:
        return PortabilityDocument.model_validate(json.loads(path.read_text(encoding="utf-8")))
    except ValueError as exc:
        raise IntegrityError("app/portability.json is not a bugclone.portability.v1 document") from exc
