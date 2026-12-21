# SPDX-License-Identifier: Apache-2.0
"""Error envelope mapping, retries with backoff and automatic idempotency keys."""

from __future__ import annotations

from typing import Any

import anyio
import anyio.lowlevel
import httpx
import pytest
import respx

from bugclone_domain.errors import (
    ApprovalRequiredError,
    BackendUnavailableError,
    NotFoundError,
    ValidationFailedError,
)
from bugclone_sdk import (
    NO_RETRY,
    ApprovalRequired,
    BudgetExhausted,
    BugCloneAPIError,
    BugCloneClient,
    Conflict,
    ConnectionFailed,
    Forbidden,
    IdempotencyConflict,
    InvalidResponse,
    NotFound,
    PolicyDenied,
    RateLimited,
    RetryPolicy,
    ServerError,
    ServerUnavailable,
    Unauthenticated,
    ValidationFailed,
    VersionConflict,
)

BASE = "http://127.0.0.1:7460"
API = BASE + "/api/v1"
SECRET = "bct_super_secret_token_value"


def envelope(code: str, message: str = "boom", **details: Any) -> dict[str, Any]:
    return {"error": {"code": code, "message": message, "request_id": "req-1", "details": details}}


@pytest.mark.req("FR-40", "FR-21")
@pytest.mark.parametrize(
    ("status", "code", "cls"),
    [
        (401, "UNAUTHENTICATED", Unauthenticated),
        (403, "FORBIDDEN", Forbidden),
        (403, "POLICY_DENIED", PolicyDenied),
        (404, "NOT_FOUND", NotFound),
        (409, "CONFLICT", Conflict),
        (409, "IDEMPOTENCY_CONFLICT", IdempotencyConflict),
        (409, "VERSION_CONFLICT", VersionConflict),
        (422, "VALIDATION_FAILED", ValidationFailed),
        (429, "BUDGET_EXHAUSTED", BudgetExhausted),
        (500, "INTERNAL", ServerError),
        (503, "BACKEND_UNAVAILABLE", ServerUnavailable),
    ],
)
async def test_error_envelope_maps_to_typed_exception(status: int, code: str, cls: type) -> None:
    with respx.mock:
        respx.get(f"{API}/cases/c1").mock(return_value=httpx.Response(status, json=envelope(code)))
        async with BugCloneClient(BASE, "t", retry=NO_RETRY) as c:
            with pytest.raises(cls) as info:
                await c.get_case("c1")
    err = info.value
    assert err.status_code == status
    assert err.request_id == "req-1"
    assert "boom" in str(err)


@pytest.mark.req("FR-40", "T-21")
async def test_approval_required_exposes_approval_id() -> None:
    with respx.mock:
        respx.post(f"{API}/runs/r1/capsules").mock(
            return_value=httpx.Response(403, json=envelope("APPROVAL_REQUIRED", "needs approval", approval_id="ap-7"))
        )
        async with BugCloneClient(BASE, "t") as c:
            with pytest.raises(ApprovalRequired) as info:
                await c.request_capsule("r1")
    assert info.value.approval_id == "ap-7"
    assert isinstance(info.value, ApprovalRequiredError)
    assert isinstance(info.value, Forbidden)


@pytest.mark.req("FR-40", "T-21")
async def test_approval_required_without_an_approval_id_carries_an_empty_string() -> None:
    """Regression for 5f2fcff: a missing approval id was ``None``, unlike the domain error's ``str`` type."""
    with respx.mock:
        respx.post(f"{API}/runs/r1/capsules").mock(
            return_value=httpx.Response(403, json=envelope("APPROVAL_REQUIRED", "needs approval"))
        )
        async with BugCloneClient(BASE, "t", retry=NO_RETRY) as c:
            with pytest.raises(ApprovalRequired) as info:
                await c.request_capsule("r1")
    assert info.value.approval_id == ""
    assert isinstance(info.value.approval_id, str)
    assert isinstance(ApprovalRequired("x", details={"approval_id": 42}).approval_id, str)


@pytest.mark.req("FR-40")
async def test_domain_error_families_are_catchable() -> None:
    with respx.mock:
        respx.get(f"{API}/cases/x").mock(return_value=httpx.Response(404, json=envelope("NOT_FOUND")))
        async with BugCloneClient(BASE, "t") as c:
            with pytest.raises(NotFoundError):
                await c.get_case("x")


@pytest.mark.req("FR-40", "NFR-25")
async def test_non_envelope_error_body_is_never_echoed() -> None:
    leak = "<html>internal stack trace with password=hunter2</html>"
    with respx.mock:
        respx.get(f"{API}/cases/x").mock(return_value=httpx.Response(502, text=leak))
        async with BugCloneClient(BASE, "t", retry=NO_RETRY) as c:
            with pytest.raises(ServerUnavailable) as info:
                await c.get_case("x")
    assert "hunter2" not in str(info.value)
    assert "502" in str(info.value)


@pytest.mark.req("FR-40")
async def test_unknown_error_code_falls_back_to_status_class() -> None:
    with respx.mock:
        respx.get(f"{API}/cases/x").mock(return_value=httpx.Response(404, json=envelope("SOMETHING_NEW")))
        async with BugCloneClient(BASE, "t") as c:
            with pytest.raises(NotFound) as info:
                await c.get_case("x")
    assert info.value.raw_code == "SOMETHING_NEW"


@pytest.mark.req("FR-40", "T-27")
async def test_schema_mismatch_raises_invalid_response(client: BugCloneClient) -> None:
    with respx.mock:
        respx.get(f"{API}/runs/r1").mock(return_value=httpx.Response(200, json={"id": "r1", "secret": SECRET}))
        with pytest.raises(InvalidResponse) as info:
            await client.get_run("r1")
    assert SECRET not in str(info.value)
    with respx.mock:
        respx.get(f"{API}/runs/r1").mock(return_value=httpx.Response(200, text="not json"))
        with pytest.raises(InvalidResponse):
            await client.get_run("r1")


@pytest.mark.req("FR-39", "NFR-03")
async def test_idempotent_get_is_retried_with_same_request_id(client: BugCloneClient, payloads: Any) -> None:
    with respx.mock:
        route = respx.get(f"{API}/runs/r1").mock(
            side_effect=[
                httpx.Response(503, json=envelope("BACKEND_UNAVAILABLE")),
                httpx.ConnectError("refused"),
                httpx.ReadTimeout("slow"),
                httpx.Response(200, json=payloads.run),
            ]
        )
        run = await client.get_run("r1")
    assert run.id == "r1"
    assert route.call_count == 4
    assert len({call.request.headers["X-Request-ID"] for call in route.calls}) == 1


@pytest.mark.req("FR-39")
async def test_retries_are_bounded(payloads: Any) -> None:
    policy = RetryPolicy(max_retries=2, backoff_base=0.0, jitter=False)
    with respx.mock:
        route = respx.get(f"{API}/runs/r1").mock(return_value=httpx.Response(502, json=envelope("INTERNAL")))
        async with BugCloneClient(BASE, "t", retry=policy) as c:
            with pytest.raises(ServerError):
                await c.get_run("r1")
    assert route.call_count == 3


@pytest.mark.req("FR-39", "NFR-15", "T-20")
async def test_mutation_retries_reuse_the_same_idempotency_key(client: BugCloneClient, payloads: Any) -> None:
    with respx.mock:
        route = respx.post(f"{API}/cases/c1/runs").mock(
            side_effect=[httpx.ReadTimeout("lost response"), httpx.Response(202, json=payloads.run)]
        )
        await client.start_run("c1")
    keys = {call.request.headers["Idempotency-Key"] for call in route.calls}
    bodies = {httpx.Response(200, content=call.request.content).json()["idempotency_key"] for call in route.calls}
    assert route.call_count == 2
    assert len(keys) == 1
    assert keys == bodies


@pytest.mark.req("NFR-15", "T-20")
async def test_distinct_calls_get_distinct_idempotency_keys(client: BugCloneClient, payloads: Any) -> None:
    with respx.mock:
        route = respx.post(f"{API}/runs/r1/cancel").mock(return_value=httpx.Response(200, json=payloads.run))
        await client.cancel_run("r1")
        await client.cancel_run("r1")
    keys = [call.request.headers["Idempotency-Key"] for call in route.calls]
    assert len(set(keys)) == 2


@pytest.mark.req("NFR-15")
async def test_explicit_idempotency_key_wins(client: BugCloneClient, payloads: Any) -> None:
    with respx.mock:
        route = respx.post(f"{API}/projects").mock(return_value=httpx.Response(201, json=payloads.project))
        await client.create_project(name="demo", idempotency_key="my-key")
    assert route.calls.last.request.headers["Idempotency-Key"] == "my-key"


@pytest.mark.req("FR-39", "T-20")
async def test_non_idempotent_ambiguous_failure_is_not_retried(payloads: Any) -> None:
    with respx.mock:
        route = respx.post(f"{API}/integrations/github/webhooks").mock(side_effect=httpx.ReadTimeout("lost"))
        async with BugCloneClient(BASE, "t", retry=RetryPolicy(backoff_base=0, jitter=False)) as c:
            with pytest.raises(ConnectionFailed):
                await c.deliver_webhook("github", b"{}", headers={})
    assert route.call_count == 1


@pytest.mark.req("FR-39")
async def test_rate_limit_honours_retry_after(monkeypatch: pytest.MonkeyPatch, payloads: Any) -> None:
    slept: list[float] = []

    async def fake_sleep(seconds: float) -> None:
        slept.append(seconds)
        await anyio.lowlevel.checkpoint()

    monkeypatch.setattr("bugclone_sdk._http._sleep", fake_sleep)
    with respx.mock:
        respx.get(f"{API}/runs/r1").mock(
            side_effect=[
                httpx.Response(429, json=envelope("RATE_LIMITED"), headers={"Retry-After": "2"}),
                httpx.Response(200, json=payloads.run),
            ]
        )
        async with BugCloneClient(BASE, "t") as c:
            await c.get_run("r1")
    assert slept == [2.0]


@pytest.mark.req("FR-39")
async def test_rate_limited_error_carries_retry_after() -> None:
    with respx.mock:
        respx.get(f"{API}/runs/r1").mock(
            return_value=httpx.Response(429, json=envelope("RATE_LIMITED"), headers={"Retry-After": "7"})
        )
        async with BugCloneClient(BASE, "t", retry=NO_RETRY) as c:
            with pytest.raises(RateLimited) as info:
                await c.get_run("r1")
    assert info.value.retry_after == 7.0


@pytest.mark.req("FR-39")
def test_backoff_is_exponential_and_capped() -> None:
    policy = RetryPolicy(backoff_base=0.5, backoff_max=3.0, jitter=False)
    assert [policy.delay(i) for i in range(4)] == [0.5, 1.0, 2.0, 3.0]
    jittered = RetryPolicy(backoff_base=1.0, backoff_max=8.0)
    assert all(0.5 <= jittered.delay(0) <= 1.0 for _ in range(50))


@pytest.mark.req("FR-40", "NFR-25")
async def test_connection_refused_becomes_backend_unavailable() -> None:
    with respx.mock:
        respx.get(f"{API}/runs/r1").mock(side_effect=httpx.ConnectError("refused"))
        async with BugCloneClient(BASE, "t", retry=NO_RETRY) as c:
            with pytest.raises(BackendUnavailableError) as info:
                await c.get_run("r1")
    assert isinstance(info.value, ConnectionFailed)


@pytest.mark.req("T-01", "NFR-25")
async def test_identifiers_cannot_alter_the_route(client: BugCloneClient, payloads: Any) -> None:
    with respx.mock:
        route = respx.get(url__regex=r".*/api/v1/cases/.*").mock(return_value=httpx.Response(200, json=payloads.case))
        await client.get_case("../projects/p2")
    assert route.calls.last.request.url.raw_path == b"/api/v1/cases/..%2Fprojects%2Fp2"
    with pytest.raises(ValidationFailedError):
        await client.get_case("")


@pytest.mark.req("NFR-25", "FR-47")
async def test_token_is_never_in_repr_or_errors() -> None:
    client = BugCloneClient(BASE, SECRET)
    assert SECRET not in repr(client)
    with respx.mock:
        respx.get(f"{API}/me").mock(return_value=httpx.Response(401, json=envelope("UNAUTHENTICATED", "bad token")))
        with pytest.raises(BugCloneAPIError) as info:
            await client.me()
    assert SECRET not in str(info.value)
    assert SECRET not in repr(info.value)
    await client.aclose()


@pytest.mark.req("FR-14")
async def test_readyz_returns_not_ready_instead_of_raising(client: BugCloneClient) -> None:
    with respx.mock:
        respx.get(f"{BASE}/readyz").mock(
            return_value=httpx.Response(503, json={"ready": False, "dependencies": {"db": False}})
        )
        ready = await client.readyz()
    assert ready.ready is False
    assert ready.dependencies == {"db": False}
