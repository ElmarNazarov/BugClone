# SPDX-License-Identifier: Apache-2.0
"""In-sandbox plan executor: runs the ``http``, ``sql_observe``, ``wait`` and ``event`` actions of an
ExecutablePlan phase by phase (setup -> actions -> observe) and produces an ExecutionReceipt.

``ui`` and ``command`` actions are delegated by the launcher to the browser-runner container and to
``docker compose exec``; if they reach this executor they are reported as infrastructure errors.
Every request targets a sandbox service by name; redirects are never followed (TH-04).
"""

from __future__ import annotations

import asyncio
import errno
import json
import re
import socket
import time
from collections.abc import Mapping
from datetime import datetime
from typing import Any
from urllib.parse import quote

import httpx

from bugclone_domain.compile import ExecutablePlan, Phase
from bugclone_domain.ids import new_id
from bugclone_domain.models.oracle import (
    Action,
    EventAction,
    ExecutionReceipt,
    HttpAction,
    HttpObservation,
    HttpRequestSpec,
    InfraStatus,
    SqlObservationResult,
    SqlObserveAction,
    WaitAction,
)
from bugclone_domain.models.platform import EventStep
from bugclone_runner.context import EventPlanBinding, SandboxContext
from bugclone_runner.receipts import bound_receipt, excerpt, utcnow
from bugclone_runner.sandbox_exec.sql import PsycopgBackend, SqlBackend, SqlQueryError

_PLACEHOLDER = re.compile(r"\{([A-Za-z_][A-Za-z0-9_]*)\}")
_KEPT_RESPONSE_HEADERS = {"content-type", "content-length", "location", "retry-after", "x-request-id", "etag"}
USER_AGENT = "bugclone-sandbox-exec/1"


class UnresolvedVariableError(Exception):
    def __init__(self, name: str) -> None:
        super().__init__(name)
        self.name = name


def _substitute_text(text: str, variables: Mapping[str, Any], *, url: bool) -> str:
    def repl(match: re.Match[str]) -> str:
        name = match.group(1)
        if name not in variables:
            raise UnresolvedVariableError(name)
        value = variables[name]
        rendered = (
            value if isinstance(value, str) else json.dumps(value) if isinstance(value, dict | list) else str(value)
        )
        return quote(rendered, safe="") if url else rendered

    return _PLACEHOLDER.sub(repl, text)


def substitute_value(value: Any, variables: Mapping[str, Any]) -> Any:
    """Substitute ``{name}`` placeholders inside a JSON body. A string that is exactly one
    placeholder takes the variable's typed value; embedded placeholders are rendered as text.
    Placeholders naming unknown variables are left untouched (bodies may contain literal braces)."""
    if isinstance(value, str):
        exact = _PLACEHOLDER.fullmatch(value)
        if exact and exact.group(1) in variables:
            return variables[exact.group(1)]
        return _PLACEHOLDER.sub(
            lambda m: str(variables[m.group(1)]) if m.group(1) in variables else m.group(0),
            value,
        )
    if isinstance(value, list):
        return [substitute_value(v, variables) for v in value]
    if isinstance(value, dict):
        return {k: substitute_value(v, variables) for k, v in value.items()}
    return value


# Error codes shared with ``bugclone_oracle.evaluator.classify_error``: a code containing "timeout"
# is TIMEOUT, one containing "policy" is POLICY_DENIED, everything else INFRA_ERROR.
ERROR_TIMEOUT = "timeout"
ERROR_CONNECTION_REFUSED = "connection_refused"
ERROR_POLICY_DENIED = "policy_denied"
# SQLSTATEs of a statement/lock/idle timeout: reported as ``sql_timeout:<state>`` (TIMEOUT).
SQL_TIMEOUT_STATES = frozenset({"57014", "55P03", "25P03", "25P04"})


def _refused(exc: BaseException) -> bool:
    if isinstance(exc, ConnectionRefusedError):
        return True
    if isinstance(exc, OSError) and exc.errno in (errno.ECONNREFUSED, getattr(errno, "WSAECONNREFUSED", -1)):
        return True
    if isinstance(exc, BaseExceptionGroup):
        return bool(exc.exceptions) and all(_refused(e) for e in exc.exceptions)
    return False


def classify_http_error(exc: BaseException) -> str:
    if isinstance(exc, httpx.TimeoutException):
        return ERROR_TIMEOUT
    cause: BaseException | None = exc
    seen: set[int] = set()
    while cause is not None and id(cause) not in seen:
        seen.add(id(cause))
        if isinstance(cause, socket.gaierror):
            return "dns"
        if _refused(cause):
            return ERROR_CONNECTION_REFUSED
        cause = cause.__cause__ or cause.__context__
    text = str(exc).lower()
    if "name or service not known" in text or "temporary failure in name resolution" in text or "getaddrinfo" in text:
        return "dns"
    if isinstance(exc, httpx.ConnectError):
        return ERROR_CONNECTION_REFUSED if "refused" in text else "connect_error"
    if isinstance(exc, httpx.RemoteProtocolError):
        return "protocol_error"
    return "http_error"


class PlanExecutor:
    """Executes one ExecutablePlan against sandbox-local services."""

    def __init__(
        self,
        plan: ExecutablePlan,
        context: SandboxContext,
        *,
        sql_backend: SqlBackend | None = None,
        transport: httpx.AsyncBaseTransport | None = None,
    ) -> None:
        self.plan = plan
        self.ctx = context
        self.sql_backend: SqlBackend = sql_backend or PsycopgBackend()
        self._transport = transport
        self.variables: dict[str, Any] = {**plan.variables, **context.variables}
        self.http: list[HttpObservation] = []
        self.sql: list[SqlObservationResult] = []
        self.infra = InfraStatus()
        self.reached = 0
        self.truncated = False
        self._event_payloads: dict[tuple[str, str], dict[str, Any]] = {}
        self._client: httpx.AsyncClient | None = None

    # ------------------------------------------------------------------------------- run
    async def run(self) -> ExecutionReceipt:
        started = utcnow()
        total = sum(len(actions) for _, actions in self.plan.phases())
        # One connection per request: a target that closes a kept-alive connection after answering
        # (uvicorn does so after an unhandled exception's 500) must not turn the next request into an
        # infrastructure error on the reused, already-closed connection.
        async with httpx.AsyncClient(
            follow_redirects=False,
            trust_env=False,
            transport=self._transport,
            headers={"User-Agent": USER_AGENT},
            limits=httpx.Limits(max_keepalive_connections=0),
        ) as client:
            self._client = client
            try:
                await asyncio.wait_for(self._run_phases(), timeout=self.ctx.timeout_ms / 1000)
            except TimeoutError:
                self.infra.timed_out = True
                self.infra.errors.append("executor_timeout")
            finally:
                try:
                    await self.sql_backend.close()
                except Exception:
                    self.infra.errors.append("sql_close_failed")
        return self._receipt(started, utcnow(), total)

    async def _run_phases(self) -> None:
        for phase, actions in self.plan.phases():
            for action in actions:
                await self._dispatch(phase, action)
                self.reached += 1

    async def _dispatch(self, phase: Phase, action: Action) -> None:
        if isinstance(action, HttpAction):
            await self._http_action(phase, action)
        elif isinstance(action, SqlObserveAction):
            await self._sql_action(phase, action)
        elif isinstance(action, WaitAction):
            await asyncio.sleep(action.ms / 1000)
        elif isinstance(action, EventAction):
            await self._event_action(phase, action)
        else:
            self.infra.runner_ok = False
            self.infra.errors.append(f"action_not_supported_in_sandbox_exec:{action.kind}")

    def _receipt(self, started: datetime, finished: datetime, total: int) -> ExecutionReceipt:
        receipt = ExecutionReceipt(
            receipt_id=new_id(),
            run_id=self.ctx.run_id,
            runtime_id=self.ctx.runtime_id,
            candidate_hash=self.ctx.candidate_hash,
            started_at=started,
            finished_at=finished,
            infra=self.infra,
            http=self.http,
            sql=self.sql,
            variables=self.variables,
            reached_actions=self.reached,
            total_actions=total,
            truncated=self.truncated,
        )
        return bound_receipt(receipt, self.ctx.max_output_bytes)

    # ------------------------------------------------------------------------------- http
    async def _http_action(self, phase: Phase, action: HttpAction) -> None:
        spec = self.plan.requests.get(action.request)
        if spec is None:
            self.infra.errors.append(f"unknown_request:{action.request}")
            self.http.append(
                HttpObservation(phase=phase, request=action.request, method="GET", path="", error="unknown_request")
            )
            return
        obs = await self._send(phase, action.request, spec)
        self.http.append(obs)
        if action.save_as and obs.error is None:
            self.variables[action.save_as] = obs.json_body if obs.json_body is not None else obs.text_excerpt

    def _deny(self, error: str) -> None:
        """A plan step that targets something outside the sandbox: denied by policy, never attempted."""
        self.infra.policy_denied = True
        self.infra.blocked_egress_attempts += 1
        self.infra.errors.append(f"{ERROR_POLICY_DENIED}:{error}")

    def _actor_headers(self, actor: str | None) -> dict[str, str] | None:
        if actor is None:
            return {}
        cred = self.ctx.actors.get(actor)
        return None if cred is None else dict(cred.headers)

    async def _send(self, phase: Phase, name: str, spec: HttpRequestSpec) -> HttpObservation:
        base = self.ctx.base_urls.get(spec.service)
        try:
            path = _substitute_text(spec.path, self.variables, url=True)
            query = {k: _substitute_text(v, self.variables, url=False) for k, v in spec.query.items()}
        except UnresolvedVariableError as exc:
            return HttpObservation(
                phase=phase,
                request=name,
                method=spec.method,
                path=spec.path,
                operation_id=spec.operation_id,
                error=f"unresolved_variable:{exc.name}",
            )
        if base is None:
            # Not a sandbox service: the request would leave the sandbox, so it is never sent.
            self._deny(f"unknown_service:{spec.service}")
            return HttpObservation(
                phase=phase,
                request=name,
                method=spec.method,
                path=path,
                operation_id=spec.operation_id,
                error=ERROR_POLICY_DENIED,
            )
        actor_headers = self._actor_headers(spec.actor)
        if actor_headers is None:
            self.infra.errors.append(f"actor_credentials_missing:{spec.actor}")
            return HttpObservation(
                phase=phase,
                request=name,
                method=spec.method,
                path=path,
                operation_id=spec.operation_id,
                error="actor_credentials_missing",
            )
        body: Any = None
        if spec.body_ref is not None:
            if spec.body_ref not in self.ctx.bodies:
                return HttpObservation(
                    phase=phase,
                    request=name,
                    method=spec.method,
                    path=path,
                    operation_id=spec.operation_id,
                    error="body_ref_missing",
                )
            body = self.ctx.bodies[spec.body_ref]
        elif spec.body is not None:
            body = spec.body
        if body is not None:
            body = substitute_value(body, self.variables)
        headers = {**spec.headers, **actor_headers}
        return await self._request(
            phase=phase,
            name=name,
            method=spec.method,
            url=base.rstrip("/") + path,
            display_path=path,
            operation_id=spec.operation_id,
            query=query,
            headers=headers,
            body=body,
            timeout_ms=spec.timeout_ms,
        )

    async def _request(
        self,
        *,
        phase: Phase,
        name: str,
        method: str,
        url: str,
        display_path: str,
        operation_id: str | None,
        query: Mapping[str, str],
        headers: Mapping[str, str],
        body: Any,
        timeout_ms: int,
    ) -> HttpObservation:
        assert self._client is not None, "executor client is only available inside run()"
        started = time.monotonic()
        kwargs: dict[str, Any] = {"params": dict(query), "headers": dict(headers), "timeout": timeout_ms / 1000}
        if body is not None:
            kwargs["json"] = body
        try:
            async with self._client.stream(method, url, **kwargs) as resp:
                data = bytearray()
                too_large = False
                async for chunk in resp.aiter_bytes():
                    data.extend(chunk)
                    if len(data) > self.ctx.max_body_bytes:
                        too_large = True
                        break
                status = resp.status_code
                resp_headers = {k.lower(): v for k, v in resp.headers.items() if k.lower() in _KEPT_RESPONSE_HEADERS}
                content_type = resp.headers.get("content-type", "")
                encoding = resp.charset_encoding or "utf-8"
        except httpx.HTTPError as exc:
            return HttpObservation(
                phase=phase,
                request=name,
                method=method,
                path=display_path,
                operation_id=operation_id,
                duration_ms=int((time.monotonic() - started) * 1000),
                error=classify_http_error(exc),
            )
        duration = int((time.monotonic() - started) * 1000)
        raw = bytes(data[: self.ctx.max_body_bytes])
        try:
            text = raw.decode(encoding, errors="replace")
        except LookupError:
            text = raw.decode("utf-8", errors="replace")
        json_body: Any = None
        if not too_large and raw and ("json" in content_type.lower() or raw.lstrip()[:1] in (b"{", b"[")):
            try:
                json_body = json.loads(text)
            except ValueError:
                json_body = None
        text_out, cut = excerpt(text, self.ctx.max_text_excerpt)
        if too_large or cut:
            self.truncated = True
        return HttpObservation(
            phase=phase,
            request=name,
            method=method,
            path=display_path,
            operation_id=operation_id,
            status=status,
            headers=resp_headers,
            json_body=json_body,
            text_excerpt=text_out if text_out else None,
            duration_ms=duration,
        )

    # ------------------------------------------------------------------------------- sql
    async def _sql_action(self, phase: Phase, action: SqlObserveAction) -> None:
        spec = self.plan.sql_observations.get(action.observation)
        if spec is None:
            self.infra.errors.append(f"unknown_sql_observation:{action.observation}")
            self.sql.append(SqlObservationResult(phase=phase, name=action.observation, error="unknown_observation"))
            return
        endpoint = self.ctx.databases.get(spec.service)
        if endpoint is None:
            self._deny(f"unknown_database_service:{spec.service}")
            self.sql.append(SqlObservationResult(phase=phase, name=action.observation, error=ERROR_POLICY_DENIED))
            return
        params = {k: substitute_value(v, self.variables) for k, v in spec.params.items()}
        try:
            result = await self.sql_backend.query(
                endpoint,
                spec.sql,
                params,
                max_rows=spec.max_rows,
                statement_timeout_ms=self.ctx.statement_timeout_ms,
            )
        except SqlQueryError as exc:
            code = f"sql_timeout:{exc.code}" if exc.code in SQL_TIMEOUT_STATES else f"sql_error:{exc.code}"
            self.sql.append(SqlObservationResult(phase=phase, name=action.observation, error=code))
            return
        if result.truncated:
            self.truncated = True
        self.sql.append(
            SqlObservationResult(phase=phase, name=action.observation, rows=result.rows, truncated=result.truncated)
        )

    # ------------------------------------------------------------------------------- events
    async def _event_action(self, phase: Phase, action: EventAction) -> None:
        binding = self.ctx.event_plans.get(action.event_plan_ref)
        if binding is None:
            self.infra.errors.append(f"event_plan_missing:{action.event_plan_ref}")
            return
        if binding.protocol != "http" or binding.transport is None:
            self.infra.runner_ok = False
            self.infra.errors.append(f"event_transport_unsupported:{binding.protocol}")
            return
        deadline = time.monotonic() + binding.plan.budget_ms / 1000
        for step in binding.plan.steps:
            if time.monotonic() > deadline:
                self.infra.errors.append(f"event_budget_exceeded:{binding.plan.plan_id}")
                return
            await self._event_step(phase, binding, step)

    def _event_target(self, binding: EventPlanBinding, template: str, step: EventStep) -> tuple[str, str] | None:
        """``(url, path)`` of an event endpoint on a sandbox service, or None for an unknown service."""
        assert binding.transport is not None
        base = self.ctx.base_urls.get(binding.transport.service)
        if base is None:
            return None
        path = template.replace("{channel}", quote(step.channel, safe=""))
        return base.rstrip("/") + path, path

    async def _event_step(self, phase: Phase, binding: EventPlanBinding, step: EventStep) -> None:
        transport = binding.transport
        assert transport is not None
        plan_id = binding.plan.plan_id
        name = f"event:{plan_id}:{step.step_id}"
        if step.action == "delay":
            await asyncio.sleep(step.timeout_ms / 1000)
            return
        if step.action in ("publish", "redeliver"):
            target = self._event_target(binding, transport.publish_path, step)
            if target is None:
                self._deny(f"unknown_service:{transport.service}")
                return
            key = (plan_id, step.key or step.correlation_token or step.channel)
            if step.action == "redeliver":
                payload = self._event_payloads.get(key)
                if payload is None:
                    self.infra.errors.append(f"event_redeliver_without_publish:{step.step_id}")
                    return
            else:
                body = step.payload
                if body is None and step.payload_ref is not None:
                    body = self.ctx.bodies.get(step.payload_ref)
                payload = {
                    "channel": step.channel,
                    "key": step.key,
                    "correlation_token": step.correlation_token,
                    "payload": substitute_value(body, self.variables),
                }
                self._event_payloads[key] = payload
            obs = await self._request(
                phase=phase,
                name=name,
                method=transport.method,
                url=target[0],
                display_path=target[1],
                operation_id=None,
                query={},
                headers={},
                body=payload,
                timeout_ms=step.timeout_ms,
            )
            self.http.append(obs)
            return
        if step.action == "expect":
            await self._event_expect(phase, binding, step, name)
            return
        self.infra.runner_ok = False
        self.infra.errors.append(f"event_step_unsupported:{step.action}")

    async def _event_expect(self, phase: Phase, binding: EventPlanBinding, step: EventStep, name: str) -> None:
        transport = binding.transport
        assert transport is not None
        if transport.observe_path is None:
            self.infra.errors.append(f"event_observe_unsupported:{binding.plan.plan_id}")
            return
        target = self._event_target(binding, transport.observe_path, step)
        if target is None:
            self._deny(f"unknown_service:{transport.service}")
            return
        url, display = target
        deadline = time.monotonic() + step.timeout_ms / 1000
        query = {k: v for k, v in (("key", step.key), ("correlation_token", step.correlation_token)) if v}
        while True:
            remaining_ms = max(100, int((deadline - time.monotonic()) * 1000))
            obs = await self._request(
                phase=phase,
                name=name,
                method="GET",
                url=url,
                display_path=display,
                operation_id=None,
                query=query,
                headers={},
                body=None,
                timeout_ms=min(remaining_ms, 10_000),
            )
            token = step.correlation_token or step.key
            seen = (
                obs.error is None
                and obs.status is not None
                and obs.status < 400
                and (token is None or (obs.text_excerpt is not None and token in obs.text_excerpt))
            )
            if seen or time.monotonic() >= deadline:
                if not seen and obs.error is None:
                    obs.error = "event_not_observed"
                self.http.append(obs)
                return
            await asyncio.sleep(0.25)


async def execute_plan(
    plan: ExecutablePlan,
    context: SandboxContext,
    *,
    sql_backend: SqlBackend | None = None,
    transport: httpx.AsyncBaseTransport | None = None,
) -> ExecutionReceipt:
    """Run ``plan`` and return its receipt (never raises for target-side failures)."""
    return await PlanExecutor(plan, context, sql_backend=sql_backend, transport=transport).run()
