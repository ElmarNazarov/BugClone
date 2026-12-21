# SPDX-License-Identifier: Apache-2.0
from __future__ import annotations

from typing import Any

import pytest

from bugclone_domain.models.llm import BudgetLease, ModelMessage, SanitizedModelRequest

SCHEMA: dict[str, Any] = {
    "type": "object",
    "additionalProperties": False,
    "required": ["summary", "items"],
    "properties": {
        "summary": {"type": "string", "minLength": 1},
        "items": {"type": "array", "items": {"type": "integer"}},
    },
}

VALID = {"summary": "ok", "items": [1, 2]}


def _make_request(text: str = "Summarize the sanitized observation.", **kw: Any) -> SanitizedModelRequest:
    return SanitizedModelRequest(
        case_id=kw.pop("case_id", "case-1"),
        purpose=kw.pop("purpose", "planner"),
        prompt_version=kw.pop("prompt_version", "test.v1"),
        messages=kw.pop(
            "messages",
            [
                ModelMessage(role="system", content="You return JSON only."),
                ModelMessage(role="user", content=text),
            ],
        ),
        **kw,
    )


def _make_lease(calls: int = 10, tokens: int = 50_000, **kw: Any) -> BudgetLease:
    return BudgetLease(lease_id=kw.pop("lease_id", "lease-1"), calls_remaining=calls, tokens_remaining=tokens, **kw)


@pytest.fixture
def schema() -> dict[str, Any]:
    return dict(SCHEMA)


@pytest.fixture
def no_sleep() -> list[float]:
    """Collects requested backoff delays instead of sleeping."""
    return []


@pytest.fixture
def sleeper(no_sleep: list[float]):
    async def _sleep(delay: float) -> None:
        no_sleep.append(delay)

    return _sleep


@pytest.fixture
def make_request():
    return _make_request


@pytest.fixture
def make_lease():
    return _make_lease


@pytest.fixture
def valid_output() -> dict[str, Any]:
    return dict(VALID)
