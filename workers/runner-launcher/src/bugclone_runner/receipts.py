# SPDX-License-Identifier: Apache-2.0
"""ExecutionReceipt helpers: infra-error receipts, merging per-executor parts, size bounding and the
browser-runner result mapping. Pure functions shared by the launchers and the sandbox executor."""

from __future__ import annotations

import json
from collections.abc import Iterable, Mapping, Sequence
from datetime import UTC, datetime
from typing import Any

from pydantic import ValidationError

from bugclone_domain.ids import new_id
from bugclone_domain.models.oracle import ExecutionReceipt, InfraStatus, UiObservation

MAX_INFRA_ERRORS = 50
TRUNCATION_MARK = "...[truncated]"


def utcnow() -> datetime:
    return datetime.now(UTC)


def excerpt(text: str, limit: int) -> tuple[str, bool]:
    """Bounded excerpt; the truncation is always flagged (NFR-18, no silent truncation)."""
    if len(text) <= limit:
        return text, False
    keep = max(0, limit - len(TRUNCATION_MARK))
    return text[:keep] + TRUNCATION_MARK, True


def tail_excerpt(data: bytes, limit: int) -> str:
    """Last ``limit`` bytes of ``data`` decoded as UTF-8, prefixed with an explicit truncation note."""
    if len(data) <= limit:
        return data.decode("utf-8", errors="replace")
    dropped = len(data) - limit
    return f"[truncated {dropped} bytes]\n" + data[-limit:].decode("utf-8", errors="replace")


def _dedupe(items: Iterable[str]) -> list[str]:
    seen: set[str] = set()
    out: list[str] = []
    for item in items:
        if item not in seen:
            seen.add(item)
            out.append(item)
    if len(out) > MAX_INFRA_ERRORS:
        dropped = len(out) - MAX_INFRA_ERRORS
        out = [*out[:MAX_INFRA_ERRORS], f"errors_truncated:{dropped}"]
    return out


def infra_error_receipt(
    *,
    run_id: str,
    runtime_id: str,
    errors: Sequence[str],
    candidate_hash: str | None = None,
    started_at: datetime | None = None,
    finished_at: datetime | None = None,
    timed_out: bool = False,
    cancelled: bool = False,
    target_healthy: bool = True,
    runner_ok: bool = False,
    policy_denied: bool = False,
    total_actions: int = 0,
    reached_actions: int = 0,
) -> ExecutionReceipt:
    """Receipt for a run that could not execute (or not completely) because of infrastructure."""
    start = started_at or utcnow()
    return ExecutionReceipt(
        receipt_id=new_id(),
        run_id=run_id,
        runtime_id=runtime_id,
        candidate_hash=candidate_hash,
        started_at=start,
        finished_at=finished_at or utcnow(),
        infra=InfraStatus(
            target_healthy=target_healthy,
            runner_ok=runner_ok,
            timed_out=timed_out,
            cancelled=cancelled,
            policy_denied=policy_denied,
            errors=_dedupe(errors),
        ),
        reached_actions=reached_actions,
        total_actions=total_actions,
    )


def merge_infra(parts: Sequence[InfraStatus]) -> InfraStatus:
    browser = [p.browser_available for p in parts if p.browser_available is not None]
    return InfraStatus(
        target_healthy=all(p.target_healthy for p in parts),
        runner_ok=all(p.runner_ok for p in parts),
        timed_out=any(p.timed_out for p in parts),
        cancelled=any(p.cancelled for p in parts),
        policy_denied=any(p.policy_denied for p in parts),
        browser_available=None if not browser else all(browser),
        errors=_dedupe(e for p in parts for e in p.errors),
        blocked_egress_attempts=sum(p.blocked_egress_attempts for p in parts),
    )


def merge_receipts(
    parts: Sequence[ExecutionReceipt],
    *,
    run_id: str,
    runtime_id: str,
    candidate_hash: str | None,
    started_at: datetime,
    finished_at: datetime,
    total_actions: int,
    extra_infra: Sequence[InfraStatus] = (),
    logs_excerpt: Mapping[str, str] | None = None,
    evidence_refs: Sequence[str] = (),
    receipt_id: str | None = None,
) -> ExecutionReceipt:
    """Merge per-executor receipts (in execution order) into one ExecutionReceipt."""
    infra = merge_infra([*(p.infra for p in parts), *extra_infra]) if (parts or extra_infra) else InfraStatus()
    variables: dict[str, Any] = {}
    for part in parts:
        variables.update(part.variables)
    refs = [*(r for p in parts for r in p.evidence_refs), *evidence_refs]
    return ExecutionReceipt(
        receipt_id=receipt_id or new_id(),
        run_id=run_id,
        runtime_id=runtime_id,
        candidate_hash=candidate_hash,
        started_at=started_at,
        finished_at=finished_at,
        infra=infra,
        http=[o for p in parts for o in p.http],
        ui=[o for p in parts for o in p.ui],
        sql=[o for p in parts for o in p.sql],
        commands=[o for p in parts for o in p.commands],
        variables=variables,
        logs_excerpt=dict(logs_excerpt or {}),
        reached_actions=sum(p.reached_actions for p in parts),
        total_actions=total_actions,
        truncated=any(p.truncated for p in parts),
        evidence_refs=list(dict.fromkeys(refs)),
    )


def receipt_size(receipt: ExecutionReceipt) -> int:
    return len(receipt.model_dump_json().encode("utf-8"))


def bound_receipt(receipt: ExecutionReceipt, max_bytes: int) -> ExecutionReceipt:
    """Shrink a receipt below ``max_bytes`` by dropping bulky payloads; always flags truncation."""
    if receipt_size(receipt) <= max_bytes:
        return receipt
    r = receipt.model_copy(deep=True)
    r.truncated = True
    r.logs_excerpt = {k: excerpt(v, 2048)[0] for k, v in r.logs_excerpt.items()}
    if receipt_size(r) <= max_bytes:
        return r
    for obs in r.http:
        if obs.json_body is not None:
            obs.json_body = None
        if obs.text_excerpt:
            obs.text_excerpt = excerpt(obs.text_excerpt, 512)[0]
    for sql in r.sql:
        if len(sql.rows) > 20:
            sql.rows = sql.rows[:20]
            sql.truncated = True
    for cmd in r.commands:
        cmd.stdout_excerpt = excerpt(cmd.stdout_excerpt, 512)[0]
        cmd.stderr_excerpt = excerpt(cmd.stderr_excerpt, 512)[0]
        cmd.json_body = None
    if receipt_size(r) <= max_bytes:
        return r
    for sql in r.sql:
        sql.rows = []
        sql.truncated = True
    r.variables = {}
    r.logs_excerpt = {}
    if receipt_size(r) > max_bytes:
        r.http = []
        r.ui = []
        r.commands = []
        r.infra.errors = _dedupe([*r.infra.errors, "receipt_truncated:observations_dropped"])
    return r


# ------------------------------------------------------------------------------------ browser runner
class UiResult:
    """Parsed ``/out/ui-result.json`` of the browser-runner container (guide §6 contract)."""

    def __init__(
        self,
        observations: list[UiObservation],
        browser_available: bool,
        errors: list[str],
        screenshots: list[dict[str, str]],
        *,
        timed_out: bool = False,
        runner_ok: bool | None = None,
        blocked_egress_attempts: int = 0,
        details: list[dict[str, Any]] | None = None,
    ) -> None:
        self.observations = observations
        self.browser_available = browser_available
        self.errors = errors
        self.screenshots = screenshots
        self.timed_out = timed_out
        self.runner_ok = browser_available if runner_ok is None else runner_ok
        self.blocked_egress_attempts = blocked_egress_attempts
        self.details = list(details or [])

    @property
    def text_truncated(self) -> bool:
        return any(bool(d.get("text_truncated")) for d in self.details)


def _int(value: Any) -> int:
    return value if isinstance(value, int) and not isinstance(value, bool) and value >= 0 else 0


def parse_ui_result(data: bytes | str | Mapping[str, Any]) -> UiResult:
    """Validate the browser-runner output; malformed entries become infra errors, never observations.

    Reads the guide keys (``observations``, ``infra``, ``screenshots``) and the runner's extensions
    ``infra.timed_out`` / ``runner_ok`` / ``blocked_egress_attempts`` and ``details[]``.
    """
    errors: list[str] = []
    if isinstance(data, Mapping):
        doc: Any = data
    else:
        try:
            doc = json.loads(data)
        except (ValueError, UnicodeDecodeError):
            return UiResult([], False, ["browser_result_invalid_json"], [])
    if not isinstance(doc, Mapping):
        return UiResult([], False, ["browser_result_not_object"], [])
    observations: list[UiObservation] = []
    for idx, raw in enumerate(doc.get("observations") or []):
        try:
            observations.append(UiObservation.model_validate(raw))
        except ValidationError:
            errors.append(f"browser_observation_invalid:{idx}")
    raw_infra = doc.get("infra")
    infra: Mapping[str, Any] = raw_infra if isinstance(raw_infra, Mapping) else {}
    available = bool(infra.get("browser_available", False))
    for err in infra.get("errors") or []:
        errors.append(f"browser:{str(err)[:200]}")
    shots: list[dict[str, str]] = []
    for shot in doc.get("screenshots") or []:
        if isinstance(shot, Mapping) and all(isinstance(shot.get(k), str) for k in ("name", "sha256", "path")):
            shots.append({"name": shot["name"], "sha256": shot["sha256"], "path": shot["path"]})
        else:
            errors.append("browser_screenshot_entry_invalid")
    details = [dict(d) for d in doc.get("details") or [] if isinstance(d, Mapping)]
    runner_ok = infra.get("runner_ok")
    return UiResult(
        observations,
        available,
        errors,
        shots,
        timed_out=infra.get("timed_out") is True,
        runner_ok=runner_ok if isinstance(runner_ok, bool) else None,
        blocked_egress_attempts=_int(infra.get("blocked_egress_attempts")),
        details=details,
    )
