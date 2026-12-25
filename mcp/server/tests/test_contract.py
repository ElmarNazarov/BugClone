# SPDX-License-Identifier: Apache-2.0
"""Tool contract (§10.4 table, §19.4, §21.8): names, strict schemas, annotations, no approval tool, CLI."""

from __future__ import annotations

import json
import subprocess
import sys

import jsonschema
import pytest

from bugclone_mcp.__main__ import main
from bugclone_mcp.tools import TOOLS, TOOLS_BY_NAME

SPEC_10_4 = {
    "bugclone_create_case": {"project_id", "title"},
    "bugclone_attach_artifact": {"case_id", "artifact_id", "role"},
    "bugclone_analyze_case": {"case_id"},
    "bugclone_start_run": {"case_id", "idempotency_key"},
    "bugclone_get_run": {"run_id"},
    "bugclone_list_hypotheses": {"case_id"},
    "bugclone_get_report": {"run_id"},
    "bugclone_list_artifacts": set(),
    "bugclone_request_capsule": {"run_id", "idempotency_key"},
    "bugclone_replay_capsule": {"capsule_id", "idempotency_key"},
    "bugclone_verify_fix": {"capsule_id", "approved_source_id", "idempotency_key"},
    "bugclone_cancel_run": {"run_id"},
    "bugclone_list_cases": {"project_id"},
}
#: Master §19.4 platform tools (``list_capabilities``, ``get_visual_comparison``, ``run_experiment``,
#: ``get_experiment``, ``compare_fix``) with their required arguments.
SPEC_19_4 = {
    "bugclone_list_capabilities": set(),
    "bugclone_get_visual_comparison": {"case_id"},
    "bugclone_run_experiment": {"case_id", "kind", "idempotency_key"},
    "bugclone_get_experiment": {"experiment_id"},
    "bugclone_compare_fix": {"run_id"},
}
SPEC_21_8 = {
    "bugclone_start_discovery",
    "bugclone_get_discovery_status",
    "bugclone_list_discovery_findings",
    "bugclone_get_discovery_coverage",
    "bugclone_review_discovery_finding",
    "bugclone_reproduce_discovery_finding",
    "bugclone_cancel_discovery",
}


@pytest.mark.req("FR-41", "FT-19")
def test_every_specified_tool_exists_with_its_required_arguments() -> None:
    for name, required in SPEC_10_4.items():
        spec = TOOLS_BY_NAME[name]
        assert set(spec.input_schema().get("required", [])) == required, name
    for name, required in SPEC_19_4.items():
        assert set(TOOLS_BY_NAME[name].input_schema().get("required", [])) == required, name
    assert SPEC_21_8 <= set(TOOLS_BY_NAME)
    assert TOOLS_BY_NAME["bugclone_compare_fix"].read_only is True
    assert TOOLS_BY_NAME["bugclone_get_experiment"].read_only is True
    assert "approved_spec_id" in TOOLS_BY_NAME["bugclone_start_run"].input_schema()["properties"]
    assert {"run_id", "kind"} <= set(TOOLS_BY_NAME["bugclone_list_artifacts"].input_schema()["properties"])


@pytest.mark.req("FR-41", "FT-19", "TH-15")
def test_schemas_are_strict_and_annotations_accurate() -> None:
    names = [t.name for t in TOOLS]
    assert len(names) == len(set(names))
    for spec in TOOLS:
        tool = spec.definition()
        assert tool.name.startswith("bugclone_")
        assert tool.inputSchema["type"] == "object"
        assert tool.inputSchema["additionalProperties"] is False, tool.name
        jsonschema.Draft202012Validator.check_schema(tool.inputSchema)
        assert tool.outputSchema is not None and tool.outputSchema["type"] == "object"
        jsonschema.Draft202012Validator.check_schema(tool.outputSchema)
        assert {"truncated", "untrusted_fields"} <= set(tool.outputSchema["properties"]), tool.name
        annotations = tool.annotations
        assert annotations is not None and annotations.openWorldHint is False
        if spec.read_only:
            assert annotations.readOnlyHint is True and annotations.destructiveHint is False
        assert tool.meta is not None and tool.meta["io.bugclone/tool_contract"] == "1"
        assert not any(word in tool.name for word in ("approve", "decide", "decision")), tool.name
    cancel = TOOLS_BY_NAME["bugclone_cancel_run"].definition().annotations
    get_run = TOOLS_BY_NAME["bugclone_get_run"].definition().annotations
    assert cancel is not None and cancel.destructiveHint is True
    assert get_run is not None and get_run.readOnlyHint is True


@pytest.mark.req("FR-41", "FT-19")
def test_schema_command_prints_the_contract(capsys: pytest.CaptureFixture[str]) -> None:
    assert main(["schema"]) == 0
    contract = json.loads(capsys.readouterr().out)
    assert contract["tool_contract"] == "1"
    assert {t["name"] for t in contract["tools"]} == set(TOOLS_BY_NAME)
    assert len(contract["prompts"]) == 3
    assert any(r["uri"] == "ui://bugclone/run-status.html" for r in contract["resources"])


@pytest.mark.req("FR-41", "NFR-25")
def test_cli_refuses_tokens_on_the_command_line() -> None:
    proc = subprocess.run(
        [sys.executable, "-m", "bugclone_mcp", "serve", "--transport", "stdio", "--token", "bct_secret"],
        capture_output=True,
        text=True,
        timeout=60,
        check=False,
    )
    assert proc.returncode != 0
    assert "unrecognized arguments" in proc.stderr
    assert proc.stdout == ""


@pytest.mark.req("FR-41")
def test_version_command(capsys: pytest.CaptureFixture[str]) -> None:
    assert main(["version"]) == 0
    assert capsys.readouterr().out.strip() == "1.0.0"
