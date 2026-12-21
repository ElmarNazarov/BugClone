# SPDX-License-Identifier: Apache-2.0
from __future__ import annotations

import asyncio
import json
import time

import httpx
import pytest
from pydantic import ValidationError

from bugclone_dependencies.http_stub import ADMIN_TOKEN_HEADER, RecordConfig, StubServer, load_stubset
from bugclone_dependencies.stubs import StubRule, StubSet
from bugclone_domain.errors import PolicyDeniedError
from bugclone_domain.models.platform import HttpStubRule

TOKEN = "admin-test-token"


def payment_stubs() -> StubSet:
    """A stateful payment provider: create charge -> pending -> succeeded, plus a rate-limited refund."""
    return StubSet.model_validate(
        {
            "dependency_id": "payments",
            "clock": {"mode": "frozen", "frozen_at": "2025-03-01T10:00:00Z"},
            "seed": 7,
            "rules": [
                {
                    "rule_id": "create-charge",
                    "method": "POST",
                    "path": "/v1/charges",
                    "headers": {"idempotency-key": {"exists": True}},
                    "body_matcher": {"$.amount": {"gt": 0}, "$.currency": "EUR"},
                    "state_out": "charged",
                    "response_status": 201,
                    "response_body": {
                        "id": "ch_{{seq}}",
                        "amount": "{{request.body.amount}}",
                        "created": "{{now}}",
                        "status": "pending",
                    },
                    "template": True,
                },
                {
                    "rule_id": "get-charge",
                    "method": "GET",
                    "path": "/v1/charges/{charge_id}",
                    "state_in": "charged",
                    "responses": [
                        {"body": {"id": "{{request.path_params.charge_id}}", "status": "pending"}},
                        {"body": {"id": "{{request.path_params.charge_id}}", "status": "succeeded"}},
                    ],
                    "template": True,
                },
                {
                    "rule_id": "refund-rate-limited",
                    "method": "POST",
                    "path": "/v1/refunds",
                    "fault": "rate_limit",
                    "retry_after_s": 3,
                    "times": 1,
                    "priority": 10,
                },
                {"rule_id": "refund-ok", "method": "POST", "path": "/v1/refunds", "response_body": {"status": "ok"}},
                {
                    "rule_id": "search",
                    "method": "GET",
                    "path": "/v1/search",
                    "query": {"q": {"matches": "[a-z]+"}, "limit": "10"},
                    "response_body": {"results": []},
                },
            ],
        }
    )


@pytest.mark.req("FP-10", "FT-08", "FR-15")
async def test_stateful_payment_scenario_and_sequences() -> None:
    async with StubServer(payment_stubs(), admin_token=TOKEN) as srv, httpx.AsyncClient(base_url=srv.url) as c:
        # Before the charge exists the state precondition blocks the GET rule.
        r = await c.get("/v1/charges/ch_1")
        assert r.status_code == 404
        assert r.json()["error"]["code"] == "STUB_NO_MATCH"
        assert r.headers["x-bugclone-stub"] == "no-match"

        r = await c.post("/v1/charges", json={"amount": 30, "currency": "EUR"}, headers={"Idempotency-Key": "k1"})
        assert r.status_code == 201
        body = r.json()
        assert body == {"id": "ch_2", "amount": 30, "created": "2025-03-01T10:00:00Z", "status": "pending"}
        assert r.headers["x-bugclone-stub-rule"] == "create-charge"
        assert r.headers["date"] == "Sat, 01 Mar 2025 10:00:00 GMT"

        statuses = [(await c.get("/v1/charges/ch_2")).json()["status"] for _ in range(3)]
        assert statuses == ["pending", "succeeded", "succeeded"]

        state = (await c.get("/__bugclone/state", headers={ADMIN_TOKEN_HEADER: TOKEN})).json()
        assert state["states"]["default"] == "charged"
        assert state["hits"]["get-charge"] == 3
        assert state["clock_mode"] == "frozen"


@pytest.mark.req("FP-10", "FT-08")
async def test_matchers_reject_wrong_body_query_and_missing_header() -> None:
    async with StubServer(payment_stubs(), admin_token=TOKEN) as srv, httpx.AsyncClient(base_url=srv.url) as c:
        assert (await c.post("/v1/charges", json={"amount": 30, "currency": "EUR"})).status_code == 404
        assert (
            await c.post("/v1/charges", json={"amount": 0, "currency": "EUR"}, headers={"Idempotency-Key": "k"})
        ).status_code == 404
        assert (await c.get("/v1/search", params={"q": "abc", "limit": "10"})).status_code == 200
        assert (await c.get("/v1/search", params={"q": "ABC", "limit": "10"})).status_code == 404
        assert (await c.get("/v1/search", params={"q": "abc"})).status_code == 404
        mism = (await c.get("/__bugclone/mismatches", headers={ADMIN_TOKEN_HEADER: TOKEN})).json()["mismatches"]
        assert len(mism) == 4
        first = mism[0]["closest"][0]
        assert first == {"rule_id": "create-charge", "failed": ["header:idempotency-key"]}
        assert mism[1]["closest"][0]["failed"] == ["body:$.amount"]
        # Diagnostics carry criteria names only, never request values.
        assert "30" not in json.dumps(mism)


@pytest.mark.req("FP-10", "FT-08", "T-06", "FR-15")
async def test_unknown_endpoint_denied_and_journaled_as_mismatch() -> None:
    async with StubServer(payment_stubs(), admin_token=TOKEN) as srv, httpx.AsyncClient(base_url=srv.url) as c:
        r = await c.delete("/v1/accounts/1")
        assert r.status_code == 404
        assert r.json()["error"]["code"] == "STUB_NO_MATCH"
        journal = (await c.get("/__bugclone/journal", headers={ADMIN_TOKEN_HEADER: TOKEN})).json()["entries"]
        assert journal[-1]["matched"] is False and journal[-1]["path"] == "/v1/accounts/1"
        assert srv.engine.unused_rules() == [r.rule_id for r in payment_stubs().rules]


@pytest.mark.req("FP-10", "FP-14")
async def test_faults_rate_limit_error_reset_and_timeout() -> None:
    stubs = StubSet.model_validate(
        {
            "rules": [
                {"rule_id": "err", "method": "GET", "path": "/err", "fault": "error"},
                {"rule_id": "err418", "method": "GET", "path": "/teapot", "fault": "error", "response_status": 418},
                {"rule_id": "reset", "method": "GET", "path": "/reset", "fault": "reset"},
                {
                    "rule_id": "timeout",
                    "method": "GET",
                    "path": "/timeout",
                    "fault": "timeout",
                    "timeout_hold_ms": 2000,
                },
                {"rule_id": "slow", "method": "GET", "path": "/slow", "delay_ms": 300, "response_body": {"ok": True}},
            ]
        }
    )
    async with StubServer(stubs) as srv, httpx.AsyncClient(base_url=srv.url, timeout=5) as c:
        r = await c.get("/err")
        assert r.status_code == 500 and r.json()["error"]["code"] == "STUB_ERROR"
        assert (await c.get("/teapot")).status_code == 418
        with pytest.raises(httpx.HTTPError):
            await c.get("/reset")
        with pytest.raises(httpx.ReadTimeout):
            await c.get("/timeout", timeout=0.5)
        t0 = time.monotonic()
        assert (await c.get("/slow")).json() == {"ok": True}
        assert time.monotonic() - t0 >= 0.28


@pytest.mark.req("FP-10")
async def test_rate_limit_then_success_with_times_and_priority() -> None:
    async with StubServer(payment_stubs()) as srv, httpx.AsyncClient(base_url=srv.url) as c:
        r1 = await c.post("/v1/refunds", json={})
        assert r1.status_code == 429 and r1.headers["retry-after"] == "3"
        r2 = await c.post("/v1/refunds", json={})
        assert r2.status_code == 200 and r2.json() == {"status": "ok"}


@pytest.mark.req("FP-10")
async def test_jitter_is_deterministic_for_same_seed() -> None:
    from bugclone_dependencies._httpserver import HttpRequest
    from bugclone_dependencies.stubs import StubEngine

    stubs = StubSet.model_validate(
        {"seed": 3, "rules": [{"rule_id": "j", "method": "GET", "path": "/j", "jitter_ms": 500}]}
    )
    req = HttpRequest(method="GET", target="/j", path="/j", query=[], headers=[], body=b"")
    a = [(await StubEngine(stubs).decide(req)).delay_ms for _ in range(1)]
    e1, e2 = StubEngine(stubs), StubEngine(stubs)
    d1 = [(await e1.decide(req)).delay_ms for _ in range(5)]
    d2 = [(await e2.decide(req)).delay_ms for _ in range(5)]
    assert d1 == d2 and a[0] == d1[0]
    assert all(0 <= d <= 500 for d in d1) and len(set(d1)) > 1


@pytest.mark.req("FP-10")
async def test_admin_api_requires_token_and_supports_reset_rules_clock() -> None:
    async with StubServer(payment_stubs(), admin_token=TOKEN) as srv, httpx.AsyncClient(base_url=srv.url) as c:
        health = (await c.get("/__bugclone/health")).json()
        assert health["status"] == "ok" and health["rules"] == 5 and health["fingerprint"].startswith("sha256:")
        assert (await c.get("/__bugclone/journal")).status_code == 403
        assert (await c.get("/__bugclone/journal", headers={ADMIN_TOKEN_HEADER: "wrong"})).status_code == 403
        h = {ADMIN_TOKEN_HEADER: TOKEN}
        await c.post("/v1/charges", json={"amount": 1, "currency": "EUR"}, headers={"Idempotency-Key": "a"})
        clock = (await c.post("/__bugclone/clock", json={"advance_ms": 60_000}, headers=h)).json()
        assert clock["clock"].startswith("2025-03-01T10:01:00")
        assert (await c.post("/__bugclone/reset", headers=h)).json() == {"status": "reset"}
        state = (await c.get("/__bugclone/state", headers=h)).json()
        assert state["states"]["default"] == "started" and state["clock"].startswith("2025-03-01T10:00:00")
        bad = await c.put(
            "/__bugclone/rules", json={"rules": [{"rule_id": "x", "method": "TRACE", "path": "/"}]}, headers=h
        )
        assert bad.status_code == 422 and bad.json()["error"]["code"] == "VALIDATION_FAILED"
        ok = await c.put(
            "/__bugclone/rules", json={"rules": [{"rule_id": "only", "method": "GET", "path": "/only"}]}, headers=h
        )
        assert ok.status_code == 200 and ok.json()["rules"] == 1
        assert (await c.get("/only")).status_code == 200
        assert (await c.get("/v1/search", params={"q": "a", "limit": "10"})).status_code == 404


@pytest.mark.req("FP-10")
async def test_admin_api_disabled_without_token() -> None:
    async with StubServer(payment_stubs()) as srv, httpx.AsyncClient(base_url=srv.url) as c:
        r = await c.get("/__bugclone/journal", headers={ADMIN_TOKEN_HEADER: "anything"})
        assert r.status_code == 403 and r.json()["error"]["code"] == "ADMIN_DISABLED"


@pytest.mark.req("FP-10")
def test_journal_redacts_credentials_and_domain_round_trip() -> None:
    domain = HttpStubRule(rule_id="r", method="get", path="/x", response_body={"a": 1}, times=2)
    rule = StubRule.from_domain(domain)
    assert rule.method == "GET" and rule.times == 2
    assert rule.to_domain().model_dump() == domain.model_copy(update={"method": "GET"}).model_dump()
    with pytest.raises(ValidationError):
        StubSet.model_validate(
            {"rules": [{"rule_id": "a", "method": "GET", "path": "/"}, {"rule_id": "a", "method": "GET", "path": "/"}]}
        )
    with pytest.raises(ValidationError):
        StubRule.model_validate(
            {"rule_id": "t", "method": "GET", "path": "/", "template": True, "response_body": "{{evil()}}"}
        )


@pytest.mark.req("FP-10", "TH-13")
async def test_journal_redacts_credential_headers() -> None:
    async with StubServer(payment_stubs(), admin_token=TOKEN) as srv, httpx.AsyncClient(base_url=srv.url) as c:
        await c.get(
            "/v1/search",
            params={"q": "a", "limit": "10", "api_key": "k-123"},
            headers={"Authorization": "Bearer abcdefghijkl"},
        )
        entry = srv.engine.journal[-1]
        assert entry.headers["authorization"] == "[REDACTED]"
        assert entry.query["api_key"] == "[REDACTED]"


@pytest.mark.req("FP-10", "TH-04", "TH-08", "FR-15")
async def test_record_mode_requires_allowlisted_upstream() -> None:
    with pytest.raises(PolicyDeniedError) as exc:
        StubServer(record=RecordConfig(upstream="http://127.0.0.1:9", egress_allowlist=["api.example.test"]))
    assert exc.value.details["reason"] == "not_allowlisted"
    with pytest.raises(PolicyDeniedError):
        StubServer(record=RecordConfig(upstream="http://169.254.169.254/latest", egress_allowlist=["169.254.169.254"]))
    with pytest.raises(PolicyDeniedError):
        StubServer(record=RecordConfig(upstream="http://user:pw@127.0.0.1:9", egress_allowlist=["127.0.0.1"]))


@pytest.mark.req("FP-10", "FT-08", "TH-05")
async def test_record_mode_exports_sanitized_replayable_rules() -> None:
    upstream_stubs = StubSet.model_validate(
        {
            "rules": [
                {
                    "rule_id": "login",
                    "method": "POST",
                    "path": "/v1/login",
                    "response_body": {
                        "token": "eyJhbGciOiJIUzI1NiJ9.eyJzdWIiOiIxMjM0NTYifQ.c2lnbmF0dXJlLXBhcnQ",
                        "user": "dev@example.com",
                    },
                    "response_headers": {"set-cookie": "sid=secret-cookie", "x-request-id": "r1"},
                },
                {
                    "rule_id": "status",
                    "method": "GET",
                    "path": "/v1/jobs/1",
                    "responses": [{"body": {"state": "queued"}}, {"body": {"state": "done"}}],
                },
            ]
        }
    )
    async with StubServer(upstream_stubs) as upstream:
        recorder = StubServer(
            admin_token=TOKEN,
            record=RecordConfig(upstream=upstream.url, egress_allowlist=[f"127.0.0.1:{upstream.port}"]),
        )
        async with recorder, httpx.AsyncClient(base_url=recorder.url) as c:
            r = await c.post(
                "/v1/login",
                json={"username": "synthetic", "password": "hunter22"},
                headers={"Authorization": "Bearer abcdefghijklmnop"},
            )
            assert r.status_code == 200 and r.json()["user"] == "dev@example.com"
            assert [(await c.get("/v1/jobs/1")).json()["state"] for _ in range(2)] == ["queued", "done"]
            exported = (await c.get("/__bugclone/recording", headers={ADMIN_TOKEN_HEADER: TOKEN})).json()
    text = json.dumps(exported)
    for secret in ("hunter22", "eyJhbGciOiJIUzI1NiJ9", "dev@example.com", "secret-cookie", "abcdefghijklmnop"):
        assert secret not in text
    report = exported["report"]
    assert report["interactions"] == 3 and report["rules"] == 2
    assert report["redactions"]["sensitive_key"] >= 2 and report["redactions"]["email"] >= 1
    stubset = StubSet.model_validate(exported["stubset"])
    login = stubset.rules[0]
    assert login.body_matcher == {"username": "synthetic"}
    assert "set-cookie" not in login.response_headers and login.response_headers["x-request-id"] == "r1"
    # The exported rules replay the same stateful behavior without the upstream.
    async with StubServer(stubset) as replay, httpx.AsyncClient(base_url=replay.url) as c:
        assert (await c.post("/v1/login", json={"username": "synthetic", "password": "other"})).status_code == 200
        assert [(await c.get("/v1/jobs/1")).json()["state"] for _ in range(3)] == ["queued", "done", "done"]


@pytest.mark.req("FP-10")
def test_load_stubset_from_env_and_file(tmp_path) -> None:  # type: ignore[no-untyped-def]
    payload = payment_stubs().model_dump_json()
    assert len(load_stubset(rules_path=None, env={"BUGCLONE_STUB_RULES": payload}).rules) == 5
    f = tmp_path / "rules.json"
    f.write_text(payload, encoding="utf-8")
    assert load_stubset(rules_path=str(f), env={}).fingerprint() == payment_stubs().fingerprint()
    assert load_stubset(rules_path=None, env={}).rules == []


@pytest.mark.req("FP-10")
async def test_keep_alive_concurrency_and_oversized_body() -> None:
    stubs = StubSet.model_validate(
        {"rules": [{"rule_id": "echo", "method": "POST", "path": "/echo", "response_body": {"ok": True}}]}
    )
    srv = StubServer(stubs, max_body_bytes=1024)
    async with srv, httpx.AsyncClient(base_url=srv.url) as c:
        results = await asyncio.gather(*(c.post("/echo", json={"i": i}) for i in range(20)))
        assert {r.status_code for r in results} == {200}
        big = await c.post("/echo", content=b"x" * 4096, headers={"content-type": "application/octet-stream"})
        assert big.status_code == 413
