"""Sandbox sessions for discovery (BD-24): every action runs inside a ``bugclone_runner`` sandbox.

``DockerSandbox`` provisions one isolated environment per campaign through the policy launcher,
gives each episode a fresh synthetic state (schema reset + reference fixture), mints synthetic test
tokens with the app's approved issue command and keeps them in memory only. Credentials are injected
by the runner as request headers; they never enter plans, receipts persisted by discovery, logs,
findings or the database.
"""

from __future__ import annotations

import json
import shutil
from collections.abc import Mapping
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any, Protocol

from bugclone_discovery.appmodel import LoadedApp
from bugclone_domain.canonical import content_hash
from bugclone_domain.compile import ExecutablePlan
from bugclone_domain.enums import ApprovalType, SandboxState
from bugclone_domain.errors import BackendUnavailableError, PolicyDeniedError, ValidationFailedError
from bugclone_domain.ids import new_id
from bugclone_domain.models.app import ApprovedLaunchManifest, LeaseToken
from bugclone_domain.models.oracle import ApprovedCommand, CommandAction, ExecutionReceipt
from bugclone_domain.models.policy import ProjectPolicy
from bugclone_domain.protocols import ExecutionLimits

TOKEN_COMMAND = "bc_issue_tokens"
MAX_OUTPUT_BYTES = 2 * 1024 * 1024


class Sandbox(Protocol):
    """What the discovery engine needs from an isolated environment."""

    runtime_id: str | None

    async def start(self) -> None: ...

    async def reset(self) -> None: ...

    async def run(self, plan: ExecutablePlan, *, label: str) -> ExecutionReceipt: ...

    async def close(self, reason: str) -> None: ...


class TokenVault:
    """In-memory synthetic credentials per runtime, consulted by the runner's actor resolver."""

    def __init__(self, fallback: Any = None) -> None:
        self._tokens: dict[str, dict[str, dict[str, str]]] = {}
        self._fallback = fallback

    def set(self, runtime_id: str, headers_by_actor: Mapping[str, Mapping[str, str]]) -> None:
        self._tokens[runtime_id] = {a: dict(h) for a, h in headers_by_actor.items()}

    def forget(self, runtime_id: str) -> None:
        self._tokens.pop(runtime_id, None)

    def actors(self, runtime_id: str) -> list[str]:
        return sorted(self._tokens.get(runtime_id, {}))

    def __call__(self, runtime_id: str, actor: str) -> Mapping[str, str] | None:
        headers = self._tokens.get(runtime_id, {}).get(actor)
        if headers is not None:
            return headers
        if self._fallback is not None:
            resolved = self._fallback.resolve(runtime_id, actor)
            return resolved.headers if resolved is not None else None
        return None


def install_vault(runner: Any) -> TokenVault:
    """Route the runner's actor credentials through a vault (keeps any pre-configured provider)."""
    from bugclone_runner.envs import ActorCredentials

    existing = getattr(runner, "actors", None)
    if isinstance(existing, ActorCredentials) and isinstance(getattr(existing, "_source", None), TokenVault):
        return existing._source  # type: ignore[no-any-return]
    vault = TokenVault(existing)
    runner.actors = ActorCredentials(vault)
    return vault


@dataclass
class DockerSandbox:
    """A campaign sandbox on the local Docker runner (``bugclone_runner.DockerRunner``)."""

    runner: Any
    app: LoadedApp
    project_id: str
    campaign_id: str
    policy: ProjectPolicy
    snapshot_dir: Path
    holder: str = "bugclone-discovery"
    ttl_seconds: int = 3600
    step_timeout_ms: int = 120_000
    allow_build_egress: bool = False
    runtime_id: str | None = None
    provision_notes: list[str] = field(default_factory=list)
    remove_on_close: list[Path] = field(default_factory=list)
    _vault: TokenVault | None = None
    _lease: LeaseToken | None = None

    async def start(self) -> None:
        from bugclone_runner.policy import compile_launch_manifest

        granted = {ApprovalType.ENABLE_DEPENDENCY_EGRESS} if self.allow_build_egress else set()
        manifest, decision = compile_launch_manifest(
            self.app.app_spec,
            project_id=self.project_id,
            run_id=self.campaign_id,
            policy=self.policy,
            granted=granted,
        )
        if not decision.allowed:
            raise PolicyDeniedError(
                "the sandbox launch manifest violates the project policy",
                details={"violations": [v.model_dump(mode="json") for v in decision.violations][:20]},
            )
        approved = ApprovedLaunchManifest(manifest=manifest, approval_id=None, scope_hash=content_hash(manifest))
        self._lease = LeaseToken(
            lease_id=new_id(), holder=self.holder, expires_at=datetime.now(UTC) + timedelta(seconds=self.ttl_seconds)
        )
        self._vault = install_vault(self.runner)
        ref = await self.runner.provision(approved, self._lease, snapshot_dir=self.snapshot_dir)
        self.runtime_id = ref.runtime_id
        if ref.status != SandboxState.READY:
            raise BackendUnavailableError(
                "the sandboxed application did not become healthy",
                details={"status": str(ref.status), "remediation": "inspect the sandbox logs and the app health check"},
            )

    def _require(self) -> str:
        if self.runtime_id is None:
            raise BackendUnavailableError("the discovery sandbox is not provisioned")
        return self.runtime_id

    async def reset(self) -> None:
        """Fresh synthetic state: drop/recreate the schema, load the reference fixture, mint tokens."""
        runtime_id = self._require()
        manifest = self.app.manifest
        if manifest.database is not None and self.app.schema_sql:
            await self.runner.reset_database(
                runtime_id, schema_sql=self.app.schema_sql, service=manifest.database.service
            )
            if self.app.fixture_sql:
                result = await self.runner.load_fixture_sql(
                    runtime_id, self.app.fixture_sql, service=manifest.database.service
                )
                if not result.get("loaded"):
                    raise ValidationFailedError(
                        "the reference fixture did not load into the fresh sandbox",
                        details={k: result.get(k) for k in ("error_class", "sqlstate", "line")},
                    )
        await self._issue_tokens(runtime_id)

    def auth_declaration(self) -> Any | None:
        """The token-issuing declaration: the typed ``AppSpec.auth`` (wave-4 contracts, section 9),
        else the manifest's ``auth`` (an AppSpec from an adapter that does not fill ``auth`` yet)."""
        from bugclone_runner.auth import AuthDeclaration

        manifest_declared = AuthDeclaration.from_manifest(self.app.manifest)
        spec_auth = getattr(self.app.app_spec, "auth", None)
        if spec_auth is None:
            return manifest_declared if manifest_declared.issues_tokens else None
        issue = getattr(spec_auth, "issue_command", None)
        if spec_auth.scheme != "bearer" or issue is None:
            return None
        accounts = [str(a) for a in getattr(spec_auth, "accounts", None) or []] or list(manifest_declared.accounts)
        return AuthDeclaration(
            scheme="bearer",
            header=str(spec_auth.header),
            service=str(issue.service),
            argv=[str(a) for a in issue.argv],
            timeout_s=float(issue.timeout_s),
            accounts=accounts,
        )

    async def _issue_tokens(self, runtime_id: str) -> None:
        """Mint the synthetic accounts' tokens after every reset (the reset drops the token table).

        With a runner that issues tokens itself (``issue_actor_tokens``) the tokens never leave the
        runner: it keeps them in memory, injects them per ``actor`` and redacts them from receipts."""
        declared = self.auth_declaration()
        if declared is None:
            return
        issue_actor_tokens = getattr(self.runner, "issue_actor_tokens", None)
        if issue_actor_tokens is not None:
            try:
                await issue_actor_tokens(runtime_id, declared)
            except ValidationFailedError as exc:
                raise BackendUnavailableError(
                    "the app's synthetic token command failed in the sandbox",
                    details={
                        "exit_code": (exc.details or {}).get("exit_code"),
                        "remediation": "check auth.issue_command in bugclone.app.yaml",
                    },
                ) from None
            return
        await self._issue_tokens_by_plan(runtime_id, declared)

    async def _issue_tokens_by_plan(self, runtime_id: str, declared: Any) -> None:
        """Token issuance through a plan command, for runners without ``issue_actor_tokens``."""
        assert declared.service is not None
        header = str(declared.header)
        argv, service, timeout_s = list(declared.argv), str(declared.service), float(declared.timeout_s)
        plan = ExecutablePlan(
            plan_hash=content_hash({"issue": argv, "service": service}),
            oracle_id="discovery-issue-tokens",
            commands={
                TOKEN_COMMAND: ApprovedCommand(
                    command_id=TOKEN_COMMAND,
                    argv=argv,
                    service=service,
                    timeout_ms=int(timeout_s * 1000),
                    expects_json=True,
                )
            },
            actions=[CommandAction(command=TOKEN_COMMAND)],
        )
        receipt = await self.runner.execute_plan(
            runtime_id,
            plan,
            run_id=self.campaign_id,
            candidate_hash=None,
            limits=ExecutionLimits(timeout_ms=int(timeout_s * 1000) + 30_000, max_output_bytes=MAX_OUTPUT_BYTES),
        )
        observed = next((c for c in receipt.commands if c.command == TOKEN_COMMAND), None)
        tokens: Any = observed.json_body if observed is not None else None
        if tokens is None and observed is not None and observed.stdout_excerpt:
            try:
                tokens = json.loads(observed.stdout_excerpt)
            except ValueError:
                tokens = None
        if observed is None or observed.exit_code != 0 or not isinstance(tokens, Mapping):
            raise BackendUnavailableError(
                "the app's synthetic token command failed in the sandbox",
                details={
                    "exit_code": observed.exit_code if observed is not None else None,
                    "remediation": "check auth.issue_command in bugclone.app.yaml",
                },
            )
        wanted = set(declared.accounts)
        headers = {
            str(account): {header: f"Bearer {token}" if header.lower() == "authorization" else str(token)}
            for account, token in tokens.items()
            if isinstance(token, str) and token and (not wanted or account in wanted)
        }
        assert self._vault is not None
        self._vault.set(runtime_id, headers)

    async def run(self, plan: ExecutablePlan, *, label: str) -> ExecutionReceipt:
        runtime_id = self._require()
        if self._lease is not None and self._lease.expires_at - datetime.now(UTC) < timedelta(seconds=300):
            self._lease = LeaseToken(
                lease_id=self._lease.lease_id,
                holder=self.holder,
                expires_at=datetime.now(UTC) + timedelta(seconds=self.ttl_seconds),
            )
            await self.runner.renew_lease(runtime_id, self._lease)
        return await self.runner.execute_plan(
            runtime_id,
            plan,
            run_id=self.campaign_id,
            candidate_hash=label[:64],
            limits=ExecutionLimits(timeout_ms=self.step_timeout_ms, max_output_bytes=MAX_OUTPUT_BYTES),
        )

    async def close(self, reason: str) -> None:
        try:
            if self.runtime_id is not None:
                runtime_id, self.runtime_id = self.runtime_id, None
                if self._vault is not None:
                    self._vault.forget(runtime_id)
                await self.runner.cleanup(runtime_id, reason[:200])
        finally:
            for path in self.remove_on_close:
                shutil.rmtree(path, ignore_errors=True)
            self.remove_on_close.clear()
