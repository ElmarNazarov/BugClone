# SPDX-License-Identifier: Apache-2.0
"""Adapter contract kit: reusable conformance checks every adapter runs in its own test suite (FP-01).

Two suites, both returning a :class:`ContractReport` (call ``report.assert_passed()`` in a test):

* :func:`run_lifecycle_contract` — AdapterProtocol v1 lifecycle under the SDK driver: manifest schema
  and compatibility, permission denied, missing dependency, incompatible version, timeout,
  cancellation, retry, partial prepare (rollback + reversibility), typed error propagation
  (corrupt artifact / schema mismatch) and idempotent cleanup.
* :func:`run_app_adapter_contract` — the :class:`bugclone_domain.protocols.AppAdapter` operations:
  inspect returns a valid, deterministic AppSpec without secret literals and without touching the
  snapshot; health_spec / seed_plan; typed errors for a missing snapshot, a corrupt or mismatching
  ``bugclone.app.yaml`` and a snapshot path that escapes its root; prompt cancellation.

For pytest, subclass :class:`AppAdapterContractSuite` in a ``Test*`` class and provide the fixtures
``adapter``, ``contract_source`` and ``contract_fixture``.
"""

from __future__ import annotations

import asyncio
import hashlib
import json
import os
import time
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from pathlib import Path, PurePosixPath
from typing import Any

from bugclone_adapter_sdk.errors import AdapterLifecycleError
from bugclone_adapter_sdk.protocol import (
    AdapterContext,
    LifecycleAdapter,
    LifecycleOutcome,
    LifecycleStage,
    check_compatibility,
    parse_manifest,
    run_lifecycle,
)
from bugclone_adapter_sdk.secrets import is_secret_name, is_secret_value
from bugclone_domain.canonical import content_hash
from bugclone_domain.models.app import AppSpec, HealthSpec
from bugclone_domain.models.platform import AdapterManifest
from bugclone_domain.protocols import AppAdapter, ArtifactRef, SeedPlan, SourceRefInput

LIFECYCLE_REQ = ("FP-01", "FP-24")
APP_REQ = ("FR-10", "FP-01", "FP-02")


@dataclass
class ContractCheck:
    name: str
    passed: bool
    detail: str = ""
    requirement_ids: tuple[str, ...] = ()


@dataclass
class ContractReport:
    adapter: str
    suite: str
    checks: list[ContractCheck] = field(default_factory=list)

    @property
    def passed(self) -> bool:
        return bool(self.checks) and all(c.passed for c in self.checks)

    def failures(self) -> list[ContractCheck]:
        return [c for c in self.checks if not c.passed]

    def check(self, name: str) -> ContractCheck:
        for c in self.checks:
            if c.name == name:
                return c
        raise KeyError(name)

    def summary(self) -> str:
        lines = [f"{self.suite} contract for {self.adapter}: {sum(c.passed for c in self.checks)}/{len(self.checks)}"]
        lines += [f"  FAIL {c.name}: {c.detail}" for c in self.failures()]
        return "\n".join(lines)

    def assert_passed(self) -> None:
        if not self.passed:
            raise AssertionError(self.summary())


class _CheckRunner:
    def __init__(self, report: ContractReport, req: tuple[str, ...]) -> None:
        self.report = report
        self.req = req

    async def run(self, name: str, fn: Callable[[], Awaitable[str | None]]) -> None:
        try:
            detail = await fn()
        except AssertionError as exc:
            self.report.checks.append(ContractCheck(name, False, str(exc) or "assertion failed", self.req))
        except Exception as exc:
            self.report.checks.append(ContractCheck(name, False, f"unexpected {type(exc).__name__}: {exc}", self.req))
        else:
            self.report.checks.append(ContractCheck(name, True, detail or "", self.req))


# ------------------------------------------------------------------------------------------ probes
class _Probe:
    """Delegating wrapper that records lifecycle calls and can alter the manifest / inject faults."""

    def __init__(
        self,
        inner: LifecycleAdapter,
        *,
        manifest_update: dict[str, Any] | None = None,
        fail_prepare_after: bool = False,
    ) -> None:
        self.inner = inner
        self.manifest: AdapterManifest = (
            inner.manifest.model_copy(update=manifest_update) if manifest_update else inner.manifest
        )
        self.calls: list[str] = []
        self.fail_prepare_after = fail_prepare_after

    async def validate(self, context: AdapterContext) -> Any:
        self.calls.append("validate")
        return await self.inner.validate(context)

    async def prepare(self, context: AdapterContext) -> None:
        self.calls.append("prepare")
        await self.inner.prepare(context)
        if self.fail_prepare_after:
            raise AdapterLifecycleError("missing_dependency", "contract kit: injected failure after prepare")

    async def reset(self, context: AdapterContext) -> None:
        self.calls.append("reset")
        await self.inner.reset(context)

    async def collect(self, context: AdapterContext) -> dict[str, Any]:
        self.calls.append("collect")
        return await self.inner.collect(context)

    async def cleanup(self, context: AdapterContext) -> None:
        self.calls.append("cleanup")
        await self.inner.cleanup(context)


def _ctx(manifest: AdapterManifest) -> AdapterContext:
    return AdapterContext(
        run_id="contract-kit",
        granted_capabilities=frozenset(manifest.required_capabilities),
        host_features=frozenset(manifest.required_host) | {"contract-kit"},
    )


async def _ok_body(_: AdapterContext) -> str:
    return "ok"


# ------------------------------------------------------------------------------------------ lifecycle
async def run_lifecycle_contract(adapter: LifecycleAdapter, *, timeout_s: float = 0.25) -> ContractReport:
    """Run the AdapterProtocol v1 lifecycle conformance suite against ``adapter``."""
    manifest = adapter.manifest
    report = ContractReport(adapter=manifest.name, suite="lifecycle")
    r = _CheckRunner(report, LIFECYCLE_REQ)
    ctx = _ctx(manifest)

    async def manifest_schema() -> str:
        again = AdapterManifest.model_validate(manifest.model_dump(mode="json"))
        assert again == manifest, "manifest does not round-trip through its JSON form"
        return f"{manifest.kind}/{manifest.name} {manifest.version}"

    async def manifest_compatible() -> str:
        problems = check_compatibility(manifest)
        assert not problems, "; ".join(p.message for p in problems)
        return manifest.compatibility.get("bugclone", "")

    async def unknown_field_rejected() -> None:
        try:
            parse_manifest({**manifest.model_dump(mode="json"), "contract_kit_unknown": 1})
        except AdapterLifecycleError as exc:
            assert exc.lifecycle_code == "schema_mismatch", exc.lifecycle_code
            return
        raise AssertionError("manifest with an unknown field was accepted")

    async def expect_blocked(update: dict[str, Any], code: str) -> str:
        probe = _Probe(adapter, manifest_update=update)
        outcome = await run_lifecycle(probe, _ok_body, ctx, timeout_s=10)
        assert not outcome.ok and outcome.error is not None, "lifecycle was not blocked"
        assert outcome.error.code == code, f"expected {code}, got {outcome.error.code}"
        assert "prepare" not in probe.calls, "prepare ran although validation failed"
        return outcome.error.message

    async def permission_denied() -> str:
        return await expect_blocked(
            {"required_capabilities": [*manifest.required_capabilities, "contract-kit:not-granted"]},
            "permission_denied",
        )

    async def missing_dependency() -> str:
        return await expect_blocked(
            {"required_host": [*manifest.required_host, "contract-kit-missing-host"]}, "missing_dependency"
        )

    async def incompatible_version() -> str:
        return await expect_blocked(
            {"compatibility": {**manifest.compatibility, "bugclone": "<0.0.1"}}, "incompatible_version"
        )

    async def happy_path() -> str:
        probe = _Probe(adapter)
        outcome: LifecycleOutcome[str] = await run_lifecycle(probe, _ok_body, ctx, timeout_s=30)
        assert outcome.ok, f"lifecycle failed: {outcome.error}"
        assert outcome.value == "ok"
        expected = ["validate", "prepare", "reset", "run", "collect", "cleanup"]
        assert outcome.stage_names() == expected, f"stage order {outcome.stage_names()}"
        json.dumps(outcome.evidence)
        return " -> ".join(expected)

    async def timeout() -> str:
        probe = _Probe(adapter)

        async def slow(_: AdapterContext) -> str:
            await asyncio.sleep(timeout_s * 20)
            return "late"

        started = time.monotonic()
        outcome = await run_lifecycle(probe, slow, ctx, timeout_s=timeout_s)
        elapsed = time.monotonic() - started
        assert outcome.error is not None and outcome.error.code == "timeout", f"got {outcome.error}"
        assert probe.calls[-1] == "cleanup", "cleanup did not run after a timeout"
        assert elapsed < timeout_s * 10 + 5, f"timeout not enforced promptly ({elapsed:.2f}s)"
        return f"{elapsed:.2f}s"

    async def retry() -> str:
        probe = _Probe(adapter)
        attempts: list[int] = []

        async def flaky(c: AdapterContext) -> str:
            attempts.append(c.attempt)
            if c.attempt == 1:
                raise AdapterLifecycleError("timeout", "contract kit: transient failure")
            return "ok"

        outcome = await run_lifecycle(probe, flaky, ctx, timeout_s=30, retries=1)
        assert outcome.ok and outcome.attempts == 2, f"attempts={outcome.attempts} error={outcome.error}"
        assert probe.calls.count("reset") == 2, "reset must run before every attempt"
        return "recovered on attempt 2"

    async def no_retry_for_final_errors() -> str:
        probe = _Probe(adapter)
        calls: list[int] = []

        async def broken(_: AdapterContext) -> str:
            calls.append(1)
            raise AdapterLifecycleError("schema_mismatch", "contract kit: invalid input")

        outcome = await run_lifecycle(probe, broken, ctx, timeout_s=30, retries=3)
        assert outcome.error is not None and outcome.error.code == "schema_mismatch"
        assert len(calls) == 1, "non-retryable errors must not be retried"
        assert probe.calls[-1] == "cleanup"
        return "schema_mismatch not retried"

    async def corrupt_artifact_propagates() -> str:
        probe = _Probe(adapter)

        async def corrupt(_: AdapterContext) -> str:
            raise AdapterLifecycleError("corrupt_artifact", "contract kit: checksum mismatch")

        outcome = await run_lifecycle(probe, corrupt, ctx, timeout_s=30)
        assert outcome.error is not None and outcome.error.code == "corrupt_artifact"
        assert probe.calls[-1] == "cleanup"
        return "typed error preserved"

    async def cancellation() -> str:
        probe = _Probe(adapter)
        started = asyncio.Event()

        async def blocked(_: AdapterContext) -> str:
            started.set()
            await asyncio.Event().wait()
            return "never"

        task = asyncio.create_task(run_lifecycle(probe, blocked, ctx, timeout_s=60))
        await asyncio.wait_for(started.wait(), timeout=10)
        task.cancel()
        try:
            await asyncio.wait_for(task, timeout=30)
        except asyncio.CancelledError:
            assert "cleanup" in probe.calls, "cleanup did not run on cancellation"
            return "cancelled and cleaned up"
        raise AssertionError("cancellation was swallowed by the lifecycle")

    async def partial_prepare() -> str:
        probe = _Probe(adapter, fail_prepare_after=True)
        outcome = await run_lifecycle(probe, _ok_body, ctx, timeout_s=30)
        assert outcome.error is not None and outcome.error.code == "partial_prepare", f"got {outcome.error}"
        assert probe.calls[-1] == "cleanup", "partial prepare was not rolled back"
        again = await run_lifecycle(_Probe(adapter), _ok_body, ctx, timeout_s=30)
        assert again.ok, f"adapter unusable after a rolled-back prepare: {again.error}"
        return "rolled back; next lifecycle succeeds"

    async def idempotent_cleanup() -> str:
        await adapter.cleanup(ctx)
        await adapter.cleanup(ctx)
        return "cleanup twice without error"

    await r.run("manifest_schema", manifest_schema)
    await r.run("manifest_compatible", manifest_compatible)
    await r.run("unknown_manifest_field_rejected", unknown_field_rejected)
    await r.run("permission_denied", permission_denied)
    await r.run("missing_dependency", missing_dependency)
    await r.run("incompatible_version", incompatible_version)
    await r.run("happy_path", happy_path)
    await r.run("timeout", timeout)
    await r.run("retry", retry)
    await r.run("no_retry_for_final_errors", no_retry_for_final_errors)
    await r.run("corrupt_artifact_propagates", corrupt_artifact_propagates)
    await r.run("cancellation", cancellation)
    await r.run("partial_prepare", partial_prepare)
    await r.run("idempotent_cleanup", idempotent_cleanup)
    return report


# ------------------------------------------------------------------------------------------ app adapters
def snapshot_digest(root: Path) -> str:
    """Content + metadata digest of a directory tree (used to prove read-only inspection)."""
    h = hashlib.sha256()
    for dirpath, dirnames, filenames in os.walk(root):
        dirnames.sort()
        for name in sorted(filenames):
            path = Path(dirpath) / name
            rel = path.relative_to(root).as_posix()
            st = path.lstat()
            h.update(f"{rel}\0{st.st_size}\0{st.st_mtime_ns}\0".encode())
            if path.is_file() and not path.is_symlink():
                h.update(hashlib.sha256(path.read_bytes()).digest())
        h.update(f"dirs:{','.join(dirnames)}\n".encode())
    return h.hexdigest()


def _assert_relative(value: str | None, what: str) -> None:
    if value is None:
        return
    assert not value.startswith("/") and "\\" not in value, f"{what} is not relative: {value!r}"
    assert ".." not in PurePosixPath(value).parts, f"{what} leaves the snapshot: {value!r}"


async def _expect_error(coro: Awaitable[Any], codes: set[str]) -> str:
    try:
        await coro
    except AdapterLifecycleError as exc:
        assert exc.lifecycle_code in codes, f"expected one of {sorted(codes)}, got {exc.lifecycle_code}"
        return f"{exc.lifecycle_code}: {exc.message}"
    raise AssertionError(f"no error raised (expected {sorted(codes)})")


async def run_app_adapter_contract(
    adapter: AppAdapter,
    *,
    source: SourceRefInput,
    fixture: ArtifactRef,
    scratch_dir: Path,
    supports_app_manifest: bool = True,
    inspect_budget_s: float = 30.0,
    include_lifecycle: bool = True,
) -> ContractReport:
    """Run the AppAdapter conformance suite. ``scratch_dir`` must be an empty writable directory."""
    manifest = adapter.manifest
    report = ContractReport(adapter=manifest.name, suite="app")
    r = _CheckRunner(report, APP_REQ)
    snapshot_root = Path(source.snapshot_dir) / (source.subdir or "")
    state: dict[str, AppSpec] = {}

    async def protocol() -> str:
        assert isinstance(adapter, AppAdapter), "object does not implement bugclone_domain.protocols.AppAdapter"
        assert manifest.kind == "app", f"manifest kind is {manifest.kind!r}"
        return manifest.name

    async def inspect_valid() -> str:
        before = snapshot_digest(snapshot_root)
        started = time.monotonic()
        spec = await asyncio.wait_for(adapter.inspect(source), timeout=inspect_budget_s)
        elapsed = time.monotonic() - started
        assert isinstance(spec, AppSpec), f"inspect returned {type(spec).__name__}"
        AppSpec.model_validate(spec.model_dump(mode="json"))
        assert spec.adapter == manifest.name, f"AppSpec.adapter {spec.adapter!r} != {manifest.name!r}"
        assert spec.source.commit == source.commit, "source commit not propagated"
        assert spec.source.snapshot_sha256 == source.snapshot_sha256, "snapshot hash not propagated"
        assert snapshot_digest(snapshot_root) == before, "inspect modified the snapshot"
        state["spec"] = spec
        return f"{len(spec.services)} services in {elapsed:.2f}s"

    async def inspect_deterministic() -> str:
        first = state.get("spec") or await adapter.inspect(source)
        second = await adapter.inspect(source)
        assert content_hash(first) == content_hash(second), "inspect is not deterministic"
        return content_hash(second)

    async def no_secret_literals() -> str:
        spec = state.get("spec") or await adapter.inspect(source)
        for svc in spec.services:
            for key, value in svc.env.items():
                assert not is_secret_name(key), f"{svc.name}.env[{key}] is a secret-looking key"
                assert not is_secret_value(value), f"{svc.name}.env[{key}] has a secret-looking value"
        return "no secret literals"

    async def references_valid() -> str:
        spec = state.get("spec") or await adapter.inspect(source)
        names = {s.name for s in spec.services}
        for svc in spec.services:
            assert set(svc.depends_on) <= names, f"{svc.name} depends on unknown services"
            _assert_relative(svc.build_context_ref, f"{svc.name}.build_context_ref")
        for attr in ("database_service", "api_service", "ui_service"):
            value = getattr(spec, attr)
            assert value is None or value in names, f"{attr} {value!r} is not a service"
        _assert_relative(spec.schema_sql_path, "schema_sql_path")
        _assert_relative(spec.openapi_path, "openapi_path")
        return "references resolve"

    async def health_spec() -> str:
        spec = state.get("spec") or await adapter.inspect(source)
        health = await adapter.health_spec(spec)
        assert isinstance(health, HealthSpec), f"health_spec returned {type(health).__name__}"
        return f"{health.kind.value} {health.path if health.kind.value == 'http_ready' else ''}".strip()

    async def seed_plan() -> str:
        spec = state.get("spec") or await adapter.inspect(source)
        if spec.database_service is None:
            return await _expect_error(adapter.seed_plan(spec, fixture), {"unsupported"})
        plan = await adapter.seed_plan(spec, fixture)
        assert isinstance(plan, SeedPlan), f"seed_plan returned {type(plan).__name__}"
        assert plan.store == spec.database_service, f"seed store {plan.store!r} != {spec.database_service!r}"
        assert plan.statements_ref == fixture.artifact_id, "seed plan does not reference the fixture artifact"
        return f"{plan.store}:{plan.format}"

    async def missing_snapshot() -> str:
        missing = source.model_copy(update={"snapshot_dir": str(scratch_dir / "does-not-exist"), "subdir": None})
        return await _expect_error(adapter.inspect(missing), {"missing_dependency"})

    async def escaping_subdir() -> str:
        escaping = source.model_copy(update={"subdir": "../.."})
        return await _expect_error(adapter.inspect(escaping), {"permission_denied"})

    def manifest_dir(name: str, text: str) -> SourceRefInput:
        d = scratch_dir / name
        d.mkdir(parents=True, exist_ok=True)
        (d / "bugclone.app.yaml").write_text(text, encoding="utf-8", newline="\n")
        return SourceRefInput(source_id=f"contract-{name}", snapshot_dir=str(d))

    async def corrupt_manifest() -> str:
        src = manifest_dir("corrupt", "schema_version: bugclone.app-manifest.v1\nservices: [unclosed\n")
        return await _expect_error(adapter.inspect(src), {"corrupt_artifact"})

    async def mismatching_manifest() -> str:
        src = manifest_dir(
            "mismatch",
            "schema_version: bugclone.app-manifest.v1\nname: contract\nadapter: "
            + manifest.name
            + "\nservices:\n  - name: api\n    role: backend\n    image: example/api:1.0\n"
            + "contract_kit_unknown_field: true\n",
        )
        return await _expect_error(adapter.inspect(src), {"schema_mismatch"})

    async def secret_in_manifest_rejected() -> str:
        src = manifest_dir(
            "secret",
            "schema_version: bugclone.app-manifest.v1\nname: contract\nadapter: "
            + manifest.name
            + "\nservices:\n  - name: api\n    role: backend\n    image: example/api:1.0\n"
            + "    env:\n      DB_PASSWORD: contract-kit-not-a-real-secret\n",
        )
        return await _expect_error(adapter.inspect(src), {"schema_mismatch"})

    async def prompt_cancellation() -> str:
        task = asyncio.create_task(adapter.inspect(source))
        await asyncio.sleep(0)
        task.cancel()
        try:
            await asyncio.wait_for(task, timeout=inspect_budget_s)
        except asyncio.CancelledError:
            return "cancelled"
        return "completed before cancellation took effect"

    async def inspect_under_lifecycle() -> str:
        if not isinstance(adapter, LifecycleAdapter):
            raise AssertionError("app adapter does not implement the AdapterProtocol v1 lifecycle")

        async def body(_: AdapterContext) -> AppSpec:
            return await adapter.inspect(source)

        outcome = await run_lifecycle(
            adapter, body, _ctx(manifest), stage=LifecycleStage.INSPECT, timeout_s=inspect_budget_s
        )
        assert outcome.ok, f"inspect lifecycle failed: {outcome.error}"
        return " -> ".join(outcome.stage_names())

    await r.run("protocol", protocol)
    await r.run("inspect_valid_and_read_only", inspect_valid)
    await r.run("inspect_deterministic", inspect_deterministic)
    await r.run("no_secret_literals", no_secret_literals)
    await r.run("references_valid", references_valid)
    await r.run("health_spec", health_spec)
    await r.run("seed_plan", seed_plan)
    await r.run("missing_snapshot", missing_snapshot)
    await r.run("escaping_subdir_denied", escaping_subdir)
    if supports_app_manifest:
        await r.run("corrupt_manifest", corrupt_manifest)
        await r.run("mismatching_manifest", mismatching_manifest)
        await r.run("secret_in_manifest_rejected", secret_in_manifest_rejected)
    await r.run("prompt_cancellation", prompt_cancellation)
    await r.run("inspect_under_lifecycle", inspect_under_lifecycle)
    if include_lifecycle and isinstance(adapter, LifecycleAdapter):
        lifecycle = await run_lifecycle_contract(adapter)
        report.checks.extend(
            ContractCheck(f"lifecycle.{c.name}", c.passed, c.detail, c.requirement_ids) for c in lifecycle.checks
        )
    return report


class AppAdapterContractSuite:
    """pytest mixin. Subclass as ``class TestMyAdapterContract(AppAdapterContractSuite)`` and provide
    fixtures ``adapter`` (AppAdapter), ``contract_source`` (SourceRefInput) and ``contract_fixture``
    (ArtifactRef). pytest's ``tmp_path`` is used as scratch space."""

    supports_app_manifest = True

    async def test_app_adapter_contract(
        self, adapter: AppAdapter, contract_source: SourceRefInput, contract_fixture: ArtifactRef, tmp_path: Path
    ) -> None:
        report = await run_app_adapter_contract(
            adapter,
            source=contract_source,
            fixture=contract_fixture,
            scratch_dir=tmp_path,
            supports_app_manifest=self.supports_app_manifest,
        )
        report.assert_passed()
