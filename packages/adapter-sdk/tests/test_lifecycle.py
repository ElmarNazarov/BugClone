# SPDX-License-Identifier: Apache-2.0
from __future__ import annotations

import asyncio
from typing import Any

import pytest

from bugclone_adapter_sdk import (
    AdapterBase,
    AdapterContext,
    AdapterLifecycleError,
    LifecycleAdapter,
    check_compatibility,
    manifest_capability_reports,
    parse_manifest,
    run_lifecycle,
)
from bugclone_adapter_sdk.contract_kit import run_lifecycle_contract
from bugclone_domain.enums import SupportLevel
from bugclone_domain.models.platform import AdapterManifest


class ResourceAdapter(AdapterBase):
    """A lifecycle adapter that owns a fake external resource (to observe prepare/cleanup)."""

    def __init__(self, **manifest: Any) -> None:
        self.manifest = AdapterManifest(kind="dependency", name="fake-resource", version="1.0.0", **manifest)
        self.resources: set[str] = set()
        self.log: list[str] = []

    async def prepare(self, context: AdapterContext) -> None:
        self.log.append("prepare")
        self.resources.add(f"res-{context.run_id}")

    async def reset(self, context: AdapterContext) -> None:
        self.log.append("reset")

    async def collect(self, context: AdapterContext) -> dict[str, Any]:
        return {"resources": sorted(self.resources), "api_token": "should-be-redacted", "note": "ok"}

    async def cleanup(self, context: AdapterContext) -> None:
        self.log.append("cleanup")
        self.resources.clear()


class LeakyAdapter(ResourceAdapter):
    """Violates the protocol: cleanup is not idempotent and prepare is not reversible."""

    async def cleanup(self, context: AdapterContext) -> None:
        if not self.resources:
            raise AdapterLifecycleError("partial_prepare", "nothing to clean (non-idempotent cleanup)")
        self.resources.clear()


def ctx(**kw: Any) -> AdapterContext:
    kw.setdefault("host_features", frozenset({"linux"}))
    return AdapterContext(run_id="r1", **kw)


async def ok_body(_: AdapterContext) -> int:
    return 42


@pytest.mark.req("FP-01", "FT-01", "FR-49")
async def test_happy_lifecycle_runs_all_stages_and_redacts_evidence() -> None:
    adapter = ResourceAdapter()
    assert isinstance(adapter, LifecycleAdapter)
    outcome = await run_lifecycle(adapter, ok_body, ctx())
    assert outcome.ok and outcome.value == 42
    assert outcome.stage_names() == ["validate", "prepare", "reset", "run", "collect", "cleanup"]
    assert outcome.evidence["api_token"] == "[REDACTED]"
    assert outcome.evidence["resources"] == ["res-r1"]
    assert adapter.resources == set()


@pytest.mark.req("FT-01", "FP-01", "FR-49")
async def test_wrong_version_is_blocked_before_prepare() -> None:
    adapter = ResourceAdapter(compatibility={"bugclone": ">=5,<6"})
    outcome = await run_lifecycle(adapter, ok_body, ctx())
    assert not outcome.ok and outcome.error is not None
    assert outcome.error.code == "incompatible_version"
    assert adapter.log == []
    reports = manifest_capability_reports(adapter.manifest, ctx())
    assert reports[0].level == SupportLevel.BLOCKED


@pytest.mark.req("FP-01")
async def test_invalid_specifier_is_schema_mismatch() -> None:
    problems = check_compatibility(AdapterManifest(kind="app", name="x", version="1", compatibility={"bugclone": "~~"}))
    assert [p.code for p in problems] == ["schema_mismatch"]


@pytest.mark.req("FP-01", "FT-18")
async def test_capabilities_and_host_requirements_are_enforced() -> None:
    adapter = ResourceAdapter(required_capabilities=["network:sandbox"], required_host=["docker"])
    denied = await run_lifecycle(adapter, ok_body, ctx(host_features=frozenset({"docker"})))
    assert denied.error is not None and denied.error.code == "permission_denied"
    missing = await run_lifecycle(adapter, ok_body, ctx(granted_capabilities=frozenset({"network:sandbox"})))
    assert missing.error is not None and missing.error.code == "missing_dependency"
    allowed = await run_lifecycle(
        adapter,
        ok_body,
        ctx(granted_capabilities=frozenset({"network:sandbox"}), host_features=frozenset({"docker"})),
    )
    assert allowed.ok
    assert adapter.log.count("prepare") == 1


@pytest.mark.req("FT-01", "T-22")
async def test_cancellation_cleans_up_and_propagates() -> None:
    adapter = ResourceAdapter()
    entered = asyncio.Event()

    async def blocked(_: AdapterContext) -> int:
        entered.set()
        await asyncio.sleep(3600)
        return 0

    task = asyncio.create_task(run_lifecycle(adapter, blocked, ctx()))
    await entered.wait()
    assert adapter.resources
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    assert adapter.resources == set()
    assert adapter.log[-1] == "cleanup"


@pytest.mark.req("FT-01", "FP-01")
async def test_partial_prepare_is_rolled_back() -> None:
    class Failing(ResourceAdapter):
        async def prepare(self, context: AdapterContext) -> None:
            await super().prepare(context)
            raise AdapterLifecycleError("missing_dependency", "second resource unavailable")

    adapter = Failing()
    outcome = await run_lifecycle(adapter, ok_body, ctx())
    assert outcome.error is not None and outcome.error.code == "partial_prepare"
    assert "missing_dependency" in outcome.error.message
    assert adapter.resources == set()


@pytest.mark.req("FP-01", "T-27")
async def test_timeout_retry_with_reset_between_attempts() -> None:
    adapter = ResourceAdapter()
    calls: list[int] = []

    async def slow_then_fast(c: AdapterContext) -> str:
        calls.append(c.attempt)
        if c.attempt == 1:
            await asyncio.sleep(5)
        return "done"

    outcome = await run_lifecycle(adapter, slow_then_fast, ctx(), timeout_s=0.1, retries=2)
    assert outcome.ok and outcome.value == "done" and outcome.attempts == 2
    assert adapter.log.count("reset") == 2
    exhausted = await run_lifecycle(adapter, slow_then_fast, ctx(), timeout_s=0.1, retries=0)
    assert exhausted.error is not None and exhausted.error.code == "timeout" and exhausted.value is None


@pytest.mark.req("FP-01")
async def test_untyped_exceptions_propagate_after_cleanup() -> None:
    adapter = ResourceAdapter()

    async def buggy(_: AdapterContext) -> int:
        raise RuntimeError("adapter bug")

    with pytest.raises(RuntimeError):
        await run_lifecycle(adapter, buggy, ctx())
    assert adapter.resources == set()


@pytest.mark.req("FP-01")
def test_lifecycle_error_codes_map_to_error_envelope() -> None:
    err = AdapterLifecycleError("corrupt_artifact", "digest mismatch", remediation="reinstall", stage="prepare")
    env = err.envelope()
    assert env.error.code.value == "INTEGRITY_ERROR"
    assert env.error.details["lifecycle_code"] == "corrupt_artifact"
    assert err.error.remediation == "reinstall"
    with pytest.raises(ValueError):
        AdapterLifecycleError("exploded", "nope")


@pytest.mark.req("FP-01")
def test_parse_manifest_rejects_unknown_fields() -> None:
    with pytest.raises(AdapterLifecycleError) as info:
        parse_manifest({"kind": "app", "name": "x", "version": "1", "surprise": True})
    assert info.value.lifecycle_code == "schema_mismatch"


@pytest.mark.req("FP-01", "FT-01")
async def test_contract_kit_passes_for_conforming_adapter() -> None:
    report = await run_lifecycle_contract(ResourceAdapter(required_capabilities=["x"], required_host=["docker"]))
    report.assert_passed()
    assert {c.name for c in report.checks} >= {
        "permission_denied",
        "timeout",
        "cancellation",
        "retry",
        "partial_prepare",
        "missing_dependency",
        "corrupt_artifact_propagates",
        "idempotent_cleanup",
    }


@pytest.mark.req("FP-01", "FT-01")
async def test_contract_kit_detects_non_idempotent_cleanup() -> None:
    report = await run_lifecycle_contract(LeakyAdapter())
    assert not report.passed
    assert not report.check("idempotent_cleanup").passed
    with pytest.raises(AssertionError, match="idempotent_cleanup"):
        report.assert_passed()
