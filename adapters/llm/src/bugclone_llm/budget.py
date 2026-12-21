# SPDX-License-Identifier: Apache-2.0
"""BudgetLease enforcement (NFR-07, TH-09).

A :class:`~bugclone_domain.models.llm.BudgetLease` is reserved by the orchestrator from the run's
usage counters. The structured caller consumes it *in place* with a compare-and-reserve pattern:
calls and the worst-case token amount are reserved synchronously before the provider is awaited,
and unused tokens are refunded afterwards. A lease shared by concurrent coroutines therefore never
goes negative.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import UTC, datetime

from bugclone_domain.models.llm import BudgetLease, ModelUsage

MIN_OUTPUT_TOKENS = 16


@dataclass(slots=True)
class Reservation:
    tokens: int
    max_output_tokens: int


class BudgetDeniedError(Exception):
    """Internal signal: the lease cannot cover this call."""

    def __init__(self, reason: str) -> None:
        super().__init__(reason)
        self.reason = reason


def lease_expired(lease: BudgetLease, *, now: datetime | None = None) -> bool:
    if lease.expires_at is None:
        return False
    current = now or datetime.now(UTC)
    expires = lease.expires_at if lease.expires_at.tzinfo else lease.expires_at.replace(tzinfo=UTC)
    return current >= expires


def reserve(lease: BudgetLease, *, estimated_input_tokens: int, requested_output_tokens: int) -> Reservation:
    """Reserve one call and ``input + output`` tokens; clamp output tokens to what is left."""
    if lease_expired(lease):
        raise BudgetDeniedError("budget lease expired")
    if lease.calls_remaining <= 0:
        raise BudgetDeniedError("budget lease has no model calls left")
    available_output = lease.tokens_remaining - estimated_input_tokens
    if available_output < MIN_OUTPUT_TOKENS:
        raise BudgetDeniedError("budget lease has too few tokens left for this request")
    max_output = min(requested_output_tokens, available_output)
    tokens = estimated_input_tokens + max_output
    lease.calls_remaining -= 1
    lease.tokens_remaining -= tokens
    return Reservation(tokens=tokens, max_output_tokens=max_output)


def settle(lease: BudgetLease, reservation: Reservation, usage: ModelUsage) -> None:
    """Refund the unused part of a reservation (actual usage may exceed the estimate: charge it)."""
    actual = usage.input_tokens + usage.output_tokens
    if actual == 0:
        # Provider reported nothing (e.g. connection failure): refund the token reservation, keep the call.
        lease.tokens_remaining += reservation.tokens
        return
    lease.tokens_remaining = max(0, lease.tokens_remaining + reservation.tokens - actual)


def add_usage(total: ModelUsage, extra: ModelUsage) -> ModelUsage:
    cost: float | None
    if total.estimated_cost_usd is None and extra.estimated_cost_usd is None:
        cost = None
    else:
        cost = (total.estimated_cost_usd or 0.0) + (extra.estimated_cost_usd or 0.0)
    return ModelUsage(
        input_tokens=total.input_tokens + extra.input_tokens,
        output_tokens=total.output_tokens + extra.output_tokens,
        estimated_cost_usd=cost,
        cost_is_estimate=any(u.cost_is_estimate and u.estimated_cost_usd is not None for u in (total, extra)),
    )
