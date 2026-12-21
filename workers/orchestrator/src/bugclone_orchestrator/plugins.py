# SPDX-License-Identifier: Apache-2.0
"""Worker handler plug-ins: entry-point group ``bugclone.worker_handlers`` (INTERFACES §1, §2).

Each entry point value is ``"module:factory"``; ``factory(ctx)`` returns a mapping of full event
types to async handlers ``handler(payload: dict) -> None``. Loading is defensive: a missing or
broken plug-in (e.g. ``bugclone_discovery`` not installed) is reported and skipped, never fatal.
Built-in handlers win over plug-ins; the first plug-in registering an event type wins over later
ones (entry points are processed in name order, duplicates of the same value only once).
"""

from __future__ import annotations

import inspect
from collections.abc import Awaitable, Callable, Iterable, Mapping
from dataclasses import dataclass, field
from importlib.metadata import EntryPoint, entry_points
from typing import Any

from bugclone_orchestrator.logs import get_logger

GROUP = "bugclone.worker_handlers"
Handler = Callable[[dict[str, Any]], Awaitable[None]]
log = get_logger("plugins")


@dataclass
class PluginReport:
    name: str
    value: str
    loaded: bool
    events: list[str] = field(default_factory=list)
    skipped_events: list[str] = field(default_factory=list)
    error: str | None = None

    def as_dict(self) -> dict[str, Any]:
        return {
            "name": self.name,
            "value": self.value,
            "loaded": self.loaded,
            "events": self.events,
            "skipped_events": self.skipped_events,
            "error": self.error,
        }


def discover(eps: Iterable[EntryPoint] | None = None) -> list[EntryPoint]:
    found = list(eps) if eps is not None else list(entry_points(group=GROUP))
    unique: dict[str, EntryPoint] = {}
    for ep in sorted(found, key=lambda e: (e.name, e.value)):
        unique.setdefault(ep.value, ep)
    return list(unique.values())


async def load_plugins(
    ctx: Any, builtins: Mapping[str, Handler], *, eps: Iterable[EntryPoint] | None = None
) -> tuple[dict[str, Handler], list[PluginReport]]:
    handlers: dict[str, Handler] = dict(builtins)
    reports: list[PluginReport] = []
    for ep in discover(eps):
        report = PluginReport(name=ep.name, value=ep.value, loaded=False)
        reports.append(report)
        try:
            factory = ep.load()
            produced = factory(ctx)
            if inspect.isawaitable(produced):
                produced = await produced
            if not isinstance(produced, Mapping):
                raise TypeError("factory must return a mapping of event type -> async handler")
        except Exception as exc:  # ImportError for absent packages, plug-in bugs, bad return values
            report.error = f"{type(exc).__name__}: {str(exc)[:200]}"
            log.warning("worker plug-in not loaded", extra={"plugin": ep.name, "error": type(exc).__name__})
            continue
        report.loaded = True
        for event_type, handler in produced.items():
            if not isinstance(event_type, str) or "." not in event_type or not callable(handler):
                report.skipped_events.append(str(event_type)[:100])
                continue
            if event_type in handlers:
                report.skipped_events.append(event_type)
                continue
            handlers[event_type] = handler
            report.events.append(event_type)
    return handlers, reports
