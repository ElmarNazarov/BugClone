# SPDX-License-Identifier: Apache-2.0
"""Signature-level public interfaces (§15.2, §8.4, §19.4). Implementations live in their packages:

* ArtifactStore      -> ``bugclone_artifacts`` (filesystem CAS, S3-compatible); trusted internal
  components (API, workers) use the wider ``InternalArtifactStore``
* Runner             -> ``bugclone_runner`` (Docker local runner, hardened gVisor profile)
* OracleEvaluator    -> ``bugclone_oracle``
* AppAdapter         -> ``bugclone_adapters_apps`` (compose-generic, fastapi-postgres, ...)
* ModelProvider      -> ``bugclone_llm``
* DatastoreAdapter   -> ``bugclone_datastores``
* EngineClient       -> ``bugclone_engine``
"""

from __future__ import annotations

from collections.abc import AsyncIterator
from pathlib import Path
from typing import Any, Protocol, runtime_checkable

from pydantic import BaseModel, Field

from bugclone_domain.enums import ArtifactRole, DataClassification
from bugclone_domain.models.app import (
    ApprovedLaunchManifest,
    AppSpec,
    CleanupReceipt,
    HealthSpec,
    LeaseToken,
    RuntimeRef,
)
from bugclone_domain.models.common import ResourceLimits
from bugclone_domain.models.dataset import DatasetSchema, Fixture
from bugclone_domain.models.llm import (
    BudgetLease,
    ModelCapabilities,
    SanitizedModelRequest,
    StructuredModelResult,
)
from bugclone_domain.models.oracle import (
    ApprovedTestPlan,
    ExecutionReceipt,
    OracleResult,
    OracleSpec,
    ReferenceSignature,
)
from bugclone_domain.models.platform import AdapterManifest, CapabilityReport


class Principal(BaseModel):
    """Authenticated caller as seen by services (resolved by the API auth layer)."""

    id: str
    kind: str = "user"
    subject: str = ""
    scopes: list[str] = Field(default_factory=list)
    project_roles: dict[str, str] = Field(default_factory=dict)
    is_bootstrap_admin: bool = False


class ArtifactRef(BaseModel):
    artifact_id: str
    project_id: str
    sha256: str
    bytes: int
    media_type: str
    classification: DataClassification
    status: str
    storage_key: str
    role: ArtifactRole | None = None


class ScanReceipt(BaseModel):
    artifact_id: str
    passed: bool
    classification: DataClassification
    findings: list[dict[str, Any]] = Field(default_factory=list)
    sanitized_sha256: str | None = None
    notes: list[str] = Field(default_factory=list)


class ExecutionLimits(BaseModel):
    timeout_ms: int = 120_000
    max_output_bytes: int = 2 * 1024 * 1024
    resources: ResourceLimits = Field(default_factory=ResourceLimits)


class SourceRefInput(BaseModel):
    """Approved, already-snapshotted source handed to an adapter (never a live credentialed URL)."""

    source_id: str
    snapshot_dir: str
    commit: str | None = None
    snapshot_sha256: str | None = None
    subdir: str | None = None


class SeedPlan(BaseModel):
    """How an app adapter seeds one store of the sandbox (``AppAdapter.seed_plan``).

    ``load_order`` is a list of *phases* executed strictly in order; the entries of one phase have no
    ordering requirement among themselves. An entry is either a table name (``schema.table``) or a
    typed step reference ``"<kind>:<ref>"``, e.g. ``"schema_sql:schema.sql"`` (apply DDL from the
    snapshot) followed by ``"fixture:<artifact id>"`` (load the fixture). ``deferred=True`` means the
    adapter did not resolve the table order: the datastore adapter computes it at load time from the
    schema's foreign keys (SCC groups, ``SET CONSTRAINTS ALL DEFERRED`` where the database allows it) and
    raises ``UnsupportedConstraintError`` when no allowed order exists. With ``deferred=False`` the
    loader follows ``load_order`` as given.
    """

    store: str = Field(description="Service name of the target store, e.g. 'db'")
    format: str = Field(description="Payload format, e.g. 'sql', 'json_documents', 'redis_commands'")
    statements_ref: str = Field(description="Artifact id or snapshot-relative path of the seed payload")
    load_order: list[list[str]] = Field(
        default_factory=list, description="Ordered phases; entries are table names or '<kind>:<ref>' steps"
    )
    deferred: bool = Field(default=False, description="Table order is resolved by the datastore adapter at load")


@runtime_checkable
class ArtifactStore(Protocol):
    async def put_quarantined(
        self, project_id: str, stream: AsyncIterator[bytes], media_type: str, max_bytes: int
    ) -> ArtifactRef: ...

    async def publish(self, artifact_id: str, review: ScanReceipt) -> ArtifactRef: ...

    async def get_stream(self, project_id: str, artifact_id: str, principal: Principal) -> AsyncIterator[bytes]: ...


@runtime_checkable
class InternalArtifactStore(ArtifactStore, Protocol):
    """``ArtifactStore`` plus the byte-level helpers trusted internal components need (guide §6).

    Only the API and workers use these; principals reach bytes through ``get_stream`` and signed links.
    """

    async def put_bytes(
        self, project_id: str, data: bytes, media_type: str, classification: DataClassification
    ) -> ArtifactRef:
        """Quarantine and publish trusted internal output (fixtures, receipts, reports) in one step."""
        ...

    async def read_bytes(self, ref: ArtifactRef) -> bytes: ...

    def local_path(self, ref: ArtifactRef) -> Path | None:
        """Filesystem path of a published object when the backend is local, ``None`` otherwise."""
        ...

    async def delete(self, ref: ArtifactRef) -> bool:
        """Remove the stored bytes; ``False`` when they were already gone."""
        ...


@runtime_checkable
class Runner(Protocol):
    async def provision(self, manifest: ApprovedLaunchManifest, lease: LeaseToken) -> RuntimeRef: ...

    async def execute(self, runtime_id: str, plan: ApprovedTestPlan, limits: ExecutionLimits) -> ExecutionReceipt: ...

    async def cleanup(self, runtime_id: str, reason: str) -> CleanupReceipt: ...


@runtime_checkable
class OracleEvaluator(Protocol):
    async def evaluate(
        self, spec: OracleSpec, receipt: ExecutionReceipt, reference: ReferenceSignature | None
    ) -> OracleResult: ...


@runtime_checkable
class AppAdapter(Protocol):
    manifest: AdapterManifest

    async def inspect(self, approved_source: SourceRefInput) -> AppSpec: ...

    async def health_spec(self, app: AppSpec) -> HealthSpec: ...

    async def seed_plan(self, app: AppSpec, fixture: ArtifactRef) -> SeedPlan: ...


@runtime_checkable
class ModelProvider(Protocol):
    async def capabilities(self) -> ModelCapabilities: ...

    async def generate(
        self, request: SanitizedModelRequest, schema: dict[str, Any], budget: BudgetLease
    ) -> StructuredModelResult: ...


@runtime_checkable
class DatastoreAdapter(Protocol):
    manifest: AdapterManifest

    def introspection_query(self) -> str: ...

    def schema_from_introspection(self, rows: list[dict[str, Any]]) -> DatasetSchema: ...

    def render_fixture(self, schema: DatasetSchema, fixture: Fixture, load_order: list[list[str]]) -> str: ...


@runtime_checkable
class HostPreflight(Protocol):
    async def preflight(self) -> list[CapabilityReport]: ...
