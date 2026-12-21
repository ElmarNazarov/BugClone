# SPDX-License-Identifier: Apache-2.0
"""``run.resume`` (INTERFACES 1): a ``WAITING_INPUT`` run continues after the missing input arrived;
stale, repeated or misdirected resume messages are refused without side effects (Master §7.2)."""

from __future__ import annotations

from typing import Any

import pytest
from sqlalchemy import func, select

from bugclone_api.db.models import OutboxMessage, RunEvent
from bugclone_api.services import outbox
from bugclone_domain.enums import RunEventType, RunStatus
from bugclone_orchestrator.handlers import EVENT_TYPES, BuiltinHandlers

VAGUE = {
    "title": "The order page looks wrong",
    "description": "Something seems off with an order. I am not sure what exactly.",
}
DETAILED = {
    "title": "Shipping an open order ships more than was ordered",
    "description": (
        "Order 1042 was ordered 15 units and 12 were already shipped. Shipping 6 more units succeeded "
        "and the order now shows Shipped 18 / Ordered 15. Shipped must never exceed ordered."
    ),
    "expected": {"kind": "text", "text": "shipped <= ordered"},
    "observed": {"kind": "text", "text": "Shipped 18 / Ordered 15"},
}


async def _waiting_run(stack: Any) -> tuple[str, str]:
    project = await stack.project()
    source = await stack.source(project, stack.repo.bugged_sha)
    body = {"source_id": source, **VAGUE}
    case = str((await stack.post(f"/projects/{project}/cases", body))["id"])
    run_id = await stack.start_run(case)
    await stack.drain()
    run = await stack.run(run_id)
    assert run["status"] == RunStatus.WAITING_INPUT.value, await stack.explain(run_id)
    return case, run_id


async def _pause_seq(stack: Any, run_id: str) -> int:
    async with stack.ctx.database.session() as session:
        value = (
            await session.execute(
                select(func.max(RunEvent.seq)).where(
                    RunEvent.run_id == run_id,
                    RunEvent.event_type == RunEventType.STATUS_CHANGED,
                    RunEvent.state == RunStatus.WAITING_INPUT,
                )
            )
        ).scalar_one()
    return int(value)


async def _statuses(stack: Any, run_id: str) -> list[str]:
    async with stack.ctx.database.session() as session:
        rows = (
            await session.execute(
                select(RunEvent.state)
                .where(RunEvent.run_id == run_id, RunEvent.event_type == RunEventType.STATUS_CHANGED)
                .order_by(RunEvent.seq)
            )
        ).scalars()
        return [r.value for r in rows]


def _payload(run_id: str, case_id: str, pause_seq: int) -> dict[str, Any]:
    return {"run_id": run_id, "case_id": case_id, "requested_by": "owner", "pause_seq": pause_seq, "reason": "added"}


@pytest.mark.req("FR-27", "T-07")
def test_the_worker_handles_run_resume() -> None:
    assert "run.resume" in EVENT_TYPES


@pytest.mark.req("FR-27", "T-07")
async def test_run_resume_moves_the_paused_run_back_to_ingesting(stack_factory: Any) -> None:
    async with stack_factory() as stack:
        _, run_id = await _waiting_run(stack)
        first_pause = await _pause_seq(stack, run_id)
        await stack.post(f"/runs/{run_id}/resume", {"reason": "please try again"})
        await stack.drain()
        statuses = await _statuses(stack, run_id)
        assert statuses.count(RunStatus.WAITING_INPUT.value) == 2, statuses
        assert statuses[statuses.index(RunStatus.WAITING_INPUT.value) + 1] == RunStatus.INGESTING.value
        async with stack.ctx.database.session() as session:
            reasons = (
                await session.execute(
                    select(RunEvent.payload_sanitized).where(
                        RunEvent.run_id == run_id, RunEvent.state == RunStatus.INGESTING
                    )
                )
            ).scalars()
            assert any(str((p or {}).get("reason", "")).startswith("resumed by ") for p in reasons)
        # nothing changed in the case: the analysis receipt is replayed and the run asks again
        run = await stack.run(run_id)
        assert run["status"] == RunStatus.WAITING_INPUT.value, await stack.explain(run_id)
        assert await _pause_seq(stack, run_id) > first_pause


@pytest.mark.req("FR-27", "T-07", "T-19")
async def test_stale_repeated_or_misdirected_resume_messages_are_refused(stack_factory: Any) -> None:
    async with stack_factory() as stack:
        case, run_id = await _waiting_run(stack)
        pause = await _pause_seq(stack, run_id)
        handlers = BuiltinHandlers(stack.ctx)
        await handlers.run_resume(_payload(run_id, case, pause - 1))  # an older pause
        await handlers.run_resume(_payload(run_id, "other-case", pause))  # another case
        await handlers.run_resume({k: v for k, v in _payload(run_id, case, pause).items() if k != "pause_seq"})
        assert (await stack.run(run_id))["status"] == RunStatus.WAITING_INPUT.value
        assert await _pause_seq(stack, run_id) == pause, "refusals record nothing"

        await handlers.run_resume(_payload(run_id, case, pause))
        assert (await stack.run(run_id))["status"] == RunStatus.INGESTING.value
        before = await _statuses(stack, run_id)
        await handlers.run_resume(_payload(run_id, case, pause))  # redelivery of the same message
        assert await _statuses(stack, run_id) == before

        await stack.post(f"/runs/{run_id}/cancel", {})
        await stack.drain()
        assert (await stack.run(run_id))["status"] == RunStatus.CANCELLED.value
        await handlers.run_resume(_payload(run_id, case, pause))  # a terminal run stays terminal
        assert (await stack.run(run_id))["status"] == RunStatus.CANCELLED.value


@pytest.mark.req("FR-27", "FR-16", "T-07")
async def test_a_resumed_run_reads_the_new_case_input(stack_factory: Any) -> None:
    async with stack_factory() as stack:
        case, run_id = await _waiting_run(stack)
        case_out = await stack.get(f"/cases/{case}")
        response = await stack.client.patch(
            f"/api/v1/cases/{case}", json={"expected_version": case_out["version"], **DETAILED}
        )
        assert response.status_code == 200, response.text
        await stack.post(f"/runs/{run_id}/resume", {"reason": "expected and observed values added"})
        await stack.drain()
        # the analysis re-read the case instead of replaying the paused attempt's receipt: the
        # expectation is now known, so the next question is a different one
        async with stack.ctx.database.session() as session:
            questions = (
                (
                    await session.execute(
                        select(RunEvent.payload_sanitized)
                        .where(RunEvent.run_id == run_id, RunEvent.event_type == RunEventType.INPUT_REQUIRED)
                        .order_by(RunEvent.seq)
                    )
                )
                .scalars()
                .all()
            )
            message_status = (
                await session.execute(select(OutboxMessage.status).where(OutboxMessage.event_type == "run.resume"))
            ).scalar_one()
        assert len(questions) == 2, await stack.explain(run_id)
        assert "expected behaviour" in questions[0]["reason"]
        assert "expected behaviour" not in questions[1]["reason"], questions[1]
        statuses = await _statuses(stack, run_id)
        resumed = statuses.index(RunStatus.WAITING_INPUT.value)
        assert statuses[resumed + 1] == RunStatus.INGESTING.value, statuses
        # whichever came first (this message or the reaper's input check) resumed the run exactly once
        assert message_status == outbox.DONE


@pytest.mark.req("FR-27", "T-07")
async def test_an_event_written_while_waiting_does_not_make_the_resume_stale(stack_factory: Any) -> None:
    """Approvals bound to a waiting run write events with state WAITING_INPUT; only the status change
    that started the pause names it, so a pending resume still applies."""
    async with stack_factory() as stack:
        case_id, run_id = await _waiting_run(stack)
        pause = await _pause_seq(stack, run_id)
        async with stack.ctx.database.transaction() as session:
            from bugclone_api.services import runs as run_service

            await run_service.append_event(
                session,
                run_id,
                RunEventType.APPROVAL_REQUIRED,
                state=RunStatus.WAITING_INPUT,
                payload={"approval_id": "synthetic"},
            )
        assert await _pause_seq(stack, run_id) == pause
        await BuiltinHandlers(stack.ctx).run_resume(_payload(run_id, case_id, pause))
        statuses = await _statuses(stack, run_id)
        assert RunStatus.INGESTING.value in statuses[statuses.index(RunStatus.WAITING_INPUT.value) :], statuses
