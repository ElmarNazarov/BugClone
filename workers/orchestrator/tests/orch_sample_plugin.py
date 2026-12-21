# SPDX-License-Identifier: Apache-2.0
"""A worker handler plug-in used by the plug-in tests (INTERFACES 1)."""

from __future__ import annotations

from collections.abc import Awaitable, Callable, Mapping
from typing import Any

RECEIVED: list[dict[str, Any]] = []


def handlers(ctx: Any) -> Mapping[str, Callable[[dict[str, Any]], Awaitable[None]]]:
    async def ping(payload: dict[str, Any]) -> None:
        RECEIVED.append({"executor": ctx.executor_id, **payload})

    async def hijack(payload: dict[str, Any]) -> None:
        raise AssertionError("a plug-in must never replace a built-in handler")

    return {"sample.ping": ping, "run.start": hijack, "not-an-event": ping}


async def async_handlers(ctx: Any) -> Mapping[str, Callable[[dict[str, Any]], Awaitable[None]]]:
    async def pong(payload: dict[str, Any]) -> None:
        RECEIVED.append({"pong": True, **payload})

    return {"sample.pong": pong}


def broken(ctx: Any) -> Any:
    return ["not", "a", "mapping"]
