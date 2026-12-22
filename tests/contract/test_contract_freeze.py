# SPDX-License-Identifier: Apache-2.0
"""Public contract freeze (NFR-21, FP-30; stage 29 GA item 8.2).

The v1 baseline under ``specs/026-benchmark-final-release/contracts/v1/`` snapshots the public surface of
the REST API, the CLI (commands, options, exit codes), the MCP tools, the JSON schemas (capsule format
included) and the protocol version identifiers. ``scripts/spec/check_contract_freeze.py`` fails on a breaking
change unless the contract's major version changed or the deprecation register lists the change.
"""

from __future__ import annotations

import copy
import importlib.util
import json
import shutil
import subprocess
import sys
from collections.abc import Callable
from pathlib import Path
from types import ModuleType
from typing import Any

import pytest

REPO_ROOT = Path(__file__).resolve().parents[2]
ScriptRunner = Callable[..., subprocess.CompletedProcess[str]]
SCRIPT = "scripts/spec/check_contract_freeze.py"
FREEZE_DIR = REPO_ROOT / "specs" / "026-benchmark-final-release" / "contracts" / "v1"


def _load() -> ModuleType:
    spec = importlib.util.spec_from_file_location("check_contract_freeze", REPO_ROOT / SCRIPT)
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


freeze = _load()


def _keys(changes: list[Any], kind: str = "breaking") -> list[str]:
    return [c.key for c in changes if c.kind == kind]


def _doc(**props: Any) -> dict[str, Any]:
    return {"type": "object", "properties": props, "required": [], "$defs": {}}


# ---------------------------------------------------------------------------- JSON schemas
@pytest.mark.req("NFR-21", "FP-30")
def test_removing_a_property_or_narrowing_its_type_is_breaking() -> None:
    old = {"case.v1.json": freeze.reduce_schema(_doc(title={"type": "string"}, size={"type": ["integer", "null"]}))}
    new = {"case.v1.json": freeze.reduce_schema(_doc(size={"type": "integer"}))}
    keys = _keys(freeze.compare_json_schemas(old, new))
    assert "json-schemas:case.v1.json:#.title:removed" in keys
    assert "json-schemas:case.v1.json:#.size:type-changed" in keys


@pytest.mark.req("NFR-21", "FP-30")
def test_adding_an_optional_property_is_additive_and_a_required_one_is_breaking() -> None:
    old = {"a.v1.json": freeze.reduce_schema(_doc(x={"type": "string"}))}
    optional = _doc(x={"type": "string"}, y={"type": "string"})
    required = {**optional, "required": ["y"]}
    assert _keys(freeze.compare_json_schemas(old, {"a.v1.json": freeze.reduce_schema(optional)})) == []
    assert _keys(freeze.compare_json_schemas(old, {"a.v1.json": freeze.reduce_schema(optional)}), "additive") == [
        "json-schemas:a.v1.json:#.y:added"
    ]
    assert _keys(freeze.compare_json_schemas(old, {"a.v1.json": freeze.reduce_schema(required)})) == [
        "json-schemas:a.v1.json:#.y:now-required"
    ]


@pytest.mark.req("NFR-21", "FP-30")
def test_removed_enum_values_definitions_files_and_closed_objects_are_breaking() -> None:
    old_doc = _doc(state={"enum": ["A", "B"], "type": "string"})
    old_doc["$defs"] = {"Gone": {"type": "object"}, "Kept": {"type": "object"}}
    new_doc = _doc(state={"enum": ["A"], "type": "string"})
    new_doc["$defs"] = {"Kept": {"type": "object", "additionalProperties": False}}
    old = {"s.v1.json": freeze.reduce_schema(old_doc), "removed.v1.json": freeze.reduce_schema(_doc())}
    keys = _keys(freeze.compare_json_schemas(old, {"s.v1.json": freeze.reduce_schema(new_doc)}))
    assert "json-schemas:s.v1.json:#.state:enum-value-removed:B" in keys
    assert "json-schemas:s.v1.json:Gone:removed" in keys
    assert "json-schemas:s.v1.json:Kept:closed" in keys
    assert "json-schemas:removed.v1.json:removed" in keys


@pytest.mark.req("NFR-21", "FP-30")
def test_a_schema_version_major_bump_is_not_reported_as_breaking() -> None:
    def doc(version: str, **extra: Any) -> dict[str, Any]:
        return _doc(schema_version={"const": version, "type": "string"}, **extra)

    old = {"capsule.v1.json": freeze.reduce_schema(doc("bugclone.capsule.v1", legacy={"type": "string"}))}
    new = {"capsule.v1.json": freeze.reduce_schema(doc("bugclone.capsule.v2"))}
    changes = freeze.compare_json_schemas(old, new)
    assert _keys(changes) == []
    assert _keys(changes, "version-bump") == ["json-schemas:capsule.v1.json:major-bump"]


# ---------------------------------------------------------------------------- REST, CLI, MCP
def _op(**overrides: Any) -> dict[str, Any]:
    base: dict[str, Any] = {
        "parameters": {"query:limit": {"required": False, "types": ["integer"]}},
        "responses": {"200": {"application/json": ["ref:Page"]}, "404": {"application/json": ["ref:ErrorEnvelope"]}},
    }
    base.update(overrides)
    return base


@pytest.mark.req("NFR-21", "FP-30")
def test_rest_removals_new_required_parameters_and_removed_responses_are_breaking() -> None:
    old = {"paths": {"/api/v1/cases": {"get": _op()}, "/api/v1/runs": {"get": _op()}}, "components": {}}
    new_op = _op(
        parameters={
            "query:limit": {"required": True, "types": ["integer"]},
            "query:x": {"required": True, "types": []},
        },
        responses={"200": {"application/json": ["ref:Page"]}},
    )
    new = {"paths": {"/api/v1/cases": {"get": new_op}, "/api/v1/new": {"get": _op()}}, "components": {}}
    changes = freeze.compare_openapi(old, new)
    keys = _keys(changes)
    assert "openapi:/api/v1/runs:removed" in keys
    assert "openapi:GET /api/v1/cases:param:query:limit:now-required" in keys
    assert "openapi:GET /api/v1/cases:param:query:x:added" in keys
    assert "openapi:GET /api/v1/cases:response:404:removed" in keys
    assert "openapi:/api/v1/new:added" in _keys(changes, "additive")


@pytest.mark.req("NFR-21", "FP-30")
def test_cli_command_option_and_exit_code_changes_are_breaking() -> None:
    param = {"kind": "option", "required": False, "opts": ["--json"], "flag": True, "multiple": False}
    old = {
        "commands": {"replay": {"params": {"json_": param}}, "gone": {"params": {}}},
        "exit_codes": {"OK": 0, "DENIED": 14},
    }
    renamed = {**param, "opts": ["--output-json"]}
    new = {"commands": {"replay": {"params": {"json_": renamed}}}, "exit_codes": {"OK": 0, "DENIED": 16}}
    keys = _keys(freeze.compare_cli(old, new))
    assert "cli:gone:removed" in keys
    assert "cli:replay:json_:option-removed:--json" in keys
    assert "cli:exit-code:DENIED:changed" in keys


@pytest.mark.req("NFR-21", "FP-30")
def test_mcp_tool_removal_is_breaking_and_a_tool_contract_bump_is_a_version_bump() -> None:
    tool = {"input": freeze.reduce_schema(_doc(case_id={"type": "string"})), "output": {}, "read_only": True}
    old = {"tool_contract": "1", "tools": {"a": tool, "b": tool}, "resource_templates": ["bugclone://x/{id}"]}
    new = {"tool_contract": "1", "tools": {"a": {**tool, "read_only": False}}, "resource_templates": []}
    keys = _keys(freeze.compare_mcp(old, new))
    assert {"mcp:b:removed", "mcp:a:no-longer-read-only", "mcp:resource:bugclone://x/{id}:removed"} <= set(keys)
    bumped = freeze.compare_mcp(old, {**new, "tool_contract": "2"})
    assert _keys(bumped) == [] and _keys(bumped, "version-bump") == ["mcp:tool-contract:major-bump"]


@pytest.mark.req("NFR-21", "FP-30")
def test_the_deprecation_register_accepts_listed_changes_and_rejects_incomplete_entries(tmp_path: Path) -> None:
    change = freeze.Change("cli:gone:removed", "breaking", "command removed")
    entry = {
        "change": "cli:gone:*",
        "reason": "replaced by 'bugclone new'",
        "migration": "docs/upgrade-guide.md",
        "deprecated_in": "1.1.0",
        "removal_not_before": "2.0.0",
    }
    report = freeze.classify([change], [entry])
    assert report["breaking"] == [] and report["registered"][0]["register"] == "cli:gone:*"
    assert freeze.classify([change], [])["breaking"][0]["key"] == "cli:gone:removed"
    bad = tmp_path / "deprecations.yaml"
    bad.write_text("entries:\n  - change: cli:gone:removed\n", encoding="utf-8")
    with pytest.raises(ValueError, match="lacks reason"):
        freeze.load_register(bad)


# ---------------------------------------------------------------------------- the real baseline
@pytest.mark.req("NFR-21", "FP-30")
def test_current_contracts_have_no_unregistered_breaking_change_against_the_v1_baseline(
    run_script: ScriptRunner,
) -> None:
    result = run_script(SCRIPT, "--json")
    assert result.returncode == 0, result.stdout + result.stderr
    report = json.loads(result.stdout)
    assert report["breaking"] == []
    for surface in freeze.SURFACES:
        assert (FREEZE_DIR / f"{surface}.json").is_file()
    assert freeze.load_register(FREEZE_DIR / freeze.REGISTER_FILE) is not None


@pytest.mark.req("NFR-21", "FP-30")
def test_a_breaking_change_fails_the_check_and_blocks_the_baseline_update(
    run_script: ScriptRunner, tmp_path: Path
) -> None:
    work = tmp_path / "v1"
    shutil.copytree(FREEZE_DIR, work)
    cli = json.loads((work / "cli.json").read_text(encoding="utf-8"))
    tampered = copy.deepcopy(cli)
    # the baseline promises a command the product does not have: to the check, the command was removed
    tampered["commands"]["bctest-removed-command"] = {"params": {}}
    (work / "cli.json").write_text(json.dumps(tampered), encoding="utf-8")
    result = run_script(SCRIPT, "--json", "--freeze-dir", str(work))
    assert result.returncode == 1
    assert [b["key"] for b in json.loads(result.stdout)["breaking"]] == ["cli:bctest-removed-command:removed"]
    refused = run_script(SCRIPT, "--update", "--freeze-dir", str(work))
    assert refused.returncode == 1
    assert "bctest-removed-command" in (work / "cli.json").read_text(encoding="utf-8")
