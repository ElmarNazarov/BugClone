"""Leak gate of capsule packaging: the adapter's token-issue note is the only masked text (FR-33)."""

from __future__ import annotations

import pytest
from orch_testkit import WAREHOUSE_DIR

from bugclone_capsule._serialize import yaml_bytes
from bugclone_discovery.appmodel import load_app
from bugclone_orchestrator.workflow.packaging import APP_SPEC_FILE, mask_adapter_notes
from bugclone_privacy import leak_gate

pytestmark = pytest.mark.security


def _warehouse_spec() -> object:
    return load_app(WAREHOUSE_DIR).app_spec


@pytest.mark.req("FR-33", "FP-28")
def test_the_adapter_token_issue_note_of_a_bearer_app_does_not_block_its_capsule() -> None:
    spec = _warehouse_spec()
    raw = yaml_bytes(spec)
    assert leak_gate({APP_SPEC_FILE: raw}).gate.value == "BLOCKED", "the unmasked note trips the gate"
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

    raw = yaml_bytes(_warehouse_spec())
    monkeypatch.setattr(packaging, "_flagged", lambda note: False)
    assert mask_adapter_notes(raw) == (raw, 0)
