# SPDX-License-Identifier: Apache-2.0
"""Public JSON Schema contracts (Master §20.4, SDD-04, NFR-21).

* every file under ``schemas/`` is a valid JSON Schema Draft 2020-12 document, UTF-8 without BOM,
  LF line endings, with a stable ``$id`` and ``title``;
* the published schemas are exactly what ``bugclone_domain`` exports (no drift, no orphans);
* sample documents round-trip through the domain models and validate against the published schema
  in their normalized form; invalid samples are rejected by the model and, where the rule is
  structural, by the schema as well.
"""

from __future__ import annotations

import json
from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest
import yaml
from jsonschema import Draft202012Validator
from pydantic import BaseModel, ValidationError

from bugclone_domain.schemas import SCHEMAS, api_schemas, render

DRAFT_2020_12 = "https://json-schema.org/draft/2020-12/schema"
REPO_ROOT = Path(__file__).resolve().parents[2]
SCHEMA_DIR = REPO_ROOT / "schemas"
SCHEMA_FILES = sorted(SCHEMA_DIR.rglob("*.json"))

#: Sample document -> (schema file, raw document must also satisfy the schema).
#: The oracle sample uses the shorthand value references accepted by the model but not yet by the
#: exported schema (contract gap GAP-01), so only its normalized form is schema-checked.
VALID_SAMPLES: dict[str, tuple[str, bool]] = {
    "valid/case.json": ("case.v1.json", True),
    "valid/app-spec.yaml": ("app-spec.v1.json", True),
    "valid/oracle.yaml": ("oracle.v1.json", False),
    "valid/discovery-spec.yaml": ("discovery-spec.v1.json", True),
    "valid/capsule-manifest.json": ("capsule.v1.json", True),
    "valid/evidence-bundle.json": ("evidence-bundle.v1.json", True),
}

#: Invalid sample -> (schema file, the published schema must reject it too).
#: Path safety of capsule files is enforced by the model's validator; the schema still rejects the
#: sample because of its malformed digest.
INVALID_SAMPLES: dict[str, tuple[str, bool]] = {
    "invalid/capsule-path-traversal.json": ("capsule.v1.json", True),
    "invalid/discovery-unknown-capability.yaml": ("discovery-spec.v1.json", True),
    "invalid/case-wrong-schema-version.json": ("case.v1.json", True),
    "invalid/app-spec-host-network.yaml": ("app-spec.v1.json", True),
}


def _rel(path: Path) -> str:
    return path.relative_to(REPO_ROOT).as_posix()


def _load_sample(path: Path) -> Any:
    text = path.read_text(encoding="utf-8")
    return json.loads(text) if path.suffix == ".json" else yaml.safe_load(text)


def _schema(name: str) -> dict[str, Any]:
    return json.loads((SCHEMA_DIR / name).read_text(encoding="utf-8"))


def _errors(schema: dict[str, Any], document: Any) -> list[str]:
    validator = Draft202012Validator(schema)
    return [f"{'/'.join(map(str, e.absolute_path)) or '<root>'}: {e.message}" for e in validator.iter_errors(document)]


@pytest.mark.req("SDD-04")
def test_schema_directory_is_populated() -> None:
    assert SCHEMA_FILES, "schemas/ is empty; run `uv run bugclone-export-schemas --out schemas`"


@pytest.mark.req("SDD-04", "NFR-21")
@pytest.mark.parametrize("path", SCHEMA_FILES, ids=_rel)
def test_schema_is_valid_draft_2020_12(path: Path) -> None:
    raw = path.read_bytes()
    assert not raw.startswith(b"\xef\xbb\xbf"), "UTF-8 BOM"
    assert b"\r\n" not in raw, "CRLF line endings"
    schema = json.loads(raw.decode("utf-8"))
    assert schema.get("$schema") == DRAFT_2020_12
    Draft202012Validator.check_schema(schema)
    assert isinstance(schema.get("$id"), str) and schema["$id"].startswith("https://")
    assert isinstance(schema.get("title"), str) and schema["title"]


@pytest.mark.req("SDD-04", "NFR-21")
def test_schema_ids_are_unique() -> None:
    ids: dict[str, str] = {}
    for path in SCHEMA_FILES:
        schema_id = json.loads(path.read_text(encoding="utf-8"))["$id"]
        assert schema_id not in ids, f"{_rel(path)} reuses $id of {ids.get(schema_id)}"
        ids[schema_id] = _rel(path)


def _exported() -> dict[str, type[BaseModel]]:
    # api_schemas() keys already carry the ``api/`` prefix.
    return {**SCHEMAS, **api_schemas()}


@pytest.mark.req("SDD-04", "SDD-08", "NFR-21")
def test_published_schemas_match_domain_models() -> None:
    exported = _exported()
    published = {path.relative_to(SCHEMA_DIR).as_posix() for path in SCHEMA_FILES}
    missing = sorted(set(exported) - published)
    orphans = sorted(published - set(exported))
    assert not missing, f"domain models without a published schema: {missing}"
    assert not orphans, f"published schemas no model exports (silent contract narrowing): {orphans}"
    drift = [
        name for name, model in exported.items() if (SCHEMA_DIR / name).read_text(encoding="utf-8") != render(model)
    ]
    assert not drift, f"schema drift, re-export with `uv run bugclone-export-schemas --out schemas`: {drift}"


@pytest.mark.req("SDD-04", "NFR-21")
@pytest.mark.parametrize("sample", sorted(VALID_SAMPLES))
def test_valid_sample_round_trips_through_domain_model(sample: str, samples_dir: Path) -> None:
    schema_name, raw_must_validate = VALID_SAMPLES[sample]
    model = SCHEMAS[schema_name]
    schema = _schema(schema_name)
    document = _load_sample(samples_dir / sample)

    parsed = model.model_validate(document)
    normalized = parsed.model_dump(mode="json", by_alias=True)
    assert _errors(schema, normalized) == []
    reparsed = model.model_validate(normalized)
    assert reparsed == parsed
    assert reparsed.model_dump(mode="json", by_alias=True) == normalized
    # The JSON text form is stable too (what API clients and capsule files carry).
    assert model.model_validate_json(json.dumps(normalized)) == parsed
    if raw_must_validate:
        assert _errors(schema, document) == []


@pytest.mark.req("SDD-04", "TH-06", "T-16")
@pytest.mark.parametrize("sample", sorted(INVALID_SAMPLES))
def test_invalid_sample_is_rejected(sample: str, samples_dir: Path) -> None:
    schema_name, schema_rejects = INVALID_SAMPLES[sample]
    document = _load_sample(samples_dir / sample)
    with pytest.raises(ValidationError):
        SCHEMAS[schema_name].model_validate(document)
    if schema_rejects:
        assert _errors(_schema(schema_name), document), f"{schema_name} accepted {sample}"


@pytest.mark.req("TH-06", "T-16")
def test_capsule_manifest_rejects_unsafe_paths(samples_dir: Path) -> None:
    base = _load_sample(samples_dir / "valid/capsule-manifest.json")
    model = SCHEMAS["capsule.v1.json"]
    for unsafe in ("../escape.sql", "/etc/passwd", "fixtures/../../x", "C:/Windows/x", "fixtures\\x.sql"):
        document = json.loads(json.dumps(base))
        document["files"][0]["path"] = unsafe
        with pytest.raises(ValidationError):
            model.model_validate(document)


@pytest.mark.req("SDD-04", "NFR-21")
def test_samples_cover_every_listed_file(samples_dir: Path) -> None:
    on_disk = {p.relative_to(samples_dir).as_posix() for p in samples_dir.rglob("*") if p.is_file()}
    assert on_disk == set(VALID_SAMPLES) | set(INVALID_SAMPLES)


@pytest.mark.req("SDD-04")
@pytest.mark.parametrize(
    ("schema_name", "mutate"),
    [
        ("case.v1.json", lambda d: d.update({"unexpected_field": 1})),
        ("discovery-spec.v1.json", lambda d: d.update({"mode": "unbounded"})),
        ("capsule.v1.json", lambda d: d.update({"verdict": "PROBABLY_FINE"})),
    ],
    ids=["case-extra-field", "discovery-mode", "capsule-verdict"],
)
def test_model_and_schema_agree_on_structural_violations(
    schema_name: str, mutate: Callable[[dict[str, Any]], None], samples_dir: Path
) -> None:
    sample = next(name for name, (schema, _) in VALID_SAMPLES.items() if schema == schema_name)
    document = _load_sample(samples_dir / sample)
    mutate(document)
    with pytest.raises(ValidationError):
        SCHEMAS[schema_name].model_validate(document)
    assert _errors(_schema(schema_name), document)
