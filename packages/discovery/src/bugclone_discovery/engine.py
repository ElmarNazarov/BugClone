# SPDX-License-Identifier: Apache-2.0
"""Discovery engine: bounded, seeded, policy-checked exploration episodes (§21.5, §21.7).

Each episode starts from a fresh synthetic state and walks the application model step by step. A
step is one small executable plan run by the sandbox runner: the chosen action (plus strategy
probes/replays), observation reads of the resources the episode owns, and read-only store probes for
every active invariant. Resource ids flow from responses into later steps on the host, which is how
stateful chaining works without arbitrary code in the sandbox. The planner is deterministic for a
given seed and knowledge state; no model is required (BD-05 fallback).
"""

from __future__ import annotations

import random
import time
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
from typing import Any

from bugclone_discovery.actions import ActionValidator
from bugclone_discovery.appmodel import AppModel, Operation
from bugclone_discovery.budget import BUDGET_REASONS, BudgetTracker
from bugclone_discovery.coverage import CoverageTracker, coverage_key
from bugclone_discovery.findings import EngineFinding, FindingBook, Occurrence, RecordedRequest
from bugclone_discovery.handoff import derive_oracle
from bugclone_discovery.invariants import (
    InvariantSet,
    Violation,
    api_invariant_oracle,
    check_response,
    idempotency_violation,
    invariant_key,
    probe_violations,
    store_violation,
)
from bugclone_discovery.recorder import Checkpoint, EpisodeHandle, Recorder, StepRecord
from bugclone_discovery.sandbox import Sandbox
from bugclone_discovery.schema import boundary_values, number_range, typical_value
from bugclone_discovery.sqlcompile import snapshot_query
from bugclone_discovery.state import INITIAL_STATE, state_signature
from bugclone_domain.canonical import content_hash
from bugclone_domain.compile import ExecutablePlan, compile_executable_plan
from bugclone_domain.enums import ActionKind, DiscoveryCapability, DiscoveryStrategy, FindingStatus, OracleOutcome
from bugclone_domain.errors import BackendUnavailableError, BugCloneError, PolicyDeniedError, UnsupportedError
from bugclone_domain.models.discovery import ActionSpec, CoverageReport, DiscoverySpec, StateSignature, TransitionRecord
from bugclone_domain.models.oracle import (
    Action,
    ExecutionReceipt,
    HttpAction,
    HttpObservation,
    HttpRequestSpec,
    SqlObservation,
    SqlObserveAction,
)
from bugclone_oracle import DefaultOracleEvaluator, reference_from_result

UNSUPPORTED_STRATEGIES: dict[DiscoveryStrategy, str] = {
    DiscoveryStrategy.DIFFERENTIAL: "differential testing needs two authorized revisions; this campaign has one",
    DiscoveryStrategy.AI_GUIDED: "no model planner is bound to this worker; the deterministic planner was used",
}


@dataclass(frozen=True)
class StrategyMode:
    values: str = "mixed"
    role_probes: bool = False
    boundary: bool = False
    fuzz: bool = False
    multi: bool = False
    replay: str = "none"


MODES: dict[DiscoveryStrategy, StrategyMode] = {
    DiscoveryStrategy.MODEL_BASED: StrategyMode(values="mixed"),
    DiscoveryStrategy.COVERAGE_GUIDED: StrategyMode(values="mixed", role_probes=True),
    DiscoveryStrategy.BOUNDARY_VALUES: StrategyMode(values="relational", boundary=True),
    DiscoveryStrategy.PROPERTY_BASED: StrategyMode(values="typical", fuzz=True),
    DiscoveryStrategy.FUNCTIONAL_FUZZ: StrategyMode(values="typical", fuzz=True),
    DiscoveryStrategy.MULTI_ACTOR: StrategyMode(values="relational", multi=True, role_probes=True),
    DiscoveryStrategy.METAMORPHIC: StrategyMode(values="relational", replay="all"),
    DiscoveryStrategy.ASYNC_FAULT: StrategyMode(values="relational", replay="keyed"),
}


# Walk episodes alternate two orderings per strategy. The first episode of each strategy, the third and so
# on are "sibling first": a
# step that creates the first child of an owned parent is followed by a second child of the same parent,
# and a transition that succeeds on one child is followed by the same transition on its not yet
# transitioned sibling (two outstanding reservations, drafts or pending payments, both confirmed): the
# ordering a check-then-act defect needs. Even episodes keep the plain score order.


@dataclass
class EngineConfig:
    max_steps_per_episode: int = 12
    no_progress_limit: int = 4
    max_probes_per_step: int = 2
    max_observe_reads: int = 3
    triage: bool = True
    max_triage: int = 10
    max_infra_failures: int = 3


@dataclass
class Resource:
    rtype: str
    rid: Any
    snapshot: dict[str, Any]
    owner: str | None
    consumed: set[str] = field(default_factory=set)


@dataclass
class BuiltRequest:
    op: Operation
    actor: str | None
    role: str | None
    path: str
    query: dict[str, str]
    body: Any
    purpose: str
    valid: bool = True
    context: dict[str, Any] = field(default_factory=dict)
    fixture_fields: list[str] = field(default_factory=list)
    numeric_fields: list[str] = field(default_factory=list)
    target: Resource | None = None


@dataclass
class EpisodeState:
    key: str
    seed: int
    strategy: DiscoveryStrategy
    mode: StrategyMode
    rng: random.Random
    sibling_first: bool = False
    follow_up: str | None = None
    sibling_values: bool = False
    owned: dict[str, list[Resource]] = field(default_factory=dict)
    known: dict[str, list[Any]] = field(default_factory=dict)
    newest: str | None = None
    requests: list[RecordedRequest] = field(default_factory=list)
    executed: dict[str, int] = field(default_factory=dict)
    blocked: set[tuple[str, str]] = field(default_factory=set)
    rejections: dict[tuple[str, str], int] = field(default_factory=dict)
    include_optional: set[str] = field(default_factory=set)
    fixture_offset: dict[str, int] = field(default_factory=dict)
    relational_offset: dict[str, int] = field(default_factory=dict)
    baseline: dict[str, int] = field(default_factory=dict)
    reported: dict[str, int] = field(default_factory=dict)
    state: StateSignature = field(default_factory=lambda: INITIAL_STATE)
    step: int = 0
    key_counter: int = 0
    actions: int = 0
    no_progress: int = 0

    def add_owned(self, rtype: str, rid: Any, snapshot: dict[str, Any], owner: str | None) -> Resource:
        for res in self.owned.get(rtype, []):
            if res.rid == rid:
                res.snapshot = snapshot or res.snapshot
                return res
        res = Resource(rtype, rid, snapshot, owner)
        self.owned.setdefault(rtype, []).append(res)
        self.newest = rtype
        return res

    def update(self, rtype: str, rid: Any, snapshot: dict[str, Any]) -> None:
        for res in self.owned.get(rtype, []):
            if res.rid == rid:
                res.snapshot = snapshot
                return

    def latest(self, rtype: str) -> Resource | None:
        items = self.owned.get(rtype)
        return items[-1] if items else None

    def target(self, rtype: str, op: Operation | None) -> Resource | None:
        """The owned resource an operation acts on. A transition (an operation that produces nothing) goes
        to the newest resource it was not yet applied to, so an earlier sibling is transitioned after a
        later one instead of the newest resource being retried; otherwise (or once every sibling went
        through it) the newest resource."""
        items = self.owned.get(rtype)
        if not items:
            return None
        if op is not None and not op.produces:
            fresh = [r for r in items if op.operation_id not in r.consumed]
            if fresh:
                return fresh[-1]
        return items[-1]

    def lone_child(self, rtype: str) -> bool:
        """Exactly one owned resource of the type and nothing has been applied to it yet."""
        items = self.owned.get(rtype) or []
        return len(items) == 1 and not items[0].consumed

    def plan_follow_up(self, op: Operation, target: Resource | None) -> None:
        """Sibling-first ordering after a successful main step (see the module constant notes)."""
        self.follow_up = None
        if not self.sibling_first:
            return
        if op.produces:
            parents = [t for t in op.consumes() if self.owned.get(t)]
            if parents and self.lone_child(op.produces):
                self.follow_up = op.operation_id
        elif target is not None:
            siblings = self.owned.get(target.rtype) or []
            if any(r is not target and op.operation_id not in r.consumed for r in siblings):
                self.follow_up = op.operation_id

    def new_key(self) -> str:
        self.key_counter += 1
        return f"bc-{self.seed % 0xFFFFFF:06x}-{self.step}-{self.key_counter}"


@dataclass
class CampaignResult:
    stop_reason: str
    findings: list[EngineFinding]
    coverage: CoverageReport
    episodes_done: int
    actions_done: int
    elapsed_seconds: float
    notes: list[str]
    unsupported: list[str]


def episode_seed(seed: int, index: int) -> int:
    return int(content_hash({"seed": seed, "episode": index})[7:15], 16)


def _numeric_schema(model: AppModel, schema: Any) -> bool:
    resolved, _ = model.resolver.split_nullable(schema)
    return resolved.get("type") in ("integer", "number")


class DiscoveryEngine:
    """Runs one campaign (or its remaining part after a resume)."""

    def __init__(
        self,
        *,
        campaign_id: str,
        model: AppModel,
        spec: DiscoverySpec,
        invariants: InvariantSet,
        sandbox: Sandbox,
        recorder: Recorder,
        evaluator: DefaultOracleEvaluator | None = None,
        config: EngineConfig | None = None,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self.campaign_id = campaign_id
        self.model = model
        self.spec = spec
        self.invariants = invariants
        self.sandbox = sandbox
        self.recorder = recorder
        self.evaluator = evaluator or DefaultOracleEvaluator()
        self.config = config or EngineConfig()
        self.validator = ActionValidator(model, spec)
        self.coverage = CoverageTracker(model)
        self.book = FindingBook()
        self.budget = BudgetTracker(spec.budget, clock)
        self.permissions: dict[tuple[str, str], str] = {}
        self.notes: list[str] = []
        self.unsupported: list[str] = list(invariants.unsupported)
        self.store_enabled = DiscoveryCapability.STORE_OBSERVATION in spec.allowed_capabilities
        snap = snapshot_query({t: i.numeric_columns for t, i in model.tables.items()}) if self.store_enabled else None
        self.snapshot_sql, self.snapshot_labels = (snap[0], snap[1]) if snap else (None, {})
        self.infra_failures = 0
        self.rotation = 1  # walk strategies in the round-robin schedule

    # ------------------------------------------------------------------ campaign
    def _strategies(self) -> list[DiscoveryStrategy]:
        runnable: list[DiscoveryStrategy] = []
        for strategy in self.spec.strategies:
            if strategy in UNSUPPORTED_STRATEGIES:
                self.unsupported.append(f"strategy {strategy.value}: {UNSUPPORTED_STRATEGIES[strategy]}")
            elif strategy in MODES and strategy not in runnable:
                runnable.append(strategy)
        return runnable or [DiscoveryStrategy.MODEL_BASED]

    def schedule(self) -> list[tuple[str, DiscoveryStrategy | None, int]]:
        plan: list[tuple[str, DiscoveryStrategy | None, int]] = []
        if self.invariants.api_invariants and DiscoveryCapability.REST_CONTRACT in self.spec.allowed_capabilities:
            plan.append(("ep-0000-invariant-probes", None, episode_seed(self.spec.seed, 0)))
        strategies = self._strategies()
        self.rotation = len(strategies)
        for index in range(self.spec.budget.max_episodes):
            strategy = strategies[index % len(strategies)]
            plan.append((f"ep-{index + 1:04d}-{strategy.value}", strategy, episode_seed(self.spec.seed, index + 1)))
        return plan

    async def run(self) -> CampaignResult:
        progress = await self.recorder.load_progress()
        self.budget.actions_used = progress.actions_done
        self.budget.episodes_used = progress.episodes_done
        self.budget.elapsed_offset = progress.elapsed_seconds
        self.coverage.restore(progress.cells, progress.states, progress.transitions)
        self.permissions.update(progress.permissions)
        if DiscoveryCapability.UI_ACTIONS in self.spec.allowed_capabilities:
            self.unsupported.append("ui_actions: UI crawl needs a browser-capable runner profile; API discovery ran")
        for cap in (DiscoveryCapability.DEVICE_ACTIONS, DiscoveryCapability.FAULT_SCENARIOS):
            if cap in self.spec.allowed_capabilities:
                self.unsupported.append(f"{cap.value}: no certified adapter is bound to this campaign")
        if not self.store_enabled:
            self.notes.append("store_observation not enabled: store invariants and replay snapshots are skipped")
        stop_reason = "completed"
        try:
            # inside the try: a sandbox that failed half-way through provisioning is still cleaned up
            await self.sandbox.start()
            await self.recorder.phase("exploring")
            for key, strategy, seed in self.schedule():
                if key in progress.completed_episodes:
                    continue
                reason = self.budget.exhausted()
                if reason is not None:
                    stop_reason = reason
                    break
                signal = await self.recorder.control()
                if signal != "continue":
                    stop_reason = "paused" if signal == "pause" else "cancelled"
                    break
                outcome = await self._episode(key, strategy, seed)
                await self.recorder.checkpoint(
                    Checkpoint(
                        report=self._report(),
                        cells=set(self.coverage.cells),
                        permissions=dict(self.permissions),
                        states=set(self.coverage.states),
                    )
                )
                if outcome in ("paused", "cancelled"):
                    stop_reason = outcome
                    break
                if self.infra_failures >= self.config.max_infra_failures:
                    stop_reason = "infra_failure"
                    break
            if stop_reason in ("completed", *BUDGET_REASONS) and self.config.triage:
                await self.recorder.phase("triaging")
                await self._triage()
        finally:
            await self.sandbox.close(f"discovery campaign {stop_reason}")
        report = self._report()
        await self.recorder.coverage_recorded(report)
        return CampaignResult(
            stop_reason=stop_reason,
            findings=self.book.findings(),
            coverage=report,
            episodes_done=self.budget.episodes_used,
            actions_done=self.budget.actions_used,
            elapsed_seconds=self.budget.elapsed(),
            notes=self.notes,
            unsupported=report.unsupported,
        )

    def _report(self) -> CoverageReport:
        report = self.coverage.report(self.campaign_id)
        report.unsupported = list(dict.fromkeys([*self.unsupported, *report.unsupported]))
        report.notes = list(dict.fromkeys([*report.notes, *self.notes[:20]]))
        return report

    # ------------------------------------------------------------------ episodes
    async def _episode(self, key: str, strategy: DiscoveryStrategy | None, seed: int) -> str:
        roles = ",".join(self.validator.allowed_roles()) or "anonymous"
        handle = await self.recorder.episode_started(
            key,
            seed=seed,
            strategy=strategy.value if strategy else "invariant_probes",
            actor_profile=roles[:64],
            runtime_id=self.sandbox.runtime_id,
        )
        if handle is None:
            return "skipped"
        if strategy is not None:
            self.budget.episodes_used += 1
        mode = MODES.get(strategy, StrategyMode()) if strategy else StrategyMode()
        ep = EpisodeState(key, seed, strategy or DiscoveryStrategy.MODEL_BASED, mode, random.Random(seed))  # noqa: S311 - seeded exploration order, not security
        # alternate per strategy (round-robin schedule), so every strategy runs both orderings
        ep.sibling_first = strategy is not None and ((_episode_ordinal(key) - 1) // self.rotation) % 2 == 0
        status = "completed"
        try:
            await self.sandbox.reset()
            if strategy is None:
                await self._probe_episode(ep, handle)
            else:
                status = await self._walk(ep, handle)
        except BugCloneError as exc:
            self.infra_failures += 1
            self.notes.append(f"{key}: episode aborted ({exc.code}): {exc.message}"[:300])
            await self._record_infra(ep, f"episode:{exc.code}", exc.message)
            status = "failed"
        await self.recorder.episode_finished(handle, status=status, action_count=ep.actions)
        return status

    async def _walk(self, ep: EpisodeState, handle: EpisodeHandle) -> str:
        for step in range(self.config.max_steps_per_episode):
            if self.budget.exhausted() is not None:
                return "exhausted"
            signal = await self.recorder.control()
            if signal != "continue":
                return "paused" if signal == "pause" else "cancelled"
            ep.step = step
            move = self._select(ep)
            if move is None:
                break
            progressed = await self._run_step(ep, handle, move)
            ep.no_progress = 0 if progressed else ep.no_progress + 1
            if ep.no_progress >= self.config.no_progress_limit and ep.follow_up is None:
                break
        return "completed"

    # ------------------------------------------------------------------ planning
    def _roles_for(self, op: Operation, ep: EpisodeState, owner: str | None) -> list[str | None]:
        if not op.secured or self.model.auth_scheme == "none" or not self.model.accounts:
            return [None]
        roles = self.validator.allowed_roles()
        owner_role = next((a.role for a in self.model.accounts if a.id == owner), None)
        allowed = [r for r in roles if self.permissions.get((op.operation_id, r)) == "allowed"]
        unknown = [r for r in roles if (op.operation_id, r) not in self.permissions]
        rng = random.Random(f"{ep.seed}:{op.operation_id}")  # noqa: S311 - seeded exploration order, not security
        rng.shuffle(unknown)
        ordered: list[str | None] = []
        for group in (allowed, unknown):
            if owner_role in group:
                ordered.append(owner_role)
            ordered.extend(r for r in group if r != owner_role)
        return ordered

    def _account(self, role: str | None, owner: str | None, index: int = 0) -> str | None:
        if role is None:
            return None
        accounts = self.validator.actors_for_role(role)
        if owner in accounts:
            accounts = [owner, *[a for a in accounts if a != owner]]
        return accounts[index % len(accounts)] if accounts else None

    def _rank_fixture(self, rtype: str, context: Mapping[str, Any]) -> list[Any]:
        ids = list(self.model.fixture_ids.get(rtype, []))
        if not ids:
            return []
        scores: dict[Any, float] = {}
        for table, info in self.model.tables.items():
            cols = [c for c, r in info.id_columns.items() if r == rtype]
            if not cols:
                continue
            ctx_cols = [(c, context[r]) for c, r in info.id_columns.items() if r in context and r != rtype]
            for row in self.model.fixture_rows.get(table, []):
                if any(row.get(c) != v for c, v in ctx_cols):
                    continue
                cap = max(
                    (float(row[n]) for n in info.numeric_columns if isinstance(row.get(n), int | float)), default=0.0
                )
                bonus = 1e9 if ctx_cols else 0.0
                for c in cols:
                    value = row.get(c)
                    if value is not None:
                        scores[value] = max(scores.get(value, -1.0), cap + bonus)
        return sorted(ids, key=lambda v: (-scores.get(v, -1.0), str(v)))

    def _value_for_type(
        self,
        rtype: str,
        ep: EpisodeState,
        context: Mapping[str, Any],
        actor: str | None,
        slot: str,
        op: Operation | None = None,
    ) -> tuple[Any, bool]:
        """(value, from_fixture) for a resource-typed input."""
        owned = ep.target(rtype, op)
        if owned is not None:
            return owned.rid, False
        if rtype in self.model.roles:
            accounts = self.validator.actors_for_role(rtype) or [a.id for a in self.model.role_accounts(rtype)]
            if actor in accounts:
                return actor, False
            return (accounts[0], False) if accounts else (None, False)
        ranked = self._rank_fixture(rtype, context)
        if ranked:
            return ranked[ep.fixture_offset.get(slot, 0) % len(ranked)], True
        known = ep.known.get(rtype)
        return (known[0], False) if known else (None, False)

    def _relational(self, name: str, snapshots: list[Mapping[str, Any]]) -> list[int]:
        suffix = name.lower().rsplit("_", 1)[-1]
        values: dict[str, float] = {}
        for snap in snapshots:
            for key, value in snap.items():
                if isinstance(value, bool) or not isinstance(value, int | float):
                    continue
                lowered = str(key).lower()
                if lowered == name.lower() or lowered == suffix or lowered.endswith("_" + suffix):
                    values[str(key)] = value
        cands = {int(v) for v in values.values() if v > 0}
        names = sorted(values)
        for a in names:
            for b in names:
                if a != b and values[a] - values[b] > 0:
                    cands.add(int(values[a] - values[b]))
        return sorted(cands, reverse=True)

    def _numeric(
        self, op: Operation, name: str, schema: Any, ep: EpisodeState, snapshots: list[Mapping[str, Any]]
    ) -> Any:
        resolved, _ = self.model.resolver.split_nullable(schema)
        lo, hi = number_range(resolved)
        relational = [v for v in self._relational(name, snapshots) if lo <= v <= hi]
        slot = f"{op.operation_id}.{name}"
        use_relational = (
            ep.sibling_values or ep.mode.values == "relational" or (ep.mode.values == "mixed" and ep.rng.random() < 0.5)
        )
        if relational and use_relational:
            return relational[ep.relational_offset.get(slot, 0) % len(relational)]
        return typical_value(self.model.resolver, schema, ep.rng, marker="bc")

    def _build(
        self, op: Operation, ep: EpisodeState, role: str | None, actor: str | None, purpose: str
    ) -> BuiltRequest | None:
        context: dict[str, Any] = {}
        snapshots: list[Mapping[str, Any]] = []
        fixture_fields: list[str] = []
        target: Resource | None = None
        path = op.path
        for param in op.path_params:
            if param.resource:
                value, from_fixture = self._value_for_type(
                    param.resource, ep, context, actor, f"{op.operation_id}.{param.name}", op
                )
                if value is None:
                    return None
                res = next((r for r in ep.owned.get(param.resource, []) if r.rid == value), None)
                if res is not None:
                    snapshots.append(res.snapshot)
                    target = res
                    for k, v in res.snapshot.items():
                        if (t := _id_type(k)) is not None and v is not None:
                            context.setdefault(t, v)
                if from_fixture:
                    fixture_fields.append(param.name)
                context[param.resource] = value
            else:
                value = typical_value(self.model.resolver, param.schema, ep.rng, marker="bc")
            path = path.replace("{" + param.name + "}", str(value))
        query: dict[str, str] = {}
        for param in op.query_params:
            if param.required:
                query[param.name] = str(typical_value(self.model.resolver, param.schema, ep.rng, marker="bc"))
        body: Any = None
        numeric_fields: list[str] = []
        if op.body_schema is not None:
            props = self.model.resolver.properties(op.body_schema)
            include_optional = op.operation_id in ep.include_optional
            body = {}
            for name, schema in props.items():
                required = name in op.required_body
                if not required and not (include_optional and name in op.body_resources):
                    continue
                if name in op.keyed_fields:
                    body[name] = ep.new_key()
                elif name in op.body_resources:
                    rtype = op.body_resources[name]
                    value, from_fixture = self._value_for_type(
                        rtype, ep, context, actor, f"{op.operation_id}.{name}", op
                    )
                    if value is None:
                        if required:
                            return None
                        continue
                    if from_fixture:
                        fixture_fields.append(name)
                    context.setdefault(rtype, value)
                    body[name] = value
                elif _numeric_schema(self.model, schema):
                    body[name] = self._numeric(op, name, schema, ep, snapshots)
                    numeric_fields.append(name)
                else:
                    body[name] = typical_value(self.model.resolver, schema, ep.rng, marker="bc")
        return BuiltRequest(
            op=op,
            actor=actor,
            role=role,
            path=path,
            query=query,
            body=body,
            purpose=purpose,
            valid=True,
            context=context,
            fixture_fields=fixture_fields,
            numeric_fields=numeric_fields,
            target=target,
        )

    def _select(self, ep: EpisodeState) -> list[BuiltRequest] | None:
        follow_up = self._follow_up(ep)
        if follow_up is not None:
            return follow_up
        best: tuple[float, Operation, str | None] | None = None
        for op in sorted(self.model.operations.values(), key=lambda o: o.operation_id):
            if op.method == "GET" or not self.validator.operation_allowed(op.operation_id):
                continue
            needed = op.consumes()
            owned_needed = [t for t in needed if ep.owned.get(t)]
            owner = None
            for t in owned_needed:
                res = ep.target(t, op)
                owner = res.owner if res else owner
            roles = self._roles_for(op, ep, owner)
            if not roles:
                continue
            if any(self._value_for_type(t, ep, {}, None, f"{op.operation_id}.probe")[0] is None for t in needed):
                continue
            role = roles[0]
            score = 0.0
            if not self.coverage.seen_cell(op.operation_id, role, "2xx"):
                score += 6
            if ep.newest is not None and ep.newest in needed:
                score += 3
            if op.produces and not ep.owned.get(op.produces):
                score += 2
            executions = ep.executed.get(op.operation_id, 0)
            score += 1 if executions == 0 else -4 * executions
            if op.destructive:
                score -= 8
            if (op.operation_id, ep.state.state_hash) in ep.blocked:
                score -= 10
            if needed and not owned_needed:
                score -= 3
            if not needed and op.produces and ep.owned.get(op.produces):
                score -= 2
            score += ep.rng.random() * 0.5
            if best is None or score > best[0]:
                best = (score, op, owner)
        if best is None or best[0] < -6:
            return None
        _, op, owner = best
        return self._requests_for(op, ep, owner)

    def _follow_up(self, ep: EpisodeState) -> list[BuiltRequest] | None:
        op_id, ep.follow_up = ep.follow_up, None
        op = self.model.operations.get(op_id) if op_id else None
        if op is None or not self.validator.operation_allowed(op.operation_id):
            return None
        if (op.operation_id, ep.state.state_hash) in ep.blocked:
            return None
        owner = None
        for t in op.consumes():
            res = ep.target(t, op)
            owner = res.owner if res else owner
        # a sibling is sized from its parent (e.g. the parent's whole open quantity), not drawn at random
        ep.sibling_values = op.produces is not None
        try:
            return self._requests_for(op, ep, owner)
        finally:
            ep.sibling_values = False

    def _twin_first(self, op: Operation, roles: list[str | None]) -> list[str | None]:
        """Multi-actor mode: lead with a role that has a second synthetic account, so the step can be
        interleaved by two independent sessions of the same role (known-allowed roles first)."""
        named = [r for r in roles if r is not None]
        allowed = [r for r in named if self.permissions.get((op.operation_id, r)) == "allowed"]
        twin = next((r for r in allowed or named if len(self.validator.actors_for_role(r)) >= 2), None)
        if twin is None or roles[0] == twin:
            return roles
        return [twin, *[r for r in roles if r != twin]]

    def _requests_for(self, op: Operation, ep: EpisodeState, owner: str | None) -> list[BuiltRequest] | None:
        roles = self._roles_for(op, ep, owner)
        if ep.mode.multi and op.mutating and len(roles) > 1:
            roles = self._twin_first(op, roles)
        role = roles[0] if roles else None
        actor = self._account(role, owner)
        main = self._build(op, ep, role, actor, "main")
        if main is None:
            return None
        requests: list[BuiltRequest] = []
        mode = ep.mode
        if mode.role_probes and op.secured:
            for other in [r for r in roles[1:] if r is not None and (op.operation_id, r) not in self.permissions][
                : self.config.max_probes_per_step
            ]:
                requests.append(self._variant(main, purpose="role_probe", role=other, actor=self._account(other, None)))
        if mode.boundary and main.body and main.numeric_fields:
            requests.extend(self._boundary_probes(main, ep)[: self.config.max_probes_per_step])
        if mode.fuzz and isinstance(main.body, dict):
            requests.extend(self._fuzz_probes(main, ep)[: self.config.max_probes_per_step])
        requests.append(main)
        if mode.multi and op.mutating and role is not None:
            twin = self._multi_actor_twin(main, ep, op, role, owner)
            if twin is not None:
                requests.append(twin)
        return requests

    def _variant(self, base: BuiltRequest, **changes: Any) -> BuiltRequest:
        data = {**base.__dict__, **changes}
        return BuiltRequest(**data)

    def _boundary_probes(self, main: BuiltRequest, ep: EpisodeState) -> list[BuiltRequest]:
        probes: list[BuiltRequest] = []
        props = self.model.resolver.properties(main.op.body_schema)
        for name in main.numeric_fields:
            current = main.body.get(name)
            if isinstance(current, int) and not isinstance(current, bool):
                probes.append(self._variant(main, body={**main.body, name: current + 1}, purpose="boundary_probe"))
            for value, valid, label in boundary_values(self.model.resolver, props.get(name, {})):
                if not valid and label in ("above_max", "below_min"):
                    probes.append(
                        self._variant(main, body={**main.body, name: value}, purpose="boundary_probe", valid=False)
                    )
        ep.rng.shuffle(probes)
        return probes

    def _fuzz_probes(self, main: BuiltRequest, ep: EpisodeState) -> list[BuiltRequest]:
        probes: list[BuiltRequest] = []
        props = self.model.resolver.properties(main.op.body_schema)
        for name in sorted(main.body):
            for value, valid, label in boundary_values(self.model.resolver, props.get(name, {})):
                if label in ("wrong_type", "null", "not_in_enum", "above_max_length") and not valid:
                    probes.append(
                        self._variant(main, body={**main.body, name: value}, purpose="fuzz_probe", valid=False)
                    )
            if name in main.op.required_body:
                probes.append(
                    self._variant(
                        main, body={k: v for k, v in main.body.items() if k != name}, purpose="fuzz_probe", valid=False
                    )
                )
        ep.rng.shuffle(probes)
        return probes

    def _multi_actor_twin(
        self, main: BuiltRequest, ep: EpisodeState, op: Operation, role: str, owner: str | None
    ) -> BuiltRequest | None:
        """Second, independently authenticated session of the same role (interleaved schedule)."""
        second = self._account(role, owner, index=1)
        if second is None or second == main.actor:
            return None
        if op.produces:
            return self._variant(main, actor=second, purpose="multi_actor")
        consumed = op.consumes()
        if not consumed:
            return None
        rtype = consumed[0]
        siblings = [r for r in ep.owned.get(rtype, []) if r is not main.target and op.operation_id not in r.consumed]
        if not siblings:
            return None
        other = siblings[-1]
        param = next((p for p in op.path_params if p.resource == rtype), None)
        if param is None or main.target is None:
            return None
        path = main.path.replace(f"/{main.target.rid}", f"/{other.rid}", 1)
        return self._variant(main, actor=second, purpose="multi_actor", path=path, target=other)

    # ------------------------------------------------------------------ execution
    def _action_spec(self, req: BuiltRequest, index: int) -> ActionSpec:
        return ActionSpec(
            action_id=f"{req.op.operation_id}-{index}",
            actor_id=req.actor or "anonymous",
            kind=ActionKind.REST,
            target_handle=req.op.handle,
            inputs={"path": req.path, "query": req.query, "body": req.body},
            rationale=req.purpose,
        )

    def _http_spec(self, req: BuiltRequest) -> HttpRequestSpec:
        return HttpRequestSpec(
            method=req.op.method,  # type: ignore[arg-type]
            path=req.path,
            operation_id=req.op.operation_id,
            query=req.query,
            body=req.body,
            actor=req.actor,
            timeout_ms=30_000,
        )

    def _observe_reads(self, ep: EpisodeState) -> list[BuiltRequest]:
        reads: list[BuiltRequest] = []
        touched = sorted(ep.owned, key=lambda t: 0 if t == ep.newest else 1)
        for rtype in touched[: self.config.max_observe_reads]:
            res = ep.latest(rtype)
            op = self.model.get_by_id(rtype)
            if res is None or op is None or not self.validator.operation_allowed(op.operation_id):
                continue
            roles = self._roles_for(op, ep, res.owner)
            role = roles[0] if roles else None
            actor = (
                res.owner
                if role is not None and self._account(role, res.owner) == res.owner
                else self._account(role, None)
            )
            built = self._build(op, ep, role, actor, "observe")
            if built is not None:
                built.target = res
                reads.append(built)
        gets = sorted(
            (
                o
                for o in self.model.operations.values()
                if o.method == "GET" and self.validator.operation_allowed(o.operation_id)
            ),
            key=lambda o: o.operation_id,
        )
        if gets:
            op = gets[ep.step % len(gets)] if ep.step < len(gets) else gets[ep.rng.randrange(len(gets))]
            roles = self.validator.allowed_roles() if op.secured else []
            role = roles[(ep.step + ep.seed) % len(roles)] if roles else None
            built = self._build(op, ep, role, self._account(role, None), "observe")
            if built is not None:
                reads.append(built)
        return reads

    def _plan(
        self, ep: EpisodeState, requests: list[BuiltRequest], reads: list[BuiltRequest], replay_index: int | None
    ) -> tuple[ExecutablePlan, dict[str, BuiltRequest], list[RecordedRequest]]:
        named: dict[str, BuiltRequest] = {}
        specs: dict[str, HttpRequestSpec] = {}
        sql: dict[str, SqlObservation] = {}
        setup: list[Action] = []
        actions: list[Action] = []
        observe: list[Action] = []
        recorded: list[RecordedRequest] = []
        probes = self.invariants.store_probes if self.store_enabled else []
        if ep.step == 0:
            for probe in probes:
                sql[f"b_{probe.probe_id}"] = SqlObservation(sql=probe.sql, max_rows=1)
                setup.append(SqlObserveAction(observation=f"b_{probe.probe_id}"))
        for index, req in enumerate(requests):
            name = f"s{ep.step}_r{index}"
            named[name] = req
            specs[name] = self._http_spec(req)
            actions.append(HttpAction(request=name))
            recorded.append(self._recorded(name, req, ep.step))
            if index == replay_index and self.snapshot_sql:
                snap_a, snap_b, again = f"s{ep.step}_snap_a", f"s{ep.step}_snap_b", f"s{ep.step}_r{index}x"
                sql[snap_a] = SqlObservation(sql=self.snapshot_sql, max_rows=1)
                sql[snap_b] = SqlObservation(sql=self.snapshot_sql, max_rows=1)
                replay = self._variant(req, purpose="replay")
                named[again] = replay
                specs[again] = self._http_spec(replay)
                actions += [
                    SqlObserveAction(observation=snap_a),
                    HttpAction(request=again),
                    SqlObserveAction(observation=snap_b),
                ]
                recorded += [
                    RecordedRequest(snap_a, "", "", "", None, step=ep.step, kind="sql", sql=self.snapshot_sql),
                    self._recorded(again, replay, ep.step),
                    RecordedRequest(snap_b, "", "", "", None, step=ep.step, kind="sql", sql=self.snapshot_sql),
                ]
        for index, req in enumerate(reads):
            name = f"s{ep.step}_o{index}"
            named[name] = req
            specs[name] = self._http_spec(req)
            observe.append(HttpAction(request=name))
        for probe in probes:
            sql[probe.probe_id] = SqlObservation(sql=probe.sql, max_rows=1)
            observe.append(SqlObserveAction(observation=probe.probe_id))
        body = {"requests": specs, "sql": sql, "setup": setup, "actions": actions, "observe": observe}
        plan = ExecutablePlan(
            plan_hash=content_hash({k: _dump(v) for k, v in body.items()}),
            oracle_id="discovery-step",
            requests=specs,
            sql_observations=sql,
            setup=setup,
            actions=actions,
            observe=observe,
        )
        return plan, named, recorded

    @staticmethod
    def _recorded(name: str, req: BuiltRequest, step: int) -> RecordedRequest:
        return RecordedRequest(
            name=name,
            operation_id=req.op.operation_id,
            method=req.op.method,
            path=req.path,
            actor=req.actor,
            body=req.body,
            query=dict(req.query),
            step=step,
        )

    def _replay_index(self, ep: EpisodeState, requests: list[BuiltRequest]) -> int | None:
        if ep.mode.replay == "none" or not self.snapshot_sql:
            return None
        for index, req in enumerate(requests):
            if req.purpose != "main" or not req.op.mutating:
                continue
            keyed = bool(req.op.keyed_fields) or req.op.method in ("PUT", "DELETE")
            if ep.mode.replay == "keyed" and not keyed:
                return None
            if ep.mode.replay == "all" and req.op.produces and not keyed:
                return None
            return index
        return None

    async def _run_step(self, ep: EpisodeState, handle: EpisodeHandle, requests: list[BuiltRequest]) -> bool:
        main = next(r for r in requests if r.purpose == "main")
        for index, req in enumerate(requests):
            try:
                self.validator.validate(self._action_spec(req, index))
            except PolicyDeniedError as exc:
                self.notes.append(f"{ep.key} step {ep.step}: action denied before execution: {exc.message}"[:300])
                ep.blocked.add((req.op.operation_id, ep.state.state_hash))
                return False
        reads = self._observe_reads(ep)
        replay_index = self._replay_index(ep, requests)
        plan, named, recorded = self._plan(ep, requests, reads, replay_index)
        receipt = await self.sandbox.run(plan, label=f"{ep.key}-s{ep.step}")
        self.budget.charge_storage(len(receipt.model_dump_json()))
        state_before = ep.state
        ep.executed[main.op.operation_id] = ep.executed.get(main.op.operation_id, 0) + 1
        infra = receipt.infra
        if not infra.runner_ok or not infra.target_healthy or infra.timed_out or infra.policy_denied:
            self.infra_failures += 1
            await self._record_infra(ep, "step:" + ",".join(sorted(set(infra.errors))[:3]), "sandbox step failed")
            raise _InfraAbort()
        violations: list[tuple[Violation, int]] = []
        new_cells: list[str] = []
        permissions: dict[tuple[str, str], str] = {}
        statuses: dict[str, int | None] = {}
        outcomes: dict[str, str] = {}
        main_status: int | None = None
        trigger_op: str | None = None
        http_count = 0
        for obs in receipt.http:
            req = named.get(obs.request)
            if req is None:
                continue
            statuses[obs.request] = obs.status
            if obs.phase == "actions":
                http_count += 1
            if obs.status is None:
                outcomes[obs.request] = f"error:{(obs.error or 'unknown')[:24]}"
                violations.append((self._infra_violation(req, obs), ep.step))
                continue
            outcomes[obs.request] = str(obs.status)
            if self.coverage.hit(req.op.operation_id, req.role, obs.status):
                new_cells.append(coverage_key(req.op.operation_id, req.role, obs.status))
            if req.role is not None and req.purpose in ("main", "role_probe", "observe", "multi_actor"):
                # 2xx and 409 (a state conflict raised after authorization) prove the role may act;
                # 404/422 do not (non-disclosure, or validation that runs before the permission check)
                verdict = (
                    "allowed"
                    if 200 <= obs.status < 300 or obs.status == 409
                    else "denied"
                    if obs.status in (401, 403)
                    else None
                )
                if verdict and self.permissions.get((req.op.operation_id, req.role)) != verdict:
                    if verdict == "allowed" or (req.op.operation_id, req.role) not in self.permissions:
                        self.permissions[(req.op.operation_id, req.role)] = verdict
                        permissions[(req.op.operation_id, req.role)] = verdict
            for v in check_response(
                req.op, obs, self.model, builtins=self.invariants.builtins, request_valid=req.valid
            ):
                v.details.setdefault("declared_statuses", sorted(int(s) for s in req.op.responses if s.isdigit()))
                v.details.setdefault("purpose", req.purpose)
                violations.append((v, ep.step))
            if 200 <= obs.status < 300:
                self._absorb(ep, req, obs)
                if obs.phase == "actions" and req.op.mutating:
                    trigger_op = req.op.operation_id
                    if req.target is not None:
                        req.target.consumed.add(req.op.operation_id)
            if req.purpose == "main":
                main_status = obs.status
        for rec in recorded:
            if rec.kind == "http":
                rec.status = statuses.get(rec.name)
        ep.actions += http_count
        self.budget.charge_actions(http_count)
        self._adapt(ep, main, main_status, state_before)
        if main_status is not None and 200 <= main_status < 300:
            ep.plan_follow_up(main.op, main.target)
        sql_rows = {s.name: s.rows for s in receipt.sql if s.error is None}
        for s in receipt.sql:
            if s.error is not None:
                self.notes.append(f"{ep.key}: store observation {s.name} failed ({s.error[:80]})")
        violations += [(v, ep.step) for v in self._store_violations(ep, sql_rows, trigger_op)]
        if replay_index is not None:
            violations += [(v, ep.step) for v in self._replay_violation(ep, requests[replay_index], sql_rows, statuses)]
        ep.requests.extend(recorded)
        after = self._current_state(ep, main.role)
        ep.state = after
        transitions: list[tuple[TransitionRecord, str | None, str]] = []
        progressed = bool(new_cells)
        if self.coverage.add_state(after.state_hash):
            progressed = True
        if main_status is not None:
            edge = TransitionRecord(
                from_state=state_before.state_hash,
                to_state=after.state_hash,
                action_kind=ActionKind.REST,
                action_handle=main.op.handle,
                actor_id=main.actor or "anonymous",
            )
            if self.coverage.add_transition(
                state_before.state_hash, after.state_hash, main.op.handle, main.actor or "anonymous"
            ):
                progressed = True
            transitions.append((edge, main.role, coverage_key(main.op.operation_id, main.role, main_status)))
        await self.recorder.step_recorded(
            handle,
            StepRecord(
                step=ep.step,
                actions=[(r, outcomes.get(r.name, "observed" if r.kind == "sql" else "not_reached")) for r in recorded],
                state_before=state_before,
                state_after=after,
                transitions=transitions,
                new_cells=new_cells,
                permissions=permissions,
            ),
        )
        for violation, step in violations:
            await self._record(ep, violation, step, state_before, after)
        return progressed

    def _absorb(self, ep: EpisodeState, req: BuiltRequest, obs: HttpObservation) -> None:
        body = obs.json_body
        op = req.op
        if isinstance(body, Mapping) and "id" in body:
            snapshot = dict(body)
            if op.produces and req.purpose in ("main", "multi_actor", "role_probe") and obs.phase == "actions":
                ep.add_owned(op.produces, body["id"], snapshot, req.actor)
            elif op.returns:
                if any(r.rid == body["id"] for r in ep.owned.get(op.returns, [])):
                    ep.update(op.returns, body["id"], snapshot)
                else:
                    bucket = ep.known.setdefault(op.returns, [])
                    if body["id"] not in bucket:
                        bucket.append(body["id"])
        if op.list_of:
            items = body.get("items") if isinstance(body, Mapping) else body
            if isinstance(items, list):
                bucket = ep.known.setdefault(op.list_of, [])
                for item in items[:50]:
                    if isinstance(item, Mapping) and item.get("id") is not None and item["id"] not in bucket:
                        bucket.append(item["id"])

    def _adapt(self, ep: EpisodeState, main: BuiltRequest, status: int | None, before: StateSignature) -> None:
        if status is None or 200 <= status < 300:
            return
        op_id = main.op.operation_id
        if status == 422 and op_id not in ep.include_optional:
            ep.include_optional.add(op_id)
            return
        if status in (404, 409):
            key = (op_id, before.state_hash)
            ep.rejections[key] = ep.rejections.get(key, 0) + 1
            # inputs that rotate on a rejection (fixture ids, relational numbers) get one more attempt in the
            # same state with the next value; anything else is not retried there
            if ep.rejections[key] >= 2 or not (main.fixture_fields or main.numeric_fields):
                ep.blocked.add(key)
            for name in main.fixture_fields:
                slot = f"{op_id}.{name}"
                ep.fixture_offset[slot] = ep.fixture_offset.get(slot, 0) + 1
            for name in main.numeric_fields:
                slot = f"{op_id}.{name}"
                ep.relational_offset[slot] = ep.relational_offset.get(slot, 0) + 1

    def _current_state(self, ep: EpisodeState, role: str | None) -> StateSignature:
        resources = {t: items[-1].snapshot for t, items in ep.owned.items() if items}
        return state_signature(role=role, route=None, resources=resources)

    def _store_violations(self, ep: EpisodeState, rows: Mapping[str, Any], trigger: str | None) -> list[Violation]:
        out: list[Violation] = []
        for probe in self.invariants.store_probes if self.store_enabled else []:
            if ep.step == 0:
                base = probe_violations(rows.get(f"b_{probe.probe_id}"))
                ep.baseline[probe.probe_id] = base or 0
                if base:
                    self.notes.append(
                        f"{invariant_key(probe.invariant)}/{probe.predicate_id}: {base} row(s) already violate the "
                        "rule in the fresh fixture (excluded as baseline)"
                    )
            count = probe_violations(rows.get(probe.probe_id))
            if count is None:
                continue
            threshold = max(ep.baseline.get(probe.probe_id, 0), ep.reported.get(probe.probe_id, 0))
            if count > threshold:
                ep.reported[probe.probe_id] = count
                out.append(
                    store_violation(probe, baseline=ep.baseline.get(probe.probe_id, 0), count=count, trigger=trigger)
                )
        return out

    def _replay_violation(
        self, ep: EpisodeState, req: BuiltRequest, rows: Mapping[str, Any], statuses: Mapping[str, int | None]
    ) -> list[Violation]:
        if "idempotency" not in self.invariants.builtins:
            return []
        keyed = bool(req.op.keyed_fields) or req.op.method in ("PUT", "DELETE")
        before = rows.get(f"s{ep.step}_snap_a")
        after = rows.get(f"s{ep.step}_snap_b")
        replay_status = next((s for n, s in statuses.items() if n.endswith("x")), None)
        if not keyed or not before or not after or replay_status is None or not 200 <= replay_status < 300:
            return []
        violation = idempotency_violation(
            req.op, before=before[0], after=after[0], labels=self.snapshot_labels, replay_status=replay_status
        )
        return [violation] if violation else []

    def _infra_violation(self, req: BuiltRequest, obs: HttpObservation) -> Violation:
        return Violation(
            rule_kind="infra",
            invariant_id="builtin-infrastructure",
            invariant_version=1,
            strict_capable=False,
            severity="low",
            predicate=f"{req.op.operation_id}: request completes ({(obs.error or 'error')[:40]})",
            expected="the sandboxed service answers the request",
            actual=f"request failed without a response: {(obs.error or 'unknown')[:80]}",
            operation_id=req.op.operation_id,
            request_name=obs.request,
        )

    async def _record_infra(self, ep: EpisodeState, kind: str, message: str) -> None:
        violation = Violation(
            rule_kind="infra",
            invariant_id="builtin-infrastructure",
            invariant_version=1,
            strict_capable=False,
            severity="low",
            predicate=f"infrastructure: {kind}"[:500],
            expected="a healthy sandbox for the whole episode",
            actual=message[:300],
        )
        await self._record(ep, violation, ep.step, ep.state, ep.state)

    async def _record(
        self, ep: EpisodeState, violation: Violation, step: int, before: StateSignature, after: StateSignature
    ) -> None:
        occurrence = Occurrence(
            episode_key=ep.key,
            episode_seed=ep.seed,
            strategy=ep.strategy.value if ep.key != "ep-0000-invariant-probes" else "invariant_probes",
            step=step,
            actions=list(ep.requests),
            trigger_step=step,
            state_before=before.state_hash,
            state_after=after.state_hash,
        )
        finding, created = self.book.record(violation, occurrence)
        await self.recorder.finding_recorded(finding, occurrence, created)

    # ------------------------------------------------------------------ invariant probes (API scope)
    async def _probe_episode(self, ep: EpisodeState, handle: EpisodeHandle) -> None:
        for spec in self.invariants.api_invariants:
            if self.budget.exhausted() is not None:
                return
            oracle = api_invariant_oracle(spec)
            try:
                compiled, plan = compile_executable_plan(oracle)
            except BugCloneError as exc:
                self.unsupported.append(f"{invariant_key(spec)}: {exc.message}")
                continue
            for name, request in compiled.requests.items():
                if request.actor is not None and request.actor not in self.validator.allowed_actors:
                    self.unsupported.append(f"{invariant_key(spec)}: request {name} uses an actor outside the campaign")
                    break
            else:
                receipt = await self.sandbox.run(plan, label=f"{ep.key}-{spec.invariant_id}")
                await self._evaluate_api_invariant(ep, handle, spec, compiled, receipt)

    async def _evaluate_api_invariant(
        self, ep: EpisodeState, handle: EpisodeHandle, spec: Any, compiled: Any, receipt: ExecutionReceipt
    ) -> None:
        result = await self.evaluator.evaluate(compiled, receipt, None)
        count = 0
        recorded: list[RecordedRequest] = []
        for obs in receipt.http:
            request = compiled.requests.get(obs.request)
            if request is None:
                continue
            count += 1
            role = next((a.role for a in self.model.accounts if a.id == request.actor), None)
            if request.operation_id and obs.status is not None:
                self.coverage.hit(request.operation_id, role, obs.status)
            recorded.append(
                RecordedRequest(
                    name=obs.request,
                    operation_id=request.operation_id or "",
                    method=request.method,
                    path=request.path,
                    actor=request.actor,
                    body=request.body,
                    status=obs.status,
                    step=0,
                )
            )
        ep.actions += count
        self.budget.charge_actions(count)
        ep.requests = recorded
        await self.recorder.step_recorded(
            handle,
            StepRecord(
                step=ep.step,
                actions=[(r, str(r.status)) for r in recorded],
                state_before=ep.state,
                state_after=ep.state,
                transitions=[],
                new_cells=[],
                permissions={},
            ),
        )
        first = receipt.http[0] if receipt.http else None
        base = {
            "invariant_id": spec.invariant_id,
            "invariant_version": spec.version,
            "operation_id": first.operation_id if first else None,
            "http_status": first.status if first else None,
            "request_name": first.request if first else None,
            "api_invariant": spec,
        }
        if result.outcome == OracleOutcome.PASS:
            if any(o.status is not None and 400 <= o.status < 500 for o in receipt.http):
                violation = Violation(
                    rule_kind="expected_rejection",
                    strict_capable=False,
                    severity="low",
                    predicate=f"invariant {spec.invariant_id}: approved rejection confirmed",
                    expected=spec.description or "the approved rule holds",
                    actual="the request was rejected as the approved rule requires",
                    **base,
                )
                await self._record(ep, violation, ep.step, ep.state, ep.state)
        elif result.outcome in (OracleOutcome.MATCHED_FAILURE, OracleOutcome.DIFFERENT_FAILURE):
            failed = [a for a in result.assertions if a.phase == "expected" and not a.passed]
            violation = Violation(
                rule_kind="api",
                strict_capable=spec.supports_strict_verification(),
                severity=spec.severity,
                predicate=f"invariant {spec.invariant_id}: " + "; ".join(a.id for a in failed)[:400],
                expected=spec.description or "the approved API rule holds",
                actual="failed checks: " + ", ".join(a.id for a in failed)[:400],
                **base,
            )
            await self._record(ep, violation, ep.step, ep.state, ep.state)
        else:
            self.notes.append(f"{invariant_key(spec)}: probe {result.outcome.value} - " + "; ".join(result.notes)[:200])

    # ------------------------------------------------------------------ triage
    async def _triage(self) -> None:
        """Replay each candidate's recorded sequence once in a fresh state with its derived oracle."""
        candidates = [
            f for f in self.book.findings() if f.status in (FindingStatus.CANDIDATE, FindingStatus.NEEDS_ORACLE_REVIEW)
        ][: self.config.max_triage]
        for finding in candidates:
            if self.budget.remaining_seconds() < 15:
                self.notes.append("triage stopped: wall-time budget nearly exhausted")
                return
            payload = finding.spec_payload()
            try:
                oracle = derive_oracle(payload)
                compiled, plan = compile_executable_plan(oracle)
            except (UnsupportedError, BugCloneError) as exc:
                finding.triage = {"replayed": False, "reason": exc.message[:300]}
                await self.recorder.triaged(finding)
                continue
            try:
                await self.sandbox.reset()
                receipt = await self.sandbox.run(plan, label=f"triage-{finding.fingerprint[7:23]}")
            except BugCloneError as exc:
                finding.triage = {"replayed": False, "reason": f"sandbox: {exc.message}"[:300]}
                await self.recorder.triaged(finding)
                continue
            result = await self.evaluator.evaluate(compiled, receipt, None)
            triage: dict[str, Any] = {"replayed": True, "outcome": result.outcome.value, "notes": result.notes[:10]}
            if result.outcome == OracleOutcome.MATCHED_FAILURE:
                reference = reference_from_result(result, run_id=self.campaign_id, provenance="discovery_episode")
                triage["reference_signature"] = reference.model_dump(mode="json")
            elif result.outcome == OracleOutcome.PASS:
                finding.status = FindingStatus.FLAKY
                finding.confidence = "statistical"
            elif result.outcome == OracleOutcome.INCONCLUSIVE:
                finding.status = FindingStatus.INCONCLUSIVE
            finding.triage = triage
            await self.recorder.triaged(finding)


class _InfraAbort(BackendUnavailableError):
    def __init__(self) -> None:
        super().__init__("the sandbox reported an infrastructure failure during the step")


def _episode_ordinal(key: str) -> int:
    """1-based position of a walk episode in the schedule (``ep-0001-model_based`` -> 1)."""
    parts = key.split("-")
    return int(parts[1]) if len(parts) > 1 and parts[1].isdigit() else 0


def _id_type(key: str) -> str | None:
    lowered = key.lower()
    return lowered[:-3] if lowered.endswith("_id") and len(lowered) > 3 else None


def _dump(value: Any) -> Any:
    if isinstance(value, dict):
        return {k: _dump(v) for k, v in value.items()}
    if isinstance(value, list):
        return [_dump(v) for v in value]
    if hasattr(value, "model_dump"):
        return value.model_dump(mode="json")
    return value
