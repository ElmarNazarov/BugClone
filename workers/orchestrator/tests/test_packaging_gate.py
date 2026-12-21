# SPDX-License-Identifier: Apache-2.0
"""Leak gate of capsule packaging: the adapter's token-issue note is the only masked text (FR-33)."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest
from orch_testkit import WAREHOUSE_DIR, demo_oracle

from bugclone_capsule._serialize import yaml_bytes
from bugclone_discovery.appmodel import load_app
from bugclone_orchestrator.workflow.packaging import APP_SPEC_FILE, mask_adapter_notes
from bugclone_privacy import leak_gate

pytestmark = pytest.mark.security


def _warehouse_spec() -> object:
    return load_app(WAREHOUSE_DIR).app_spec


LEGACY_NOTE = "auth: bearer tokens minted at seed time by service 'api' (json_account_token_map)"


@pytest.mark.req("FR-33", "FP-28")
def test_the_current_adapter_note_passes_the_gate_unmasked() -> None:
    """Since contracts 0.11 the SDK writes a neutral actor note that no privacy rule reads as a credential."""
    raw = yaml_bytes(_warehouse_spec())
    assert b"auth: bearer" not in raw
    assert leak_gate({APP_SPEC_FILE: raw}).gate.value == "PASSED"
    assert mask_adapter_notes(raw) == (raw, 0)


@pytest.mark.req("FR-33", "FP-28")
def test_the_legacy_adapter_token_issue_note_of_a_bearer_app_does_not_block_its_capsule() -> None:
    spec = _warehouse_spec()
    legacy = spec.model_copy(update={"notes": [*spec.notes, LEGACY_NOTE]})  # type: ignore[attr-defined]
    raw = yaml_bytes(legacy)
    assert leak_gate({APP_SPEC_FILE: raw}).gate.value == "BLOCKED", "the unmasked legacy note trips the gate"
    masked, count = mask_adapter_notes(raw)
    assert count == 1
    assert leak_gate({APP_SPEC_FILE: masked}).gate.value == "PASSED"
    assert masked.replace(b"'(adapter token-issue note)'", b"") == raw.replace(
        b"'auth: bearer tokens minted at seed time by service ''api'' (json_account_token_map)'", b""
    ), "nothing else in the file changes"


@pytest.mark.req("FR-33", "T-10")
@pytest.mark.parametrize(
    "note",
    [
        "auth: bearer tokens minted at seed time by service 'api' (json_account_token_map) wct_Zx81kQ2LmP0aR7sT9uVwXyZ1",
        "auth: Bearer wct_Zx81kQ2LmP0aR7sT9uVwXyZ1AbCdEfGh",
        "auth: bearer tokens minted at seed time by service 'API_TOKEN=wct_Zx81kQ2LmP0aR7s' (json_account_token_map)",
    ],
)
def test_anything_but_the_exact_adapter_note_is_still_scanned(note: str) -> None:
    spec = _warehouse_spec()
    tampered = spec.model_copy(update={"notes": [*spec.notes, note]})  # type: ignore[attr-defined]
    masked, _ = mask_adapter_notes(yaml_bytes(tampered))
    assert leak_gate({APP_SPEC_FILE: masked}).gate.value == "BLOCKED"


@pytest.mark.req("FR-33")
def test_the_note_is_exported_unmasked_once_the_scanner_no_longer_flags_it(monkeypatch: pytest.MonkeyPatch) -> None:
    """INTERFACES 7: the mask applies only while the privacy scanner reads the fixed adapter note as a
    credential; with a scanner that does not, the note is left in place (and still scanned)."""
    from bugclone_orchestrator.workflow import packaging

    spec = _warehouse_spec()
    raw = yaml_bytes(spec.model_copy(update={"notes": [*spec.notes, LEGACY_NOTE]}))  # type: ignore[attr-defined]
    monkeypatch.setattr(packaging, "_flagged", lambda note: False)
    assert mask_adapter_notes(raw) == (raw, 0)


def _fake_build(files: dict[str, bytes]) -> Any:
    def build(*, out_dir: Path, inputs: Any, **_: Any) -> None:
        for rel, data in files.items():
            target = out_dir / rel
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_bytes(data)

    return build


@pytest.mark.req("FR-33", "T-10")
def test_generated_tests_are_leak_gated_by_provenance(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Regression for c690b3e: the rendered pytest file reads tokens and DSNs from the environment at
    test time, and its credential-handling template tripped the leak gate, so every capsule with
    generated tests was BLOCKED. It is skipped only when byte-identical to the oracle renderer output for
    the capsule's own oracle; any other content in that file is still scanned."""
    from bugclone_capsule import CapsuleInputs
    from bugclone_oracle import render_pytest
    from bugclone_orchestrator.workflow import packaging

    oracle = demo_oracle()
    rendered = render_pytest(oracle)
    assert rendered is not None
    assert leak_gate({"tests/test_api.py": rendered.encode()}).gate.value == "BLOCKED", "the template trips rules"
    inputs = CapsuleInputs.model_construct(oracle=oracle)

    monkeypatch.setattr(packaging, "build_capsule", _fake_build({"tests/test_api.py": rendered.encode()}))
    gated = packaging._gate_sync(inputs, tmp_path / "trusted", [])
    assert gated.privacy.gate.value == "PASSED", gated.privacy_report
    assert any(n.startswith("tests/test_api.py: byte-identical") for n in gated.privacy_report["notes"])

    tampered = (rendered + "\nAPI_TOKEN = 'wct_Zx81kQ2LmP0aR7sT9uVwXyZ1AbCdEfGh'\n").encode()
    monkeypatch.setattr(packaging, "build_capsule", _fake_build({"tests/test_api.py": tampered}))
    assert packaging._gate_sync(inputs, tmp_path / "tampered", []).privacy.gate.value == "BLOCKED"


@pytest.mark.req("FR-33", "T-10")
def test_a_blocked_gate_reports_finding_counts_and_files_but_never_values() -> None:
    """Regression for c690b3e: a blocked gate left no finding counts or file names in the run report."""
    from bugclone_orchestrator.workflow.packaging import privacy_summary

    secret = "wct_Zx81kQ2LmP0aR7sT9uVwXyZ1AbCdEfGh"
    report = leak_gate({"tests/test_api.py": f"API_TOKEN = '{secret}'\n".encode(), "README.md": b"synthetic"})
    assert report.gate.value == "BLOCKED"
    summary = privacy_summary(report.model_dump(mode="json"))
    assert summary["files"] == ["tests/test_api.py"]
    assert sum(summary["counts_by_kind"].values()) == len(report.findings) > 0
    assert secret not in json.dumps(summary)
    assert privacy_summary(None) == {}
