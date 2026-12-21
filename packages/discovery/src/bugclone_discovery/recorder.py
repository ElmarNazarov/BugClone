# SPDX-License-Identifier: Apache-2.0
"""Persistence boundary between the engine and its storage (§21.6 entities).

The engine reports episodes, accepted actions, canonical states, transitions, finding occurrences,
triage results and coverage through a ``Recorder``. The worker uses a database recorder
(``bugclone_api.services.discovery``); tests and the benchmark use ``MemoryRecorder``.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Literal, Protocol

from bugclone_discovery.findings import EngineFinding, Occurrence, RecordedRequest
from bugclone_domain.models.discovery import CoverageReport, StateSignature, TransitionRecord

ControlSignal = Literal["continue", "pause", "cancel"]
Phase = Literal["exploring", "triaging"]
PROBE_STRATEGY = "invariant_probes"


@dataclass
class Progress:
    """Durable progress used to resume a campaign after pause or a lost lease (checkpoint)."""

    completed_episodes: set[str] = field(default_factory=set)
    attempts: dict[str, int] = field(default_factory=dict)
    cells: set[str] = field(default_factory=set)
    states: set[str] = field(default_factory=set)
    transitions: set[tuple[str, str, str, str]] = field(default_factory=set)
    permissions: dict[tuple[str, str], str] = field(default_factory=dict)
    actions_done: int = 0
    episodes_done: int = 0
    elapsed_seconds: float = 0.0


@dataclass
class EpisodeHandle:
    key: str
    attempt: int
    seed: int
    strategy: str
    record_id: str | None = None


@dataclass
class Checkpoint:
    """Durable progress written after every episode (resume source of truth besides the graph tables)."""

    report: CoverageReport
    cells: set[str]
    permissions: dict[tuple[str, str], str]
    states: set[str]


@dataclass
class StepRecord:
    step: int
    actions: list[tuple[RecordedRequest, str]]
    state_before: StateSignature
    state_after: StateSignature
    transitions: list[tuple[TransitionRecord, str | None, str]]
    new_cells: list[str]
    permissions: dict[tuple[str, str], str]


class Recorder(Protocol):
    async def load_progress(self) -> Progress: ...

    async def episode_started(
        self, key: str, *, seed: int, strategy: str, actor_profile: str, runtime_id: str | None
    ) -> EpisodeHandle | None: ...

    async def step_recorded(self, episode: EpisodeHandle, record: StepRecord) -> None: ...

    async def finding_recorded(self, finding: EngineFinding, occurrence: Occurrence, created: bool) -> None: ...

    async def episode_finished(self, episode: EpisodeHandle, *, status: str, action_count: int) -> None: ...

    async def triaged(self, finding: EngineFinding) -> None: ...

    async def coverage_recorded(self, report: CoverageReport) -> None: ...

    async def checkpoint(self, checkpoint: Checkpoint) -> None: ...

    async def phase(self, phase: Phase) -> None: ...

    async def control(self) -> ControlSignal: ...


@dataclass
class MemoryRecorder:
    """In-memory recorder (tests, benchmark, previews). ``signals`` scripts pause/cancel requests."""

    progress: Progress = field(default_factory=Progress)
    episodes: list[dict[str, Any]] = field(default_factory=list)
    steps: list[tuple[str, StepRecord]] = field(default_factory=list)
    states: dict[str, StateSignature] = field(default_factory=dict)
    transitions: dict[tuple[str, str, str, str], int] = field(default_factory=dict)
    occurrences: list[tuple[str, Occurrence]] = field(default_factory=list)
    findings: dict[str, EngineFinding] = field(default_factory=dict)
    coverage: CoverageReport | None = None
    signals: list[ControlSignal] = field(default_factory=list)
    control_calls: int = 0
    phases: list[Phase] = field(default_factory=list)
    checkpoints: list[Checkpoint] = field(default_factory=list)

    async def load_progress(self) -> Progress:
        return self.progress

    async def episode_started(
        self, key: str, *, seed: int, strategy: str, actor_profile: str, runtime_id: str | None
    ) -> EpisodeHandle | None:
        if key in self.progress.completed_episodes:
            return None
        attempt = self.progress.attempts.get(key, 0) + 1
        self.progress.attempts[key] = attempt
        self.episodes.append({"key": key, "attempt": attempt, "seed": seed, "strategy": strategy, "status": "running"})
        return EpisodeHandle(key=key, attempt=attempt, seed=seed, strategy=strategy, record_id=key)

    async def step_recorded(self, episode: EpisodeHandle, record: StepRecord) -> None:
        self.steps.append((episode.key, record))
        for state in (record.state_before, record.state_after):
            self.states.setdefault(state.state_hash, state)
        for transition, _role, _key in record.transitions:
            edge = (transition.from_state, transition.to_state, transition.action_handle, transition.actor_id)
            self.transitions[edge] = self.transitions.get(edge, 0) + 1
            self.progress.transitions.add(edge)
        self.progress.states |= {record.state_before.state_hash, record.state_after.state_hash}
        self.progress.cells |= set(record.new_cells)
        self.progress.permissions.update(record.permissions)
        self.progress.actions_done += sum(1 for r, _ in record.actions if r.kind == "http")

    async def finding_recorded(self, finding: EngineFinding, occurrence: Occurrence, created: bool) -> None:
        self.findings[finding.fingerprint] = finding
        self.occurrences.append((finding.fingerprint, occurrence))

    async def episode_finished(self, episode: EpisodeHandle, *, status: str, action_count: int) -> None:
        for item in self.episodes:
            if item["key"] == episode.key and item["attempt"] == episode.attempt:
                item["status"] = status
                item["action_count"] = action_count
        if status in ("completed", "exhausted"):
            self.progress.completed_episodes.add(episode.key)
            if episode.strategy != PROBE_STRATEGY:
                self.progress.episodes_done += 1

    async def triaged(self, finding: EngineFinding) -> None:
        self.findings[finding.fingerprint] = finding

    async def coverage_recorded(self, report: CoverageReport) -> None:
        self.coverage = report

    async def checkpoint(self, checkpoint: Checkpoint) -> None:
        self.checkpoints.append(checkpoint)
        self.progress.cells |= checkpoint.cells
        self.progress.permissions.update(checkpoint.permissions)
        self.progress.states |= checkpoint.states

    async def phase(self, phase: Phase) -> None:
        self.phases.append(phase)

    async def control(self) -> ControlSignal:
        self.control_calls += 1
        return self.signals.pop(0) if self.signals else "continue"

    def graph(self) -> dict[str, Any]:
        """Reproducible state graph export: sorted states and edges (BD-03, DT-11)."""
        return {
            "states": [
                {"state_hash": h, "role": s.role, "route": s.route, "app_state": s.app_state}
                for h, s in sorted(self.states.items())
            ],
            "transitions": [
                {"from": a, "to": b, "action": c, "actor": d, "count": n}
                for (a, b, c, d), n in sorted(self.transitions.items())
            ],
        }
