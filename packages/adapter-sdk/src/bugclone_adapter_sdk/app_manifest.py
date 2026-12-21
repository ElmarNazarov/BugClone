# SPDX-License-Identifier: Apache-2.0
"""The ``bugclone.app.yaml`` format: how an application source describes itself to BugClone.

The file is optional. When present, app adapters use it before any heuristic. It lists services
(image or build context, role, internal port, health), the database and its schema DDL, the OpenAPI
document, roles and *synthetic* accounts, how test credentials are issued at seed time, the
reference dataset and the approved oracles. It never contains secret values: environment literals
with secret-looking names or values are rejected; such keys go to ``env_keys`` and are injected at
runtime by the trusted launcher (a key name used by several services receives the same synthetic
value inside one runtime).

The JSON Schema of this format is exported to ``packages/adapter-sdk/schemas/bugclone.app.schema.json``
(see :mod:`bugclone_adapter_sdk.schema_export`).
"""

from __future__ import annotations

import re
from pathlib import Path, PurePosixPath
from typing import Annotated, Any, Final, Literal

from pydantic import AfterValidator, Field, ValidationError, field_validator, model_validator

from bugclone_adapter_sdk.errors import AdapterLifecycleError
from bugclone_adapter_sdk.protocol import describe_validation_error
from bugclone_adapter_sdk.safe_yaml import load_yaml_mapping
from bugclone_adapter_sdk.secrets import is_interpolated, is_secret_name, is_secret_value
from bugclone_domain.models.app import (
    ENV_KEY_PATTERN,
    SERVICE_NAME_PATTERN,
    AppSourceLock,
    AppSpec,
    AuthSpec,
    CompositeDatasetSpec,
    HealthcheckKind,
    HealthSpec,
    RuntimeSpec,
    ServiceRole,
    ServiceSpec,
    VolumeSpec,
)
from bugclone_domain.models.app import TokenIssueCommand as TokenIssueCommand  # re-exported (manifest auth)
from bugclone_domain.models.common import StrictModel

APP_MANIFEST_SCHEMA_VERSION: Final = "bugclone.app-manifest.v1"
APP_MANIFEST_FILENAMES: Final = ("bugclone.app.yaml", "bugclone.app.yml")
MAX_MANIFEST_BYTES: Final = 256 * 1024

_ENV_KEY_RE: Final = re.compile(ENV_KEY_PATTERN)
_PINNED_IMAGE_RE: Final = re.compile(
    r"^(?:[a-z0-9][a-z0-9.\-]*(?::\d{1,5})?/)?[a-z0-9][a-z0-9._\-/]*"
    r"(:[A-Za-z0-9_][A-Za-z0-9._\-]{0,127})?(@sha256:[a-f0-9]{64})?$"
)

DatabaseEngine = Literal["postgresql", "mysql", "sqlite", "mongodb"]


def _relative_path(value: str) -> str:
    """Relative POSIX path inside the snapshot: no absolute paths, drive letters, backslashes or '..'."""
    if not value or value.startswith("/") or "\\" in value or re.match(r"^[A-Za-z]:", value):
        raise ValueError("must be a relative POSIX path inside the source snapshot")
    parts = PurePosixPath(value).parts
    if ".." in parts or any(p.startswith("~") for p in parts[:1]):
        raise ValueError("must not leave the source snapshot ('..' or '~' are not allowed)")
    return value


RelPath = Annotated[str, Field(min_length=1, max_length=512), AfterValidator(_relative_path)]


def _service_path(value: str) -> str:
    if not value.startswith("/") or value.startswith("//") or "://" in value:
        raise ValueError("must be a service-relative path starting with '/'")
    return value


ServicePath = Annotated[str, Field(max_length=512), AfterValidator(_service_path)]


def is_pinned_image(image: str) -> bool:
    """True for ``name:tag`` (tag not ``latest``) or ``name@sha256:...`` references."""
    if not _PINNED_IMAGE_RE.match(image):
        return False
    if "@sha256:" in image:
        return True
    last = image.rsplit("/", 1)[-1]
    if ":" not in last:
        return False
    return last.rsplit(":", 1)[1] != "latest"


# ------------------------------------------------------------------------------------ building blocks
class ManifestHealth(StrictModel):
    kind: HealthcheckKind = HealthcheckKind.HTTP_READY
    path: ServicePath | None = Field(default=None, description="HTTP path for http_ready (default /healthz)")
    port: int | None = Field(default=None, ge=1, le=65535, description="Defaults to the service internal_port")
    argv: list[str] | None = Field(default=None, description="argv for kind=command (never a shell string)")
    interval_s: float | None = Field(default=None, gt=0, le=60)
    timeout_s: float | None = Field(default=None, gt=0, le=1800)
    retries: int | None = Field(default=None, ge=1, le=1000)

    @model_validator(mode="after")
    def _kind_fields(self) -> ManifestHealth:
        if self.kind == HealthcheckKind.COMMAND and not self.argv:
            raise ValueError("health.kind=command requires argv")
        if self.kind != HealthcheckKind.COMMAND and self.argv:
            raise ValueError("health.argv is only allowed with kind=command")
        return self

    def to_health_spec(self, default_port: int | None) -> HealthSpec:
        data: dict[str, Any] = {"kind": self.kind, "port": self.port or default_port, "argv": self.argv}
        if self.path is not None:
            data["path"] = self.path
        for name in ("interval_s", "timeout_s", "retries"):
            value = getattr(self, name)
            if value is not None:
                data[name] = value
        return HealthSpec(**data)


class ManifestBuild(StrictModel):
    context: RelPath = "."
    dockerfile: RelPath = "Dockerfile"


class ManifestService(StrictModel):
    name: str = Field(pattern=SERVICE_NAME_PATTERN)
    role: ServiceRole
    description: str = ""
    image: str | None = Field(default=None, description="Pinned image tag (never 'latest') or digest")
    build: ManifestBuild | None = None
    internal_port: int | None = Field(default=None, ge=1, le=65535)
    health: ManifestHealth | None = None
    env: dict[str, str] = Field(default_factory=dict, description="Non-secret literal values only")
    env_keys: list[str] = Field(default_factory=list, description="Names injected at runtime by the launcher")
    command: list[str] | None = Field(default=None, description="argv override (never a shell string)")
    depends_on: list[str] = Field(default_factory=list)
    volumes: list[VolumeSpec] = Field(default_factory=list)

    @field_validator("image")
    @classmethod
    def _pinned(cls, v: str | None) -> str | None:
        if v is not None and not is_pinned_image(v):
            raise ValueError("image must be pinned to an explicit tag (not 'latest') or a sha256 digest")
        return v

    @field_validator("env")
    @classmethod
    def _no_secret_literals(cls, v: dict[str, str]) -> dict[str, str]:
        for key, value in v.items():
            if not _ENV_KEY_RE.match(key):
                raise ValueError(f"invalid env key name {key!r}")
            if is_secret_name(key) or is_secret_value(value):
                raise ValueError(f"env {key!r} looks like a credential; list it in env_keys instead")
            if is_interpolated(value):
                raise ValueError(f"env {key!r} uses host interpolation; list it in env_keys instead")
        return v

    @field_validator("env_keys")
    @classmethod
    def _env_key_names(cls, v: list[str]) -> list[str]:
        for key in v:
            if not _ENV_KEY_RE.match(key):
                raise ValueError(f"invalid env key name {key!r}")
        if len(set(v)) != len(v):
            raise ValueError("env_keys must be unique")
        return v

    @model_validator(mode="after")
    def _image_xor_build(self) -> ManifestService:
        if (self.image is None) == (self.build is None):
            raise ValueError(f"service {self.name!r}: exactly one of image or build is required")
        overlap = set(self.env) & set(self.env_keys)
        if overlap:
            raise ValueError(f"service {self.name!r}: keys both literal and injected: {sorted(overlap)}")
        return self


class ManifestDatabase(StrictModel):
    service: str = Field(pattern=SERVICE_NAME_PATTERN)
    engine: DatabaseEngine = "postgresql"
    schema_sql: RelPath | None = Field(default=None, alias="schema", description="Schema DDL inside the snapshot")
    name: str | None = Field(default=None, pattern=r"^[a-z_][a-z0-9_]{0,62}$")
    user: str | None = Field(default=None, pattern=r"^[a-z_][a-z0-9_]{0,62}$")


class SyntheticAccount(StrictModel):
    id: str = Field(pattern=r"^[a-z][a-z0-9_\-]{0,31}$")
    role: str = Field(pattern=r"^[a-z][a-z0-9_\-]{0,63}$")
    display_name: str | None = Field(default=None, max_length=120)
    credential: Literal["bearer_token", "cookie", "none"] = "bearer_token"


# ``auth`` uses the shared typed actor-auth declaration ``bugclone_domain.models.app.AuthSpec`` (with
# ``TokenIssueCommand``; 0.9, plus ``accounts``/``token_table``/``env`` in 0.11). ``app_spec_from_manifest``
# copies the block into ``AppSpec.auth`` unchanged, so the launcher never parses notes or the manifest.
class ReferenceDataset(StrictModel):
    """Approved fictional reference dataset shipped with the source (FR-27 baseline)."""

    generator: RelPath | None = Field(default=None, description="Deterministic generator script")
    seed: int | None = None
    dataset_schema: RelPath = Field(description="DatasetSchema JSON (bugclone.dataset-schema.v1)")
    fixture: RelPath = Field(description="Fixture JSON (bugclone.fixture.v1)")
    seed_sql: RelPath | None = Field(default=None, description="Rendered INSERT script for manual runs")
    trigger: RelPath | None = Field(default=None, description="ScopedPredicate JSON list describing the trigger")
    rows: int | None = Field(default=None, ge=0)


# ------------------------------------------------------------------------------------ the manifest
class AppManifest(StrictModel):
    """``bugclone.app.yaml`` v1."""

    schema_version: Literal["bugclone.app-manifest.v1"] = APP_MANIFEST_SCHEMA_VERSION
    name: str = Field(pattern=r"^[a-z0-9][a-z0-9_\-\.]{0,63}$")
    description: str = Field(default="", max_length=2000)
    adapter: str = Field(pattern=r"^[a-z0-9][a-z0-9_\-\.]{0,63}$", description="App adapter name")
    services: list[ManifestService] = Field(min_length=1)
    database: ManifestDatabase | None = None
    api_service: str | None = None
    ui_service: str | None = None
    openapi: RelPath | None = Field(default=None, description="Committed OpenAPI document")
    openapi_served_path: ServicePath | None = Field(default=None, description="Where the API serves its OpenAPI")
    roles: list[str] = Field(default_factory=list)
    synthetic_accounts: list[SyntheticAccount] = Field(default_factory=list)
    auth: AuthSpec = Field(default_factory=AuthSpec)
    reference: ReferenceDataset | None = None
    oracles: list[RelPath] = Field(default_factory=list, description="Approved OracleSpec YAML files")
    invariants: RelPath | None = Field(default=None, description="InvariantSpec YAML list (discovery)")
    patches: list[RelPath] = Field(default_factory=list, description="Known-good patches (demo/benchmark only)")
    runtime: RuntimeSpec | None = None
    notes: list[str] = Field(default_factory=list)
    composite: CompositeDatasetSpec | None = Field(
        default=None, description="Composite multi-store dataset restored behind the load barrier (FP-06)"
    )

    @model_validator(mode="after")
    def _references(self) -> AppManifest:
        names = [s.name for s in self.services]
        if len(names) != len(set(names)):
            raise ValueError("service names must be unique")
        known = set(names)
        for svc in self.services:
            unknown = [d for d in svc.depends_on if d not in known]
            if unknown:
                raise ValueError(f"service {svc.name!r} depends on unknown services {unknown}")
            if svc.name in svc.depends_on:
                raise ValueError(f"service {svc.name!r} depends on itself")
        for field_name in ("api_service", "ui_service"):
            value = getattr(self, field_name)
            if value is not None and value not in known:
                raise ValueError(f"{field_name} {value!r} is not a declared service")
        if self.database is not None and self.database.service not in known:
            raise ValueError(f"database.service {self.database.service!r} is not a declared service")
        if self.auth.issue_command is not None and self.auth.issue_command.service not in known:
            raise ValueError("auth.issue_command.service is not a declared service")
        if self.composite is not None:
            unknown_stores = sorted(set(self.composite.store_services()) - known)
            if unknown_stores:
                raise ValueError(f"composite.stores names undeclared services {unknown_stores}")
        ids = [a.id for a in self.synthetic_accounts]
        if len(ids) != len(set(ids)):
            raise ValueError("synthetic account ids must be unique")
        if self.roles:
            undeclared = sorted({a.role for a in self.synthetic_accounts} - set(self.roles))
            if undeclared:
                raise ValueError(f"synthetic accounts use undeclared roles {undeclared}")
        if self.auth.scheme == "bearer" and not self.synthetic_accounts:
            raise ValueError("auth.scheme=bearer requires at least one synthetic account")
        unknown_accounts = sorted(set(self.auth.accounts) - set(ids))
        if unknown_accounts:
            raise ValueError(f"auth.accounts names undeclared synthetic accounts {unknown_accounts}")
        return self

    def service(self, name: str) -> ManifestService:
        for svc in self.services:
            if svc.name == name:
                return svc
        raise KeyError(name)

    def referenced_paths(self) -> list[str]:
        """Every snapshot-relative path the manifest points at (for existence/confinement checks)."""
        paths: list[str] = []
        for svc in self.services:
            if svc.build is not None:
                paths.append(svc.build.context)
                paths.append(str(PurePosixPath(svc.build.context) / svc.build.dockerfile))
        if self.database is not None and self.database.schema_sql:
            paths.append(self.database.schema_sql)
        if self.openapi:
            paths.append(self.openapi)
        if self.reference is not None:
            ref = self.reference
            paths += [p for p in (ref.generator, ref.dataset_schema, ref.fixture, ref.seed_sql, ref.trigger) if p]
        paths += self.oracles
        if self.invariants:
            paths.append(self.invariants)
        paths += self.patches
        if self.composite is not None:
            paths += [self.composite.logical_entity_map_ref, self.composite.fixture_set_ref]
            paths += [s.schema_ref for s in self.composite.stores if s.schema_ref]
        return paths


# ------------------------------------------------------------------------------------ loading
def find_app_manifest(root: Path) -> Path | None:
    """Return the manifest file inside ``root`` (no parent traversal), or None."""
    for name in APP_MANIFEST_FILENAMES:
        candidate = root / name
        if candidate.is_file() and not candidate.is_symlink():
            return candidate
    return None


def parse_app_manifest(data: bytes | str, *, source: str = "bugclone.app.yaml") -> AppManifest:
    """Parse and validate manifest text. Errors are typed lifecycle errors without input values."""
    raw = load_yaml_mapping(data, source=source, max_bytes=MAX_MANIFEST_BYTES)
    version = raw.get("schema_version", APP_MANIFEST_SCHEMA_VERSION)
    if version != APP_MANIFEST_SCHEMA_VERSION:
        raise AdapterLifecycleError(
            "schema_mismatch",
            f"{source}: unsupported schema_version (expected {APP_MANIFEST_SCHEMA_VERSION})",
            remediation="migrate the file to the current bugclone.app.yaml format",
        )
    try:
        return AppManifest.model_validate(raw)
    except ValidationError as exc:
        raise AdapterLifecycleError(
            "schema_mismatch",
            f"{source}: {describe_validation_error(exc)}",
            remediation="fix bugclone.app.yaml (see packages/adapter-sdk/schemas/bugclone.app.schema.json)",
        ) from None


def load_app_manifest(path: Path) -> AppManifest:
    if path.is_symlink():
        raise AdapterLifecycleError("permission_denied", f"{path.name}: symlinked manifests are not accepted")
    try:
        size = path.stat().st_size
    except FileNotFoundError:
        raise AdapterLifecycleError("missing_dependency", f"{path.name}: file not found") from None
    if size > MAX_MANIFEST_BYTES:
        raise AdapterLifecycleError("corrupt_artifact", f"{path.name}: larger than {MAX_MANIFEST_BYTES} bytes")
    return parse_app_manifest(path.read_bytes(), source=path.name)


# ------------------------------------------------------------------------------------ AppSpec
_DB_HEALTH: Final[dict[str, HealthcheckKind]] = {
    "postgresql": HealthcheckKind.PG_READY,
    "mysql": HealthcheckKind.MYSQL_READY,
    "mongodb": HealthcheckKind.MONGO_READY,
    "sqlite": HealthcheckKind.NONE,
}


def default_health(
    role: ServiceRole, internal_port: int | None, *, engine: str | None = None, image: str | None = None
) -> HealthSpec:
    """Role-based default healthcheck when a source declares none."""
    image_name = (image or "").rsplit("/", 1)[-1].lower()
    if role == ServiceRole.TARGET_DATABASE:
        if engine in _DB_HEALTH:
            return HealthSpec(kind=_DB_HEALTH[engine], port=internal_port)
        for prefix, kind in (
            ("postgres", HealthcheckKind.PG_READY),
            ("mysql", HealthcheckKind.MYSQL_READY),
            ("mariadb", HealthcheckKind.MYSQL_READY),
            ("mongo", HealthcheckKind.MONGO_READY),
        ):
            if image_name.startswith(prefix):
                return HealthSpec(kind=kind, port=internal_port)
    if role == ServiceRole.CACHE and image_name.startswith(("redis", "valkey")):
        return HealthSpec(kind=HealthcheckKind.REDIS_READY, port=internal_port)
    if role in (ServiceRole.BACKEND, ServiceRole.FRONTEND, ServiceRole.MOCK) and internal_port:
        return HealthSpec(kind=HealthcheckKind.HTTP_READY, path="/healthz", port=internal_port)
    if internal_port:
        return HealthSpec(kind=HealthcheckKind.TCP_READY, port=internal_port)
    return HealthSpec(kind=HealthcheckKind.NONE)


#: Fixed tail of the AppSpec note of a bearer-token app (the declaration itself is ``AppSpec.auth``).
BEARER_AUTH_NOTE: Final = "bearer tokens minted at seed time, declared in AppSpec.auth"


def app_spec_from_manifest(
    manifest: AppManifest,
    *,
    source: AppSourceLock,
    adapter_name: str | None = None,
    adapter_version: str = "1",
    extra_notes: list[str] | None = None,
) -> AppSpec:
    """Convert a validated manifest into an AppSpec v1 (no secrets, relative paths only)."""
    engine = manifest.database.engine if manifest.database else None
    db_service = manifest.database.service if manifest.database else None
    services: list[ServiceSpec] = []
    for svc in manifest.services:
        if svc.health is not None:
            health = svc.health.to_health_spec(svc.internal_port)
        else:
            health = default_health(
                svc.role, svc.internal_port, engine=engine if svc.name == db_service else None, image=svc.image
            )
        services.append(
            ServiceSpec(
                name=svc.name,
                role=svc.role,
                image=svc.image,
                build_context_ref=svc.build.context if svc.build else None,
                dockerfile=svc.build.dockerfile if svc.build else None,
                internal_port=svc.internal_port,
                healthcheck=health,
                env=dict(svc.env),
                env_keys=list(svc.env_keys),
                command=list(svc.command) if svc.command else None,
                depends_on=list(svc.depends_on),
                volumes=list(svc.volumes),
            )
        )

    def first(role: ServiceRole) -> str | None:
        return next((s.name for s in manifest.services if s.role == role), None)

    notes = list(manifest.notes)
    if manifest.adapter != (adapter_name or manifest.adapter):
        notes.append(f"manifest declares adapter {manifest.adapter!r}")
    auth: AuthSpec | None = None
    issuer = manifest.auth.issue_command
    if manifest.auth.scheme == "bearer" and issuer is not None:
        auth = manifest.auth.model_copy(deep=True)
        # Human hint only (the typed declaration is ``AppSpec.auth``). Worded so that no privacy rule reads
        # it as a credential: no ``auth:`` key, and the service name precedes the token keyword.
        notes.append(f"synthetic actors (issuer service {issuer.service!r}): {BEARER_AUTH_NOTE}")
    if manifest.openapi_served_path:
        notes.append(f"openapi served at {manifest.openapi_served_path}")
    notes += extra_notes or []
    return AppSpec(
        source=source,
        adapter=adapter_name or manifest.adapter,
        adapter_version=adapter_version,
        services=services,
        runtime=manifest.runtime or RuntimeSpec(),
        env_keys=sorted({k for s in manifest.services for k in s.env_keys}),
        database_service=db_service or first(ServiceRole.TARGET_DATABASE),
        api_service=manifest.api_service or first(ServiceRole.BACKEND),
        ui_service=manifest.ui_service or first(ServiceRole.FRONTEND),
        openapi_path=manifest.openapi,
        schema_sql_path=manifest.database.schema_sql if manifest.database else None,
        synthetic_accounts=[a.id for a in manifest.synthetic_accounts],
        notes=notes,
        auth=auth,
        composite=manifest.composite.model_copy(deep=True) if manifest.composite is not None else None,
    )
