# SPDX-License-Identifier: Apache-2.0
"""Export canonical JSON Schemas to ``/schemas`` (contract-first, checked for drift in CI).

Usage: ``uv run python -m bugclone_domain.schemas --out schemas`` or ``--check`` to fail on drift.
"""

from __future__ import annotations

import argparse
import json
import sys
from enum import Enum
from pathlib import Path
from typing import Any

from pydantic import BaseModel, TypeAdapter

from bugclone_domain.compile import ExecutablePlan
from bugclone_domain.enums import ErrorCode
from bugclone_domain.errors import ErrorBody, ErrorEnvelope
from bugclone_domain.models import api as api_models
from bugclone_domain.models.app import AppSpec, LaunchManifest
from bugclone_domain.models.approvals import ApprovalDecision
from bugclone_domain.models.browser import UiPlan, UiResult
from bugclone_domain.models.capsule import CapsuleManifest, CapsulePortability
from bugclone_domain.models.case import CaseSpec
from bugclone_domain.models.dataset import DatasetSchema, Fixture, ScopedPredicate
from bugclone_domain.models.discovery import ActionSpec, DiscoverySpec, FindingSpec, InvariantSpec
from bugclone_domain.models.engine import EngineRequest, EngineResponse
from bugclone_domain.models.evidence import EvidenceBundle
from bugclone_domain.models.faults import FaultEventLog
from bugclone_domain.models.oracle import ExecutionReceipt, OracleResult, OracleSpec, TestPlan
from bugclone_domain.models.platform import (
    AdapterManifest,
    CompositeBarrierReport,
    DependencySpec,
    DeviceProfile,
    EventPlan,
    ExperimentResult,
    FixtureSet,
    LogicalEntityMap,
    StoreSpec,
)
from bugclone_domain.models.visual import VisualTimeline

SCHEMAS: dict[str, type[BaseModel]] = {
    "case.v1.json": CaseSpec,
    "app-spec.v1.json": AppSpec,
    "launch-manifest.v1.json": LaunchManifest,
    "oracle.v1.json": OracleSpec,
    "test-plan.v1.json": TestPlan,
    "oracle-result.v1.json": OracleResult,
    "execution-receipt.v1.json": ExecutionReceipt,
    "capsule.v1.json": CapsuleManifest,
    "dataset-schema.v1.json": DatasetSchema,
    "fixture.v1.json": Fixture,
    "scoped-predicate.v1.json": ScopedPredicate,
    "engine-request.v1.json": EngineRequest,
    "engine-response.v1.json": EngineResponse,
    "evidence-bundle.v1.json": EvidenceBundle,
    "discovery-spec.v1.json": DiscoverySpec,
    "action-spec.v1.json": ActionSpec,
    "invariant.v1.json": InvariantSpec,
    "finding.v1.json": FindingSpec,
    "adapter-manifest.v1.json": AdapterManifest,
    "store-spec.v1.json": StoreSpec,
    "fixture-set.v1.json": FixtureSet,
    "dependency-spec.v1.json": DependencySpec,
    "event-plan.v1.json": EventPlan,
    "device-profile.v1.json": DeviceProfile,
    "experiment-result.v1.json": ExperimentResult,
    "executable-plan.v1.json": ExecutablePlan,
    "ui-plan.v1.json": UiPlan,
    "ui-result.v1.json": UiResult,
    # added in contracts 0.11
    "visual-timeline.v1.json": VisualTimeline,
    "capsule-portability.v1.json": CapsulePortability,
    "fault-events.v1.json": FaultEventLog,
    # added in contracts 0.12 (FP-06)
    "logical-entity-map.v1.json": LogicalEntityMap,
    "composite-barrier-report.v1.json": CompositeBarrierReport,
}

#: Exported type: a pydantic model, a parametrized generic model (``Page[Any]``) or a string enum.
Exportable = type[BaseModel] | type[Enum]

#: REST contracts that live outside ``bugclone_domain.models.api`` but travel over the API: the error
#: envelope of every non-2xx response, the stable error codes, the approval decision body and the
#: generic cursor page (``items`` holds the DTO named by the endpoint).
API_EXTRA_SCHEMAS: dict[str, Exportable] = {
    "api/ErrorEnvelope.json": ErrorEnvelope,
    "api/ErrorBody.json": ErrorBody,
    "api/ErrorCode.json": ErrorCode,
    "api/ApprovalDecision.json": ApprovalDecision,
    "api/Page.json": api_models.Page[Any],
}

PAGE_DESCRIPTION = (
    "Cursor pagination envelope (limit default 20, max 100). `items` holds the DTO named by the endpoint; "
    "pass `next_cursor` as `cursor` to fetch the next page; null means the last page. Cursors are opaque."
)


def api_schemas() -> dict[str, Exportable]:
    """Every public REST contract, exported under ``schemas/api/`` for TypeScript type generation."""
    out: dict[str, Exportable] = {}
    for name in sorted(dir(api_models)):
        obj = getattr(api_models, name)
        if (
            isinstance(obj, type)
            and issubclass(obj, BaseModel)
            and obj.__module__ == api_models.__name__
            and name != "Page"
        ):
            out[f"api/{name}.json"] = obj
    out.update(API_EXTRA_SCHEMAS)
    return out


def schema_name(model: Exportable) -> str:
    """Title and ``$id`` name: the class name, or the generic origin for ``Page[Any]``."""
    if isinstance(model, type) and issubclass(model, BaseModel):
        origin = model.__pydantic_generic_metadata__.get("origin")
        if origin is not None:
            return origin.__name__
    return model.__name__


def render(model: Exportable) -> str:
    name = schema_name(model)
    schema: dict[str, Any]
    if isinstance(model, type) and issubclass(model, BaseModel):
        schema = model.model_json_schema(by_alias=True)
    else:
        schema = TypeAdapter(model).json_schema(by_alias=True)
    if name != schema.get("title"):
        schema["title"] = name
        if name == "Page":
            schema["description"] = PAGE_DESCRIPTION
    schema["$schema"] = "https://json-schema.org/draft/2020-12/schema"
    schema["$id"] = f"https://bugclone.dev/schemas/{name}"
    return json.dumps(schema, indent=2, sort_keys=True, ensure_ascii=False) + "\n"


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--out", default="schemas")
    parser.add_argument("--check", action="store_true", help="fail if files differ (drift)")
    args = parser.parse_args(argv)
    out = Path(args.out)
    out.mkdir(parents=True, exist_ok=True)
    drift: list[str] = []
    (out / "api").mkdir(parents=True, exist_ok=True)
    for name, model in {**SCHEMAS, **api_schemas()}.items():
        text = render(model)
        path = out / name
        if args.check:
            if not path.exists() or path.read_text(encoding="utf-8") != text:
                drift.append(name)
        else:
            path.write_text(text, encoding="utf-8", newline="\n")
    if drift:
        print("schema drift detected: " + ", ".join(drift), file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
