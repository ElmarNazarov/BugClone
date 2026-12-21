# SPDX-License-Identifier: Apache-2.0
from __future__ import annotations

import json
from datetime import UTC, datetime
from typing import Any

import pytest

from bugclone_domain.models.oracle import (
    CommandObservation,
    ExecutionReceipt,
    HttpObservation,
    InfraStatus,
    SqlObservationResult,
    UiObservation,
)
from bugclone_runner.receipts import (
    bound_receipt,
    excerpt,
    infra_error_receipt,
    merge_receipts,
    parse_ui_result,
    receipt_size,
    tail_excerpt,
)

T0 = datetime(2026, 12, 1, tzinfo=UTC)


def _part(**kwargs: Any) -> ExecutionReceipt:
    data: dict[str, Any] = {
        "receipt_id": "r",
        "run_id": "run",
        "runtime_id": "rt",
        "started_at": T0,
        "finished_at": T0,
    }
    data.update(kwargs)
    return ExecutionReceipt.model_validate(data)


@pytest.mark.req("FR-24", "FR-21")
def test_merge_receipts_preserves_order_and_combines_infra() -> None:
    runner = _part(
        http=[HttpObservation(phase="setup", request="a", method="GET", path="/a", status=200)],
        sql=[SqlObservationResult(phase="observe", name="q")],
        variables={"x": 1},
        reached_actions=2,
        total_actions=2,
    )
    command = _part(
        commands=[CommandObservation(phase="actions", command="c", exit_code=0)],
        infra=InfraStatus(errors=["e1"]),
        reached_actions=1,
    )
    ui = _part(
        ui=[UiObservation(phase="observe", action_index=0, step_index=0, action="goto", ok=False)],
        infra=InfraStatus(browser_available=False, runner_ok=False, errors=["e1", "browser_image_missing"]),
        evidence_refs=["sha256:abc"],
        truncated=True,
    )
    merged = merge_receipts(
        [runner, command, ui],
        run_id="run",
        runtime_id="rt",
        candidate_hash="sha256:c",
        started_at=T0,
        finished_at=T0,
        total_actions=5,
        extra_infra=[InfraStatus(target_healthy=False, errors=["service_not_running:api"])],
        logs_excerpt={"api": "log"},
    )
    assert [o.request for o in merged.http] == ["a"]
    assert len(merged.commands) == 1 and len(merged.ui) == 1 and len(merged.sql) == 1
    assert merged.variables == {"x": 1}
    assert merged.reached_actions == 3 and merged.total_actions == 5
    assert merged.infra.errors == ["e1", "browser_image_missing", "service_not_running:api"]
    assert merged.infra.browser_available is False
    assert not merged.infra.runner_ok and not merged.infra.target_healthy
    assert merged.truncated and merged.evidence_refs == ["sha256:abc"]
    assert merged.candidate_hash == "sha256:c" and merged.logs_excerpt == {"api": "log"}


@pytest.mark.req("FR-14")
def test_merge_without_parts_is_neutral() -> None:
    merged = merge_receipts(
        [], run_id="r", runtime_id="rt", candidate_hash=None, started_at=T0, finished_at=T0, total_actions=0
    )
    assert merged.infra == InfraStatus()


@pytest.mark.req("FR-14", "T-11")
def test_infra_error_receipt() -> None:
    receipt = infra_error_receipt(run_id="r", runtime_id="rt", errors=["x", "x", "y"], timed_out=True, total_actions=3)
    assert receipt.infra.errors == ["x", "y"]
    assert receipt.infra.timed_out and not receipt.infra.runner_ok
    assert receipt.total_actions == 3 and receipt.reached_actions == 0


@pytest.mark.req("NFR-18")
def test_excerpts_flag_truncation() -> None:
    assert excerpt("abc", 10) == ("abc", False)
    text, cut = excerpt("a" * 100, 20)
    assert cut and len(text) <= 20 and "truncated" in text
    tail = tail_excerpt(b"0123456789", 4)
    assert tail.startswith("[truncated 6 bytes]") and tail.endswith("6789")


@pytest.mark.req("NFR-18", "FR-24")
def test_bound_receipt_shrinks_and_flags() -> None:
    big = _part(
        http=[
            HttpObservation(
                phase="actions",
                request=f"r{i}",
                method="GET",
                path="/",
                json_body={"v": "x" * 500},
                text_excerpt="y" * 2000,
            )
            for i in range(30)
        ],
        sql=[SqlObservationResult(phase="observe", name="q", rows=[{"i": i} for i in range(500)])],
        logs_excerpt={"api": "z" * 10000},
    )
    assert bound_receipt(big, 10**9) is big
    small = bound_receipt(big, 20000)
    assert small.truncated
    assert receipt_size(small) <= 20000
    tiny = bound_receipt(big, 4096)
    assert tiny.truncated and receipt_size(tiny) <= 4096
    assert "receipt_truncated:observations_dropped" in tiny.infra.errors
    assert len(big.http) == 30, "input must not be mutated"


@pytest.mark.req("FR-23")
def test_parse_ui_result_contract() -> None:
    doc = {
        "observations": [
            {"phase": "actions", "action_index": 0, "step_index": 0, "action": "goto", "ok": True},
            {"phase": "bogus"},
        ],
        "infra": {"browser_available": True, "errors": ["slow"]},
        "screenshots": [{"name": "s", "sha256": "ab", "path": "/out/artifacts/s.png"}, {"name": 1}],
    }
    result = parse_ui_result(json.dumps(doc).encode())
    assert len(result.observations) == 1
    assert result.browser_available
    assert result.errors == ["browser_observation_invalid:1", "browser:slow", "browser_screenshot_entry_invalid"]
    assert result.screenshots == [{"name": "s", "sha256": "ab", "path": "/out/artifacts/s.png"}]
    assert parse_ui_result(b"not json").errors == ["browser_result_invalid_json"]
    assert parse_ui_result("[]").errors == ["browser_result_not_object"]
    assert parse_ui_result({}).browser_available is False
