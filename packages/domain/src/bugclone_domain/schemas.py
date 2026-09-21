"""Export canonical JSON Schemas to ``/schemas`` (contract-first, checked for drift in CI).

Usage: ``uv run bugclone-export-schemas --out schemas`` or ``--check`` to fail on drift.
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

from pydantic import BaseModel

from bugclone_domain.compile import ExecutablePlan
from bugclone_domain.models import api as api_models
from bugclone_domain.models.app import AppSpec, LaunchManifest
from bugclone_domain.models.capsule import CapsuleManifest
from bugclone_domain.models.case import CaseSpec
from bugclone_domain.models.dataset import DatasetSchema, Fixture, ScopedPredicate
from bugclone_domain.models.discovery import ActionSpec, DiscoverySpec, FindingSpec, InvariantSpec
from bugclone_domain.models.engine import EngineRequest, EngineResponse
from bugclone_domain.models.evidence import EvidenceBundle
from bugclone_domain.models.oracle import ExecutionReceipt, OracleResult, OracleSpec, TestPlan
from bugclone_domain.models.platform import (
    AdapterManifest,
    DependencySpec,
    DeviceProfile,
    EventPlan,
    ExperimentResult,
    FixtureSet,
    StoreSpec,
)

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
}


def api_schemas() -> dict[str, type[BaseModel]]:
    """Every public REST DTO, exported under ``schemas/api/`` for TypeScript type generation."""
    out: dict[str, type[BaseModel]] = {}
    for name in sorted(dir(api_models)):
        obj = getattr(api_models, name)
        if (
            isinstance(obj, type)
            and issubclass(obj, BaseModel)
            and obj.__module__ == api_models.__name__
            and name != "Page"
        ):
            out[f"api/{name}.json"] = obj
    return out


def render(model: type[BaseModel]) -> str:
    schema = model.model_json_schema(by_alias=True)
    schema["$schema"] = "https://json-schema.org/draft/2020-12/schema"
    schema["$id"] = f"https://bugclone.dev/schemas/{model.__name__}"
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
