# SPDX-License-Identifier: Apache-2.0
from __future__ import annotations

import json
from pathlib import Path

import jsonschema
import pytest
import yaml

from bugclone_adapter_sdk import (
    AdapterLifecycleError,
    AppManifest,
    app_spec_from_manifest,
    find_app_manifest,
    is_pinned_image,
    load_app_manifest,
    parse_app_manifest,
)
from bugclone_adapter_sdk.schema_export import default_schema_path, main, render
from bugclone_domain.models.app import AppSourceLock, HealthcheckKind

VALID = """
schema_version: bugclone.app-manifest.v1
name: shop
adapter: fastapi-postgres
services:
  - name: db
    role: target_database
    image: postgres:17.5-alpine
    internal_port: 5432
    env: {POSTGRES_DB: shop, POSTGRES_USER: shop}
    env_keys: [POSTGRES_PASSWORD]
  - name: api
    role: backend
    build: {context: ., dockerfile: Dockerfile}
    internal_port: 8000
    health: {kind: http_ready, path: /healthz}
    env: {DB_HOST: db, APP_TEST_MODE: "1"}
    env_keys: [POSTGRES_PASSWORD]
    depends_on: [db]
database: {service: db, engine: postgresql, schema: schema.sql, name: shop}
api_service: api
openapi: openapi.json
roles: [clerk]
synthetic_accounts:
  - {id: clerk-01, role: clerk}
auth:
  scheme: bearer
  issue_command: {service: api, argv: [python, -m, app.issue_tokens]}
oracles: [oracle.yaml]
"""


@pytest.mark.req("FR-10", "FP-02")
def test_valid_manifest_converts_to_app_spec() -> None:
    manifest = parse_app_manifest(VALID)
    spec = app_spec_from_manifest(manifest, source=AppSourceLock(commit="abc", snapshot_sha256="f" * 64))
    assert spec.adapter == "fastapi-postgres"
    assert [s.name for s in spec.services] == ["db", "api"]
    db, api = spec.services
    assert db.healthcheck.kind == HealthcheckKind.PG_READY and db.healthcheck.port == 5432
    assert api.healthcheck.kind == HealthcheckKind.HTTP_READY and api.healthcheck.port == 8000
    assert api.build_context_ref == "." and api.dockerfile == "Dockerfile"
    assert spec.database_service == "db" and spec.api_service == "api"
    assert spec.schema_sql_path == "schema.sql" and spec.openapi_path == "openapi.json"
    assert spec.env_keys == ["POSTGRES_PASSWORD"]
    assert spec.synthetic_accounts == ["clerk-01"]
    assert any("bearer tokens minted at seed time" in n for n in spec.notes)


@pytest.mark.req("FR-10", "TH-13")
@pytest.mark.parametrize(
    ("patch", "fragment"),
    [
        ({"env": {"DB_PASSWORD": "hunter2-but-longer"}}, "looks like a credential"),
        ({"env": {"DATABASE": "postgres://u:pw@db/x"}}, "looks like a credential"),
        ({"env": {"HOST_HOME": "${HOME}"}}, "host interpolation"),
    ],
)
def test_secret_literals_are_rejected_without_echoing_values(patch: dict, fragment: str) -> None:
    raw = yaml.safe_load(VALID)
    raw["services"][1]["env"] = patch["env"]
    with pytest.raises(AdapterLifecycleError) as info:
        parse_app_manifest(yaml.safe_dump(raw))
    assert info.value.lifecycle_code == "schema_mismatch"
    assert fragment in info.value.message
    for value in patch["env"].values():
        assert value not in info.value.message


@pytest.mark.req("FR-10", "FR-11")
@pytest.mark.parametrize(
    ("mutate", "fragment"),
    [
        (lambda m: m["services"][0].update(image="postgres:latest"), "pinned"),
        (lambda m: m["services"][0].update(image="postgres"), "pinned"),
        (lambda m: m["database"].update(schema="../outside.sql"), "snapshot"),
        (lambda m: m["database"].update(schema="/etc/passwd"), "relative"),
        (lambda m: m["services"][1].update(depends_on=["cache"]), "unknown services"),
        (lambda m: m.update(api_service="web"), "not a declared service"),
        (lambda m: m["synthetic_accounts"].append({"id": "x-1", "role": "admin"}), "undeclared roles"),
        (lambda m: m["services"][1].pop("build"), "exactly one of image or build"),
        (lambda m: m.update(unexpected=True), "Extra inputs"),
        (lambda m: m["auth"].pop("issue_command"), "issue_command"),
    ],
)
def test_invalid_manifests_are_schema_mismatch(mutate, fragment: str) -> None:
    raw = yaml.safe_load(VALID)
    mutate(raw)
    with pytest.raises(AdapterLifecycleError) as info:
        parse_app_manifest(yaml.safe_dump(raw))
    assert info.value.lifecycle_code == "schema_mismatch"
    assert fragment in info.value.message


@pytest.mark.req("FP-01", "TH-06")
def test_corrupt_and_hostile_yaml_is_corrupt_artifact() -> None:
    with pytest.raises(AdapterLifecycleError) as info:
        parse_app_manifest("services: [unclosed\n")
    assert info.value.lifecycle_code == "corrupt_artifact"
    bomb = "a: &a [x, x]\n" + "".join(
        f"b{i}: &b{i} [*{'a' if i == 0 else f'b{i - 1}'}, *{'a' if i == 0 else f'b{i - 1}'}]\n" for i in range(40)
    )
    with pytest.raises(AdapterLifecycleError) as info:
        parse_app_manifest(bomb)
    assert info.value.lifecycle_code == "corrupt_artifact"
    with pytest.raises(AdapterLifecycleError) as info:
        parse_app_manifest("x" * (300 * 1024))
    assert info.value.lifecycle_code == "corrupt_artifact"
    with pytest.raises(AdapterLifecycleError) as info:
        parse_app_manifest("- just\n- a list\n")
    assert info.value.lifecycle_code == "schema_mismatch"


@pytest.mark.req("FP-01", "FR-49")
def test_unsupported_schema_version_is_schema_mismatch() -> None:
    with pytest.raises(AdapterLifecycleError) as info:
        parse_app_manifest(VALID.replace("bugclone.app-manifest.v1", "bugclone.app-manifest.v9"))
    assert info.value.lifecycle_code == "schema_mismatch"


@pytest.mark.req("FR-10")
def test_find_and_load_from_directory(tmp_path: Path) -> None:
    assert find_app_manifest(tmp_path) is None
    (tmp_path / "bugclone.app.yaml").write_text(VALID, encoding="utf-8")
    path = find_app_manifest(tmp_path)
    assert path is not None
    manifest = load_app_manifest(path)
    assert manifest.name == "shop"
    assert "schema.sql" in manifest.referenced_paths()
    with pytest.raises(AdapterLifecycleError) as info:
        load_app_manifest(tmp_path / "missing.yaml")
    assert info.value.lifecycle_code == "missing_dependency"


@pytest.mark.req("FR-10")
def test_pinned_image_rules() -> None:
    assert is_pinned_image("postgres:17.5-alpine")
    assert is_pinned_image("ghcr.io/acme/api:1.2.3")
    assert is_pinned_image("postgres@sha256:" + "a" * 64)
    assert is_pinned_image("localhost:5000/api:1.0")
    assert not is_pinned_image("postgres")
    assert not is_pinned_image("postgres:latest")
    assert not is_pinned_image("localhost:5000/api")
    assert not is_pinned_image("UPPER/case:1")


@pytest.mark.req("FP-01", "FR-10", "FR-49")
def test_committed_json_schema_has_no_drift_and_validates_manifest() -> None:
    path = default_schema_path()
    assert path.read_text(encoding="utf-8") == render(), "run: uv run bugclone-export-app-schema"
    assert main(["--check"]) == 0
    schema = json.loads(path.read_text(encoding="utf-8"))
    jsonschema.Draft202012Validator.check_schema(schema)
    jsonschema.validate(yaml.safe_load(VALID), schema)
    bad = yaml.safe_load(VALID)
    bad["services"][0]["role"] = "spaceship"
    with pytest.raises(jsonschema.ValidationError):
        jsonschema.validate(bad, schema)


@pytest.mark.req("FP-01")
def test_schema_check_detects_drift(tmp_path: Path) -> None:
    out = tmp_path / "schema.json"
    assert main(["--out", str(out)]) == 0
    assert main(["--out", str(out), "--check"]) == 0
    out.write_text("{}", encoding="utf-8")
    assert main(["--out", str(out), "--check"]) == 1


@pytest.mark.req("FR-10")
def test_manifest_model_is_strict() -> None:
    assert AppManifest.model_config.get("extra") == "forbid"


BEARER_0_11 = VALID.replace(
    "  issue_command: {service: api, argv: [python, -m, app.issue_tokens]}\n",
    "  issue_command: {service: api, argv: [python, -m, app.issue_tokens], env: {APP_TEST_MODE: '1'}}\n"
    "  accounts: [clerk-01]\n"
    "  token_table: public.api_tokens\n",
)


@pytest.mark.req("FR-10", "FP-02")
def test_app_spec_carries_typed_actor_auth() -> None:
    manifest = parse_app_manifest(BEARER_0_11)
    spec = app_spec_from_manifest(manifest, source=AppSourceLock(commit="abc", snapshot_sha256="f" * 64))
    assert spec.auth is not None and spec.auth == manifest.auth
    assert spec.auth.scheme == "bearer" and spec.auth.header == "Authorization"
    assert spec.auth.issue_command is not None and spec.auth.issue_command.service == "api"
    assert spec.auth.issue_command.env == {"APP_TEST_MODE": "1"}
    assert spec.auth.accounts == ["clerk-01"] and spec.auth.token_table == "public.api_tokens"
    dumped = json.loads(spec.model_dump_json())
    assert dumped["auth"]["accounts"] == ["clerk-01"]
    # No auth declared: the AppSpec stays without an auth block (its hash is unchanged).
    raw = yaml.safe_load(VALID)
    raw.pop("auth")
    plain = app_spec_from_manifest(
        parse_app_manifest(yaml.safe_dump(raw)), source=AppSourceLock(commit="abc", snapshot_sha256="f" * 64)
    )
    assert plain.auth is None and "auth" not in json.loads(plain.model_dump_json())


@pytest.mark.req("FR-10", "TH-05")
@pytest.mark.parametrize("service", ["api", "warehouse-api-v2-main-2025-x9q"])
def test_auth_note_is_not_credential_like(service: str) -> None:
    privacy = pytest.importorskip("bugclone_privacy")
    raw = yaml.safe_load(BEARER_0_11)
    raw["services"][1]["name"] = service
    raw["api_service"] = service
    raw["auth"]["issue_command"]["service"] = service
    spec = app_spec_from_manifest(
        parse_app_manifest(yaml.safe_dump(raw)), source=AppSourceLock(commit="abc", snapshot_sha256="f" * 64)
    )
    notes = [n for n in spec.notes if "bearer tokens minted at seed time" in n]
    assert notes == [
        f"synthetic actors (issuer service {service!r}): bearer tokens minted at seed time, declared in AppSpec.auth"
    ]
    # Neither the note alone nor its YAML serialization (as written into capsules) trips a privacy rule.
    for text in (notes[0], yaml.safe_dump({"notes": notes})):
        result = privacy.scan_text(text)
        assert result.findings == [] and result.redacted == text


@pytest.mark.req("FR-10", "FR-11")
@pytest.mark.parametrize(
    ("mutate", "fragment"),
    [
        (lambda m: m["auth"].update(accounts=["ghost-01"]), "undeclared synthetic accounts"),
        (lambda m: m["auth"].update(accounts=["clerk-01", "clerk-01"]), "must not repeat"),
        (lambda m: m["auth"].update(token_table="api tokens; drop"), "token_table"),
        (lambda m: m["auth"]["issue_command"].update(env={"APP_TEST_MODE": "1\n2"}), "line breaks"),
        (lambda m: m.update(auth={"scheme": "none", "accounts": ["clerk-01"]}), "need auth.scheme=bearer"),
    ],
)
def test_invalid_actor_auth_is_schema_mismatch(mutate, fragment: str) -> None:
    raw = yaml.safe_load(BEARER_0_11)
    mutate(raw)
    with pytest.raises(AdapterLifecycleError) as info:
        parse_app_manifest(yaml.safe_dump(raw))
    assert info.value.lifecycle_code == "schema_mismatch"
    assert fragment in info.value.message
