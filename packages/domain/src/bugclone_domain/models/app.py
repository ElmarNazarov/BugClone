# SPDX-License-Identifier: Apache-2.0
"""AppSpec v1 and LaunchManifest (§6.3, §5.4).

AppSpec is built by an app adapter from a user source + template. Only a *compiled and approved*
LaunchManifest is ever executed by the Runner Launcher. Secrets never appear in these schemas:
``env_keys`` lists names that the trusted launcher injects at runtime from a synthetic provider.
"""

from __future__ import annotations

import re
from datetime import datetime
from enum import StrEnum
from typing import Any, Literal

from pydantic import Field, field_validator, model_validator

from bugclone_domain.enums import RunProfile, SandboxState
from bugclone_domain.models.common import SERVICE_NAME_PATTERN as SERVICE_NAME_PATTERN
from bugclone_domain.models.common import StrictModel, omit_empty, omit_none
from bugclone_domain.models.faults import FaultProfile
from bugclone_domain.version import APP_SCHEMA, LAUNCH_SCHEMA

ENV_KEY_PATTERN = r"^[A-Z][A-Z0-9_]{0,63}$"
#: Synthetic account / actor ids (same rule as ``ActorProfile.actor_id`` and the runner's token map).
ACCOUNT_ID_PATTERN = r"^[a-z][a-z0-9_\-]{0,31}$"
#: ``table`` or ``schema.table`` (unquoted SQL identifiers).
TABLE_NAME_PATTERN = r"^[A-Za-z_][A-Za-z0-9_]{0,62}(?:\.[A-Za-z_][A-Za-z0-9_]{0,62})?$"


class ServiceRole(StrEnum):
    TARGET_DATABASE = "target_database"
    BACKEND = "backend"
    FRONTEND = "frontend"
    WORKER = "worker"
    DEPENDENCY = "dependency"
    MOCK = "mock"
    BROKER = "broker"
    CACHE = "cache"


class HealthcheckKind(StrEnum):
    PG_READY = "pg_ready"
    MYSQL_READY = "mysql_ready"
    MONGO_READY = "mongo_ready"
    REDIS_READY = "redis_ready"
    HTTP_READY = "http_ready"
    TCP_READY = "tcp_ready"
    COMMAND = "command"
    NONE = "none"


class HealthSpec(StrictModel):
    kind: HealthcheckKind = HealthcheckKind.HTTP_READY
    path: str = "/healthz"
    port: int | None = Field(default=None, ge=1, le=65535)
    argv: list[str] | None = None
    interval_s: float = Field(default=2.0, gt=0, le=60)
    timeout_s: float = Field(default=120.0, gt=0, le=1800)
    retries: int = Field(default=60, ge=1, le=1000)


class VolumeSpec(StrictModel):
    name: str = Field(pattern=SERVICE_NAME_PATTERN)
    mount_path: str
    kind: Literal["ephemeral", "tmpfs"] = "ephemeral"

    @field_validator("mount_path")
    @classmethod
    def _absolute_container_path(cls, v: str) -> str:
        if not v.startswith("/") or ".." in v.split("/"):
            raise ValueError("mount_path must be an absolute container path without '..'")
        return v


class ServiceSpec(StrictModel):
    name: str = Field(pattern=SERVICE_NAME_PATTERN)
    role: ServiceRole
    image: str | None = Field(default=None, description="Digest-pinned image (name@sha256:...) or approved local tag")
    build_context_ref: str | None = Field(default=None, description="Relative directory inside the source snapshot")
    dockerfile: str | None = None
    internal_port: int | None = Field(default=None, ge=1, le=65535)
    healthcheck: HealthSpec = Field(default_factory=HealthSpec)
    env: dict[str, str] = Field(default_factory=dict, description="Non-secret literal values only")
    env_keys: list[str] = Field(default_factory=list, description="Names injected at runtime (values never stored)")
    command: list[str] | None = None
    depends_on: list[str] = Field(default_factory=list)
    volumes: list[VolumeSpec] = Field(default_factory=list)

    @field_validator("env_keys")
    @classmethod
    def _env_key_names(cls, v: list[str]) -> list[str]:
        for key in v:
            if not re.match(ENV_KEY_PATTERN, key):
                raise ValueError(f"invalid env key name: {key!r}")
        return v


class RuntimeSpec(StrictModel):
    profile: RunProfile = RunProfile.LOCAL_TRUSTED
    network: Literal["isolated"] = "isolated"
    allow_egress: list[str] = Field(default_factory=list)
    cpu_cores: float = Field(default=4.0, gt=0, le=64)
    memory_mib: int = Field(default=8192, ge=128)
    disk_mib: int = Field(default=20_480, ge=256)
    pids: int = Field(default=512, ge=16)
    ttl_seconds: int = Field(default=3600, ge=30)


class AppSourceLock(StrictModel):
    commit: str | None = None
    snapshot_sha256: str | None = None


def _check_env_literals(env: dict[str, str]) -> dict[str, str]:
    for key, value in env.items():
        if not re.match(ENV_KEY_PATTERN, key):
            raise ValueError(f"invalid env key name: {key!r}")
        if any(c in value for c in ("\n", "\r", "\x00")):
            raise ValueError(f"env value of {key!r} may not contain line breaks or NUL")
    return env


class TokenIssueCommand(StrictModel):
    """Trusted seed-time command that mints *test* tokens for the synthetic accounts.

    It runs inside ``service`` (``argv`` only, never a shell) after the fixture is loaded and prints a
    JSON object ``{"<account id>": "<token>"}`` on stdout. The tokens are held in memory by the trusted
    launcher, injected per request for the action's ``actor`` and never stored in specs, logs, receipts
    or capsules. ``env`` holds non-secret literal flags the command needs (typically a test-mode switch
    such as ``APP_TEST_MODE=1`` that makes the app refuse to mint tokens outside a test deployment); the
    launcher sets them for this command only.
    """

    service: str = Field(pattern=SERVICE_NAME_PATTERN)
    argv: list[str] = Field(min_length=1)
    output: Literal["json_account_token_map"] = "json_account_token_map"
    timeout_s: float = Field(default=60, gt=0, le=600)
    env: dict[str, str] = Field(
        default_factory=dict,
        description="Non-secret literal flags for this command only, e.g. {'APP_TEST_MODE': '1'}",
        exclude_if=omit_empty,
    )

    @field_validator("env")
    @classmethod
    def _env_literals(cls, v: dict[str, str]) -> dict[str, str]:
        return _check_env_literals(v)


class AuthSpec(StrictModel):
    """How synthetic actors authenticate against the app under test (added in 0.9).

    ``bearer``: the launcher runs ``issue_command`` at seed time and sends the minted token of the
    request's ``actor`` in ``header`` (``Authorization: Bearer <token>``). ``none``: requests are sent
    without credentials.

    This is the typed *actor auth declaration* the orchestrator and the runner mint tokens from (no
    AppSpec note is parsed). Added in 0.11 (serialized only when set): ``accounts`` - the synthetic
    accounts the issue command mints tokens for (empty = every ``AppSpec.synthetic_accounts`` entry); the
    launcher requires a token for each of them in the command's output and drops any other account;
    ``token_table`` - the table the issue command writes token rows to. Its rows are seed-time secrets:
    dataset introspection, reduction, fixtures and capsules exclude the table.
    """

    scheme: Literal["none", "bearer"] = "none"
    header: str = Field(default="Authorization", pattern=r"^[A-Za-z][A-Za-z0-9\-]{0,63}$")
    issue_command: TokenIssueCommand | None = None
    accounts: list[str] = Field(
        default_factory=list,
        description="Synthetic accounts that get minted tokens; empty = all synthetic accounts (added in 0.11)",
        exclude_if=omit_empty,
    )
    token_table: str | None = Field(
        default=None,
        pattern=TABLE_NAME_PATTERN,
        description="Table the issue command writes token rows to; excluded from datasets and capsules (0.11)",
        exclude_if=omit_none,
    )

    @field_validator("accounts")
    @classmethod
    def _account_ids(cls, v: list[str]) -> list[str]:
        for account in v:
            if not re.fullmatch(ACCOUNT_ID_PATTERN, account):
                raise ValueError(f"invalid synthetic account id: {account!r}")
        if len(set(v)) != len(v):
            raise ValueError("accounts must not repeat")
        return v

    @model_validator(mode="after")
    def _bearer_needs_issuer(self) -> AuthSpec:
        if self.scheme == "bearer" and self.issue_command is None:
            raise ValueError("auth.scheme=bearer requires auth.issue_command (tokens are minted at seed time)")
        if self.scheme == "none" and (self.accounts or self.token_table is not None):
            raise ValueError("auth.accounts and auth.token_table need auth.scheme=bearer")
        return self


class SharedEnvKey(StrictModel):
    """A runtime-injected env key whose value several services of one runtime share (added in 0.9).

    Every listed service receives the *same* value within one runtime (for example the database
    password that both ``db`` and ``api`` need). ``source='synthetic'``: the trusted launcher generates
    a per-runtime synthetic secret. ``source='database_url'``: the launcher derives a connection URL to
    the sandbox endpoint of the ``derive_from`` database service. Values are never stored.
    """

    name: str = Field(pattern=ENV_KEY_PATTERN)
    services: list[str] = Field(min_length=1)
    source: Literal["synthetic", "database_url"] = "synthetic"
    derive_from: str | None = Field(default=None, pattern=SERVICE_NAME_PATTERN)
    description: str = Field(default="", max_length=500)

    @field_validator("services")
    @classmethod
    def _service_names(cls, v: list[str]) -> list[str]:
        for name in v:
            if not re.match(SERVICE_NAME_PATTERN, name):
                raise ValueError(f"invalid service name: {name!r}")
        if len(set(v)) != len(v):
            raise ValueError("services must not repeat")
        return v

    @model_validator(mode="after")
    def _derivation(self) -> SharedEnvKey:
        if self.source == "database_url" and self.derive_from is None:
            raise ValueError("source=database_url requires derive_from (the database service)")
        if self.source == "synthetic" and self.derive_from is not None:
            raise ValueError("derive_from is only valid with source=database_url")
        return self


def _check_auth_and_shared_env(
    services: list[ServiceSpec], auth: AuthSpec | None, shared_env: list[SharedEnvKey]
) -> None:
    by_name = {s.name: s for s in services}
    if auth is not None and auth.issue_command is not None and auth.issue_command.service not in by_name:
        raise ValueError(f"auth.issue_command.service {auth.issue_command.service!r} is not a service")
    seen: set[str] = set()
    for key in shared_env:
        if key.name in seen:
            raise ValueError(f"shared_env declares {key.name!r} twice")
        seen.add(key.name)
        for name in key.services:
            service = by_name.get(name)
            if service is None:
                raise ValueError(f"shared_env {key.name!r} names an unknown service {name!r}")
            if key.name not in service.env_keys:
                raise ValueError(f"shared_env {key.name!r} must be listed in env_keys of service {name!r}")
        if key.derive_from is not None:
            source = by_name.get(key.derive_from)
            if source is None or source.role != ServiceRole.TARGET_DATABASE:
                raise ValueError(f"shared_env {key.name!r}: derive_from must name a target_database service")


def _snapshot_relative(value: str) -> str:
    """A snapshot-relative path: forward slashes, no root, no drive, no ``..`` segment."""
    parts = value.split("/")
    if not value or value.startswith("/") or "\\" in value or ":" in parts[0] or ".." in parts or "" in parts:
        raise ValueError("must be a snapshot-relative path with forward slashes and no '..'")
    return value


class CompositeStoreRef(StrictModel):
    """One store service of a composite multi-store dataset (FP-06; added in 0.13)."""

    service: str = Field(pattern=SERVICE_NAME_PATTERN, description="Sandbox service of the store (= map store id)")
    schema_ref: str | None = Field(
        default=None,
        description="Snapshot-relative reset schema: PostgreSQL DDL or a MongoDB schema dump (none for Redis)",
        exclude_if=omit_none,
    )

    @field_validator("schema_ref")
    @classmethod
    def _relative_schema(cls, v: str | None) -> str | None:
        return None if v is None else _snapshot_relative(v)


class CompositeDatasetSpec(StrictModel):
    """A composite dataset restored behind the load barrier before the application starts (FP-06; 0.13).

    ``logical_entity_map_ref`` and ``fixture_set_ref`` are snapshot-relative JSON documents
    (``LogicalEntityMap`` and ``FixtureSet``); the map's store ids are the store service names and the
    fixture set's ``payload_ref`` values are snapshot-relative paths.
    """

    stores: list[CompositeStoreRef] = Field(min_length=2)
    logical_entity_map_ref: str = Field(min_length=1, max_length=512)
    fixture_set_ref: str = Field(min_length=1, max_length=512)

    @field_validator("logical_entity_map_ref", "fixture_set_ref")
    @classmethod
    def _relative_refs(cls, v: str) -> str:
        return _snapshot_relative(v)

    @model_validator(mode="after")
    def _unique_stores(self) -> CompositeDatasetSpec:
        names = self.store_services()
        if len(names) != len(set(names)):
            raise ValueError("a composite dataset names each store service once")
        return self

    def store_services(self) -> list[str]:
        return [s.service for s in self.stores]


class AppSpec(StrictModel):
    schema_version: Literal["bugclone.app.v1"] = APP_SCHEMA
    source: AppSourceLock
    adapter: str
    adapter_version: str = "1"
    services: list[ServiceSpec] = Field(min_length=1)
    runtime: RuntimeSpec = Field(default_factory=RuntimeSpec)
    env_keys: list[str] = Field(default_factory=list)
    fixture_hook: str | None = "approved_adapter_seed"
    database_service: str | None = None
    api_service: str | None = None
    ui_service: str | None = None
    openapi_path: str | None = None
    schema_sql_path: str | None = Field(default=None, description="Relative path of schema DDL inside the snapshot")
    synthetic_accounts: list[str] = Field(default_factory=list, description="Synthetic actor ids the app supports")
    notes: list[str] = Field(default_factory=list)
    auth: AuthSpec | None = Field(
        default=None, description="Synthetic-actor authentication (added in 0.9)", exclude_if=omit_none
    )
    shared_env: list[SharedEnvKey] = Field(
        default_factory=list,
        description="Injected env keys whose value several services share (added in 0.9)",
        exclude_if=omit_empty,
    )
    composite: CompositeDatasetSpec | None = Field(
        default=None,
        description="Composite multi-store dataset restored behind the load barrier (FP-06; added in 0.13)",
        exclude_if=omit_none,
    )

    @model_validator(mode="after")
    def _auth_and_shared_env(self) -> AppSpec:
        _check_auth_and_shared_env(self.services, self.auth, self.shared_env)
        if self.composite is not None:
            unknown = sorted(set(self.composite.store_services()) - {s.name for s in self.services})
            if unknown:
                raise ValueError(f"composite.stores names services the app does not declare: {unknown}")
        if self.auth is not None and self.auth.accounts and self.synthetic_accounts:
            unknown = sorted(set(self.auth.accounts) - set(self.synthetic_accounts))
            if unknown:
                raise ValueError(f"auth.accounts names accounts that are not synthetic_accounts: {unknown}")
        return self


class PolicyViolation(StrictModel):
    rule: str
    field: str
    message: str


class PolicyDecision(StrictModel):
    allowed: bool
    violations: list[PolicyViolation] = Field(default_factory=list)


class LaunchManifest(StrictModel):
    """Safe, compiled launch plan. The only thing the Runner Launcher accepts (besides a lease)."""

    schema_version: Literal["bugclone.launch.v1"] = LAUNCH_SCHEMA
    manifest_id: str
    project_id: str
    run_id: str
    app_spec_hash: str
    snapshot_sha256: str | None = None
    services: list[ServiceSpec]
    runtime: RuntimeSpec
    build_egress_allowed: bool = False
    labels: dict[str, str] = Field(default_factory=dict)
    policy_version: str = "1"
    auth: AuthSpec | None = Field(
        default=None, description="Copied from AppSpec.auth (added in 0.9)", exclude_if=omit_none
    )
    shared_env: list[SharedEnvKey] = Field(
        default_factory=list, description="Copied from AppSpec.shared_env (added in 0.9)", exclude_if=omit_empty
    )
    fault_proxies: list[FaultProfile] = Field(
        default_factory=list,
        description=(
            "Approved FP-14 fault proxies the runner places in front of these services at provision time "
            "(at most one per service; added in 0.11)"
        ),
        exclude_if=omit_empty,
    )
    held_services: list[str] = Field(
        default_factory=list,
        description=(
            "Services the runner starts only when asked, after the composite fixture barrier is released "
            "(FP-06; added in 0.13)"
        ),
        exclude_if=omit_empty,
    )

    @model_validator(mode="after")
    def _auth_and_shared_env(self) -> LaunchManifest:
        _check_auth_and_shared_env(self.services, self.auth, self.shared_env)
        names = {s.name for s in self.services}
        held = set(self.held_services)
        if len(held) != len(self.held_services) or held - names:
            raise ValueError("held_services must name distinct services of the manifest")
        early = sorted(s.name for s in self.services if s.name not in held and held & set(s.depends_on))
        if early:
            raise ValueError(f"services that start at provision time depend on held services: {early}")
        targets = [p.target_service for p in self.fault_proxies]
        unknown = sorted(set(targets) - names)
        if unknown:
            raise ValueError(f"fault_proxies target unknown services: {unknown}")
        if len(set(targets)) != len(targets):
            raise ValueError("fault_proxies may hold one profile per target service")
        return self


class ApprovedLaunchManifest(StrictModel):
    manifest: LaunchManifest
    approval_id: str | None = None
    scope_hash: str


class LeaseToken(StrictModel):
    lease_id: str
    holder: str
    expires_at: datetime


class RuntimeRef(StrictModel):
    runtime_id: str
    run_id: str
    status: SandboxState
    network_name: str
    endpoints: dict[str, str] = Field(default_factory=dict, description="service -> sandbox-local URL")
    expires_at: datetime
    resource_usage: dict[str, Any] = Field(default_factory=dict)
    executor_id: str = "local-docker"


class CleanupReceipt(StrictModel):
    runtime_id: str
    cleaned: bool
    removed: list[str] = Field(default_factory=list)
    errors: list[str] = Field(default_factory=list)
    duration_ms: int = 0
    reason: str = ""
