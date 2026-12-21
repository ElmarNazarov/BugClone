# SPDX-License-Identifier: Apache-2.0
from __future__ import annotations

import random

import httpx
import pytest
import respx

from bugclone_integrations.errors import (
    IntegrationAuthError,
    IntegrationError,
    IntegrationNotFoundError,
    IntegrationScopeError,
    IntegrationUnavailableError,
    IntegrationValidationError,
    RateLimitedError,
)
from bugclone_integrations.http import ProviderHttp, RetryPolicy, parse_retry_after, rate_limit_delay

BASE = "https://api.example.test"


def _http(sleep, *, max_attempts: int = 3, max_retry_after_s: float = 60, clock=None) -> ProviderHttp:
    return ProviderHttp(
        provider="github",
        base_url=BASE,
        headers={"Authorization": "Bearer test-credential"},
        retry=RetryPolicy(max_attempts=max_attempts, base_delay_s=0.01, max_retry_after_s=max_retry_after_s),
        sleep=sleep,
        clock=clock or (lambda: 1_000.0),
        rng=random.Random(7),
    )


@pytest.mark.req("FP-21", "NFR-26")
def test_parse_retry_after_seconds_and_http_date() -> None:
    assert parse_retry_after("12", now=0) == 12
    assert parse_retry_after("Wed, 21 Oct 2015 07:28:00 GMT", now=1445412470.0) == pytest.approx(10.0)
    assert parse_retry_after("garbage", now=0) is None
    assert parse_retry_after(None, now=0) is None


@pytest.mark.req("FP-21", "NFR-26")
@pytest.mark.parametrize(
    ("headers", "expected"),
    [
        ({"retry-after": "5"}, 5.0),
        ({"x-ratelimit-remaining": "0", "x-ratelimit-reset": "1030"}, 30.0),
        ({"ratelimit-remaining": "0", "ratelimit-reset": "1010"}, 10.0),
        ({"x-ratelimit-requests-remaining": "0", "x-ratelimit-requests-reset": "1020000"}, 20.0),
        ({"x-sentry-rate-limit-remaining": "0", "x-sentry-rate-limit-reset": "1007"}, 7.0),
        ({}, None),
    ],
)
def test_rate_limit_delay_understands_provider_headers(headers: dict[str, str], expected: float | None) -> None:
    delay = rate_limit_delay(httpx.Headers(headers), now=1_000.0)
    if expected is None:
        assert delay is None
    else:
        assert delay == pytest.approx(expected, abs=1.0)


@pytest.mark.req("FP-21", "NFR-26", "T-27")
async def test_retries_rate_limit_then_succeeds(fake_sleep, sleeps) -> None:
    async with respx.mock(base_url=BASE) as mock:
        route = mock.get("/thing").mock(
            side_effect=[
                httpx.Response(429, headers={"retry-after": "2"}),
                httpx.Response(200, json={"ok": True}),
            ]
        )
        async with _http(fake_sleep) as http:
            assert await http.json("GET", "/thing", operation="get_thing") == {"ok": True}
    assert route.call_count == 2
    assert sleeps == [2.0]


@pytest.mark.req("FP-21", "NFR-26")
async def test_github_secondary_rate_limit_403_is_retried(fake_sleep, sleeps) -> None:
    async with respx.mock(base_url=BASE) as mock:
        mock.get("/thing").mock(
            side_effect=[
                httpx.Response(403, headers={"x-ratelimit-remaining": "0", "x-ratelimit-reset": "1003"}),
                httpx.Response(200, json=[]),
            ]
        )
        async with _http(fake_sleep) as http:
            assert await http.json("GET", "/thing", operation="get_thing") == []
    assert sleeps and sleeps[0] == pytest.approx(3.0, abs=1.0)


@pytest.mark.req("FP-21", "NFR-26")
async def test_rate_limit_longer_than_budget_raises_typed_error(fake_sleep, sleeps) -> None:
    async with respx.mock(base_url=BASE) as mock:
        mock.get("/thing").mock(return_value=httpx.Response(429, headers={"retry-after": "3600"}))
        async with _http(fake_sleep, max_retry_after_s=60) as http:
            with pytest.raises(RateLimitedError) as info:
                await http.json("GET", "/thing", operation="get_thing")
    assert info.value.retry_after_s == pytest.approx(3600)
    assert sleeps == []


@pytest.mark.req("FP-21", "NFR-26", "T-27")
async def test_transient_5xx_retried_only_for_idempotent_requests(fake_sleep, sleeps) -> None:
    async with respx.mock(base_url=BASE) as mock:
        get_route = mock.get("/thing").mock(side_effect=[httpx.Response(503), httpx.Response(200, json={})])
        post_route = mock.post("/thing").mock(return_value=httpx.Response(503))
        async with _http(fake_sleep) as http:
            assert await http.json("GET", "/thing", operation="get_thing") == {}
            with pytest.raises(IntegrationUnavailableError):
                await http.json("POST", "/thing", operation="create_thing", json={})
    assert get_route.call_count == 2
    assert post_route.call_count == 1


@pytest.mark.req("FP-21", "T-27")
async def test_connect_errors_exhaust_into_unavailable(fake_sleep, sleeps) -> None:
    async with respx.mock(base_url=BASE) as mock:
        route = mock.get("/thing").mock(side_effect=httpx.ConnectError("boom"))
        async with _http(fake_sleep, max_attempts=3) as http:
            with pytest.raises(IntegrationUnavailableError) as info:
                await http.json("GET", "/thing", operation="get_thing")
    assert route.call_count == 3
    assert len(sleeps) == 2
    assert info.value.details.get("remediation")


@pytest.mark.req("FP-21", "FT-17", "TH-13")
@pytest.mark.parametrize(
    ("status", "error"),
    [
        (401, IntegrationAuthError),
        (403, IntegrationScopeError),
        (404, IntegrationNotFoundError),
        (422, IntegrationValidationError),
    ],
)
async def test_status_mapping_never_includes_response_body(fake_sleep, status: int, error: type) -> None:
    async with respx.mock(base_url=BASE) as mock:
        mock.get("/thing").mock(return_value=httpx.Response(status, json={"message": "LEAKY-BODY-CONTENT"}))
        async with _http(fake_sleep) as http:
            with pytest.raises(error) as info:
                await http.json("GET", "/thing", operation="get_thing")
    assert "LEAKY-BODY-CONTENT" not in str(info.value)
    assert "LEAKY-BODY-CONTENT" not in repr(info.value.details)
    assert info.value.details["status_code"] == status


@pytest.mark.req("FP-21", "TH-04")
async def test_redirects_are_not_followed_and_env_proxies_ignored(fake_sleep, monkeypatch) -> None:
    monkeypatch.setenv("HTTPS_PROXY", "http://proxy.invalid:3128")
    async with respx.mock(base_url=BASE) as mock:
        mock.get("/thing").mock(return_value=httpx.Response(302, headers={"location": "https://evil.test/"}))
        async with _http(fake_sleep) as http:
            assert http.client.follow_redirects is False
            with pytest.raises(IntegrationError) as info:
                await http.json("GET", "/thing", operation="get_thing")
    assert info.value.details["status_code"] == 302
    assert "evil.test" not in str(info.value)


@pytest.mark.req("FP-21", "TH-04")
async def test_pagination_follows_same_origin_links_only(fake_sleep) -> None:
    async with respx.mock(base_url=BASE) as mock:
        mock.get("/items", params={"page": "2"}).mock(
            return_value=httpx.Response(200, json=[3], headers={"link": '<https://evil.test/items?page=3>; rel="next"'})
        )
        mock.get("/items").mock(
            return_value=httpx.Response(200, json=[1, 2], headers={"link": f'<{BASE}/items?page=2>; rel="next"'})
        )
        async with _http(fake_sleep) as http:
            items = await http.paginate("/items", operation="list_items")
    assert items == [1, 2, 3]


@pytest.mark.req("FP-21")
async def test_user_agent_identifies_bugclone(fake_sleep) -> None:
    async with respx.mock(base_url=BASE) as mock:
        route = mock.get("/thing").mock(return_value=httpx.Response(200, json={}))
        async with _http(fake_sleep) as http:
            await http.json("GET", "/thing", operation="get_thing")
    assert route.calls.last.request.headers["user-agent"].startswith("bugclone-integrations/")
