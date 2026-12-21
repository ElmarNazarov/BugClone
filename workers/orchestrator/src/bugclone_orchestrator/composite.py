# SPDX-License-Identifier: Apache-2.0
"""Composite multi-store datasets in the reproduction path (FP-06, FT-04).

A case whose ``AppSpec.composite`` declares several store services is provisioned with every other service
held back (``LaunchManifest.held_services``). Before every evaluation the orchestrator stops the held
services, restores every store behind :class:`bugclone_datastores.composite.LoadBarrier` and starts the held
services only once the barrier is released, so the application never sees a partially restored dataset.

The stores are reached only through the runner (clients run inside the store containers):
:class:`SandboxCompositeStore` implements the barrier's ``CompositeStore`` protocol on the runner's
``composite_reset`` / ``composite_load`` / ``composite_observe``, and :class:`SandboxApplication` is the
barrier's ``ApplicationControl`` over the held services.
"""

from __future__ import annotations

from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from pydantic import ValidationError as PydanticValidationError

from bugclone_datastores.composite import LoadBarrier, validate_composite
from bugclone_domain.errors import ValidationFailedError
from bugclone_domain.models.app import AppSpec, CompositeDatasetSpec
from bugclone_domain.models.platform import (
    CompositeBarrierReport,
    EntityBinding,
    FixtureSet,
    LogicalEntityMap,
    StorePlan,
)
from bugclone_orchestrator.datasets import read_confined_text

COMPOSITE_LIMITATION = (
    "composite dataset: every store is restored behind the load barrier before each evaluation; "
    "dataset synthesis and reduction are single-store and were skipped"
)


class StoreLoadRejected(Exception):  # the class name is the error type in barrier reports
    """A store refused its payload (the runner's seed loader reported ``loaded: false``)."""


class CompositeBarrierFailed(ValidationFailedError):
    """The barrier stayed closed: the application was not started (FP-06, S7)."""

    def __init__(self, report: CompositeBarrierReport) -> None:
        findings = [
            {"code": f.code, "store_id": f.store_id, "count": f.count, "error_type": f.error_type}
            for f in report.findings
        ]
        super().__init__(
            "the composite fixture barrier stayed closed; the application was not started",
            details={
                "fixture_set_id": report.fixture_set_id,
                "barrier_digest": report.barrier_digest,
                "findings": findings,
                "remediation": "fix the composite fixture so that every store loads and the identity map holds",
            },
        )
        self.report = report


@dataclass
class CompositeDataset:
    """The declared composite dataset of a case, read from the source snapshot."""

    spec: CompositeDatasetSpec
    entity_map: LogicalEntityMap
    fixture_set: FixtureSet
    payloads: dict[str, str]
    schemas: dict[str, str | None] = field(default_factory=dict)


def _invalid(message: str, kind: str, **details: Any) -> ValidationFailedError:
    return ValidationFailedError(message, details={"kind": kind, **details})


def load_composite(app: AppSpec, app_dir: Path) -> CompositeDataset | None:
    """Read and validate the composite dataset an ``AppSpec`` declares (``None`` when it declares none).

    Raises :class:`ValidationFailedError` (``details.kind``) for a missing or invalid document, a map whose
    stores are not the declared store services, or a fixture set the static composite check refuses."""
    spec = app.composite
    if spec is None:
        return None
    try:
        entity_map = LogicalEntityMap.model_validate_json(read_confined_text(app_dir, spec.logical_entity_map_ref))
    except PydanticValidationError as exc:
        raise _invalid("the logical entity map is invalid", "entity_map", errors=exc.error_count()) from None
    try:
        fixture_set = FixtureSet.model_validate_json(read_confined_text(app_dir, spec.fixture_set_ref))
    except PydanticValidationError as exc:
        raise _invalid("the composite fixture set is invalid", "fixture_set", errors=exc.error_count()) from None
    services = spec.store_services()
    if sorted(entity_map.stores) != sorted(services):
        raise _invalid(
            "the logical entity map must span exactly the composite store services",
            "store_mismatch",
            stores=sorted(entity_map.stores),
            services=sorted(services),
        )
    validate_composite(fixture_set, entity_map)
    payloads = {plan.payload_ref: read_confined_text(app_dir, plan.payload_ref) for plan in fixture_set.plans}
    schemas = {
        ref.service: read_confined_text(app_dir, ref.schema_ref) if ref.schema_ref else None for ref in spec.stores
    }
    return CompositeDataset(
        spec=spec, entity_map=entity_map, fixture_set=fixture_set, payloads=payloads, schemas=schemas
    )


class SandboxCompositeStore:
    """One store service of the sandbox, driven through the runner (``CompositeStore`` protocol)."""

    def __init__(self, runner: Any, runtime_id: str, *, service: str, engine: str, schema: str | None) -> None:
        self.store_id = service
        self.engine = engine
        self._runner = runner
        self._runtime_id = runtime_id
        self._schema = schema

    async def reset(self) -> None:
        engine = await self._runner.composite_reset(self._runtime_id, self.store_id, schema=self._schema)
        if engine != self.engine:
            raise _invalid("the store service runs another engine than its plan", "engine_mismatch")

    async def load(self, plan: StorePlan, payload: str) -> None:
        result = await self._runner.composite_load(
            self._runtime_id, self.store_id, fmt=plan.format, payload=payload, schema=self._schema
        )
        if not result.get("loaded"):
            raise StoreLoadRejected(str(result.get("error_class") or "load_failed"))

    async def keys(self, binding: EntityBinding) -> list[str]:
        values = await self.field_values(binding.locator, binding.key_field)
        return [v for v in values if v is not None]

    async def field_values(self, locator: str, field: str) -> list[str | None]:
        values: list[str | None] = await self._runner.composite_observe(
            self._runtime_id, self.store_id, locator=locator, field=field
        )
        return values


class SandboxApplication:
    """The held services of the sandbox as the barrier's ``ApplicationControl``."""

    def __init__(self, runner: Any, runtime_id: str) -> None:
        self._runner = runner
        self._runtime_id = runtime_id

    async def is_running(self) -> bool:
        return bool(await self._runner.services_running(self._runtime_id))

    async def start(self) -> None:
        await self._runner.start_services(self._runtime_id)

    async def stop(self) -> None:
        await self._runner.stop_services(self._runtime_id)


class CompositeRestorer:
    """``stop -> restore behind the barrier -> start`` for one sandbox, once per evaluation."""

    def __init__(
        self,
        dataset: CompositeDataset,
        runner: Any,
        runtime_id: str,
        *,
        on_report: Callable[[CompositeBarrierReport], Awaitable[None]] | None = None,
    ) -> None:
        stores = [
            SandboxCompositeStore(
                runner, runtime_id, service=plan.store_id, engine=plan.engine, schema=dataset.schemas.get(plan.store_id)
            )
            for plan in dataset.fixture_set.plans
        ]
        self.barrier = LoadBarrier(dataset.fixture_set, dataset.entity_map, stores, dataset.payloads)
        self.app = SandboxApplication(runner, runtime_id)
        self.on_report = on_report
        self.reports: list[CompositeBarrierReport] = []

    async def __call__(self) -> CompositeBarrierReport:
        if await self.app.is_running():
            await self.app.stop()  # a non-atomic restore is only allowed on a stopped application
        report = await self.barrier.restore(self.app)
        self.reports.append(report)
        if self.on_report is not None:
            await self.on_report(report)
        if report.state != "released":
            raise CompositeBarrierFailed(report)
        await self.barrier.start_application(self.app)
        return report


def barrier_summary(report: CompositeBarrierReport) -> dict[str, Any]:
    """Run-report form of a barrier report (store ids, counts, finding codes; synthetic ids only)."""
    return report.model_dump(mode="json")


__all__ = [
    "COMPOSITE_LIMITATION",
    "CompositeBarrierFailed",
    "CompositeDataset",
    "CompositeRestorer",
    "SandboxApplication",
    "SandboxCompositeStore",
    "StoreLoadRejected",
    "barrier_summary",
    "load_composite",
]
