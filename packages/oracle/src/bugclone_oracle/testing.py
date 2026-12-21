# SPDX-License-Identifier: Apache-2.0
"""Builders of synthetic execution receipts and oracle results for tests of oracle consumers.

They produce receipts exactly as a sandbox runner reports them (the evaluator still judges them),
so packages that orchestrate replays can exercise the verification gate without a sandbox.
"""

from __future__ import annotations

from collections.abc import Iterable
from datetime import UTC, datetime, timedelta
from typing import Any

from bugclone_domain.enums import OracleOutcome
from bugclone_domain.models.oracle import (
    CommandObservation,
    ExecutionReceipt,
    FailureSignature,
    HttpObservation,
    InfraStatus,
    OracleResult,
    SqlObservationResult,
    UiObservation,
)

FIXED_START = datetime(2026, 1, 1, 12, 0, 0, tzinfo=UTC)


def http_obs(
    request: str,
    status: int | None,
    json_body: Any = None,
    *,
    phase: str = "actions",
    method: str = "GET",
    path: str = "/",
    operation_id: str | None = None,
    text: str | None = None,
    error: str | None = None,
) -> HttpObservation:
    return HttpObservation.model_validate(
        {
            "phase": phase,
            "request": request,
            "method": method,
            "path": path,
            "operation_id": operation_id,
            "status": status,
            "json_body": json_body,
            "text_excerpt": text,
            "error": error,
        }
    )


def sql_obs(
    name: str, rows: list[dict[str, Any]], *, phase: str = "observe", error: str | None = None
) -> SqlObservationResult:
    return SqlObservationResult.model_validate({"phase": phase, "name": name, "rows": rows, "error": error})


def command_obs(
    command: str,
    exit_code: int | None,
    *,
    phase: str = "observe",
    json_body: Any = None,
    stdout: str = "",
    stderr: str = "",
    timed_out: bool = False,
) -> CommandObservation:
    return CommandObservation.model_validate(
        {
            "phase": phase,
            "command": command,
            "exit_code": exit_code,
            "json_body": json_body,
            "stdout_excerpt": stdout,
            "stderr_excerpt": stderr,
            "timed_out": timed_out,
        }
    )


def ui_obs(
    action_index: int,
    step_index: int,
    action: str,
    *,
    phase: str = "actions",
    ok: bool = True,
    text: str | None = None,
    visible: bool | None = None,
    url: str | None = None,
    error: str | None = None,
    browser: str | None = "chromium",
) -> UiObservation:
    return UiObservation.model_validate(
        {
            "phase": phase,
            "action_index": action_index,
            "step_index": step_index,
            "action": action,
            "ok": ok,
            "text": text,
            "visible": visible,
            "url": url,
            "error": error,
            "browser": browser,
        }
    )


def make_receipt(
    *,
    run_id: str = "run-1",
    http: Iterable[HttpObservation] = (),
    sql: Iterable[SqlObservationResult] = (),
    commands: Iterable[CommandObservation] = (),
    ui: Iterable[UiObservation] = (),
    logs: dict[str, str] | None = None,
    variables: dict[str, Any] | None = None,
    infra: dict[str, Any] | None = None,
    reached_actions: int = 0,
    total_actions: int = 0,
    candidate_hash: str | None = None,
    evidence_refs: Iterable[str] = (),
    truncated: bool = False,
) -> ExecutionReceipt:
    return ExecutionReceipt(
        receipt_id=f"receipt-{run_id}",
        run_id=run_id,
        runtime_id="runtime-test",
        candidate_hash=candidate_hash,
        started_at=FIXED_START,
        finished_at=FIXED_START + timedelta(milliseconds=250),
        infra=InfraStatus.model_validate(infra or {}),
        http=list(http),
        sql=list(sql),
        commands=list(commands),
        ui=list(ui),
        logs_excerpt=dict(logs or {}),
        variables=dict(variables or {}),
        reached_actions=reached_actions,
        total_actions=total_actions,
        truncated=truncated,
        evidence_refs=list(evidence_refs),
    )


def make_result(
    outcome: OracleOutcome,
    *,
    run_id: str = "run-1",
    run_index: int = 1,
    signature: FailureSignature | None = None,
    preconditions_pass: bool = True,
    infrastructure_ok: bool | None = None,
    is_negative_control: bool = False,
    reference_signature_id: str | None = None,
) -> OracleResult:
    """An :class:`OracleResult` consistent with ``outcome`` (infra outcomes imply ``infrastructure_ok=False``)."""
    infra_ok = (
        infrastructure_ok
        if infrastructure_ok is not None
        else outcome
        not in (OracleOutcome.INFRA_ERROR, OracleOutcome.TIMEOUT, OracleOutcome.CANCELLED, OracleOutcome.POLICY_DENIED)
    )
    if signature is None and outcome in (OracleOutcome.MATCHED_FAILURE, OracleOutcome.DIFFERENT_FAILURE):
        signature = FailureSignature(kind="invariant_violation", operation_id="op", failed_check_ids=["rule-1"])
    return OracleResult(
        run_id=run_id,
        run_index=run_index,
        outcome=outcome,
        observed_signature=signature,
        preconditions_pass=preconditions_pass,
        infrastructure_ok=infra_ok,
        is_negative_control=is_negative_control,
        reference_signature_id=reference_signature_id,
    )
