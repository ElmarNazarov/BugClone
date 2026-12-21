# SPDX-License-Identifier: Apache-2.0
from __future__ import annotations

import hashlib
import hmac
import json
from datetime import timedelta
from typing import Any

import pytest

from bugclone_domain.models.api import IntegrationConfig
from bugclone_integrations.errors import (
    IntegrationNotFoundError,
    IntegrationPolicyError,
    PayloadTooLargeError,
    WebhookPayloadError,
    WebhookVerificationError,
)
from bugclone_integrations.webhooks import (
    InMemoryDeliveryStore,
    WebhookDispatcher,
    sign_github,
    sign_jira,
    sign_linear,
    sign_sentry,
    sign_slack,
    webhook_providers,
)

SECRET = "It's a Secret to Everybody"


def _hmac(secret: str, message: bytes) -> str:
    return hmac.new(secret.encode(), message, hashlib.sha256).hexdigest()


# ------------------------------------------------------------------------------ published vectors
@pytest.mark.req("FR-42", "FT-17", "TH-11")
def test_github_documented_signature_vector() -> None:
    # https://docs.github.com/webhooks/using-webhooks/validating-webhook-deliveries
    assert (
        sign_github(SECRET, b"Hello, World!")
        == "sha256=757107ea0eb2509fc211221cce984b8a37570b6d7586c22c46f4379c8b043e17"
    )


@pytest.mark.req("FP-22", "FT-17")
def test_slack_documented_signature_vector() -> None:
    # https://api.slack.com/authentication/verifying-requests-from-slack
    body = (
        b"token=xyzz0WbapA4vBCDEFasx0q6G&team_id=T1DC2JH3J&team_domain=testteamnow&channel_id=G8PSS9T3V"
        b"&channel_name=foobar&user_id=U2CERLKJA&user_name=roadrunner&command=%2Fwebhook-collect&text="
        b"&response_url=https%3A%2F%2Fhooks.slack.com%2Fcommands%2FT1DC2JH3J%2F397700885554%2F96rGlfmibIGlgcZRskXaIFfN"
        b"&trigger_id=398738663015.47445629121.803a0bc887a14d10d2c447fce8b6703c"
    )
    assert (
        sign_slack("8f742231b10e8888abcd99yyyzzz85a5", 1531420618, body)
        == "v0=a2114d57b48eac39b9ad189dd8316235a7b4a8d21a10bd27519666489c69b503"
    )


@pytest.mark.req("FP-21", "FP-22", "FT-17")
def test_hmac_schemes_match_independent_computation() -> None:
    body = b'{"action":"create"}'
    assert sign_linear("lin-secret", body) == _hmac("lin-secret", body)
    assert sign_sentry("sentry-secret", body) == _hmac("sentry-secret", body)
    assert sign_jira("jira-secret", body) == "sha256=" + _hmac("jira-secret", body)


# ----------------------------------------------------------------------------------- dispatcher
@pytest.fixture
def store() -> InMemoryDeliveryStore:
    return InMemoryDeliveryStore()


@pytest.fixture
def dispatcher(secrets, store, now) -> WebhookDispatcher:
    return WebhookDispatcher(delivery_store=store, secrets=secrets, clock=lambda: now)


def _config(settings: dict[str, Any] | None = None, *, ref: str = "env:WEBHOOK_SECRET_T") -> IntegrationConfig:
    return IntegrationConfig(settings=settings or {}, secret_ref="env:X_T", webhook_secret_ref=ref)


def _github_issue_event(action: str = "labeled", label: str = "bugclone", repo: str = "acme/shop") -> bytes:
    payload = {
        "action": action,
        "label": {"name": label},
        "issue": {
            "number": 42,
            "title": "Checkout 500 - contact eve@example.com",
            "html_url": f"https://github.com/{repo}/issues/42",
            "labels": [{"name": "bug"}, {"name": label}],
        },
        "repository": {"full_name": repo},
    }
    return json.dumps(payload).encode()


def _github_headers(body: bytes, delivery: str = "72d3162e-cc78-11e3-81ab-4c9367dc0958", event: str = "issues"):
    return {
        "X-Hub-Signature-256": sign_github(SECRET, body),
        "X-GitHub-Delivery": delivery,
        "X-GitHub-Event": event,
        "Content-Type": "application/json",
    }


@pytest.mark.req("FR-42", "FT-17", "TH-01")
async def test_github_labeled_issue_is_accepted_once(dispatcher, project_id) -> None:
    body = _github_issue_event()
    config = _config({"repositories": ["acme/shop"]})
    outcome = await dispatcher.dispatch(
        "github", headers=_github_headers(body), body=body, config=config, project_id=project_id
    )
    assert outcome.status == "accepted" and outcome.http_status == 202
    event = outcome.event
    assert event is not None
    assert event.kind == "issue_labeled" and event.suggested_action == "import_issue"
    assert event.requires_approval_to_run is True
    assert event.resource is not None and event.resource.external_id == "acme/shop#42"
    assert "eve@example.com" not in (event.title_sanitized or "")
    assert event.payload_sha256 == hashlib.sha256(body).hexdigest()

    # The provider retries the same delivery: exactly one logical transition (FT-17).
    duplicate = await dispatcher.dispatch(
        "github", headers=_github_headers(body), body=body, config=config, project_id=project_id
    )
    assert duplicate.status == "duplicate" and duplicate.event is None and duplicate.http_status == 200


@pytest.mark.req("FR-42", "FT-17", "TH-11")
async def test_github_bad_signature_rejected_before_parsing(dispatcher) -> None:
    body = b"not even json"
    headers = {"X-Hub-Signature-256": "sha256=" + "0" * 64, "X-GitHub-Delivery": "d-1", "X-GitHub-Event": "issues"}
    with pytest.raises(WebhookVerificationError):
        await dispatcher.dispatch("github", headers=headers, body=body, config=_config())
    tampered = _github_issue_event()
    headers = _github_headers(tampered)
    with pytest.raises(WebhookVerificationError):
        await dispatcher.dispatch("github", headers=headers, body=tampered + b" ", config=_config())
    with pytest.raises(WebhookVerificationError):
        await dispatcher.dispatch("github", headers={"X-GitHub-Event": "issues"}, body=tampered, config=_config())


@pytest.mark.req("FR-42", "FP-22")
async def test_github_label_filter_allowlist_and_ping(dispatcher) -> None:
    other_label = _github_issue_event(label="question")
    outcome = await dispatcher.dispatch(
        "github", headers=_github_headers(other_label, "d-2"), body=other_label, config=_config()
    )
    assert outcome.status == "accepted" and outcome.event is not None
    assert outcome.event.suggested_action == "none"

    foreign = _github_issue_event(repo="evil/repo")
    ignored = await dispatcher.dispatch(
        "github",
        headers=_github_headers(foreign, "d-3"),
        body=foreign,
        config=_config({"repositories": ["acme/shop"]}),
    )
    assert ignored.status == "ignored" and ignored.http_status == 202

    ping = json.dumps({"zen": "Keep it simple.", "repository": {"full_name": "acme/shop"}}).encode()
    pong = await dispatcher.dispatch(
        "github", headers=_github_headers(ping, "d-4", event="ping"), body=ping, config=_config()
    )
    assert pong.status == "accepted" and pong.event is not None and pong.event.kind == "ping"


@pytest.mark.req("FP-22", "FT-17")
async def test_opt_in_size_and_unknown_provider(dispatcher) -> None:
    body = _github_issue_event()
    with pytest.raises(IntegrationPolicyError):
        await dispatcher.dispatch("github", headers=_github_headers(body), body=body, config=None)
    with pytest.raises(IntegrationPolicyError):
        await dispatcher.dispatch(
            "github",
            headers=_github_headers(body),
            body=body,
            config=IntegrationConfig(enabled=True, secret_ref="env:X_T"),
        )
    with pytest.raises(IntegrationPolicyError):
        await dispatcher.dispatch(
            "github",
            headers=_github_headers(body),
            body=body,
            config=IntegrationConfig(enabled=False, webhook_secret_ref="env:WEBHOOK_SECRET_T"),
        )
    with pytest.raises(IntegrationNotFoundError):
        await dispatcher.dispatch("bitbucket", headers={}, body=b"{}", config=_config())
    small = WebhookDispatcher(max_body_bytes=10)
    with pytest.raises(PayloadTooLargeError):
        await small.dispatch("github", headers=_github_headers(body), body=body, config=_config())
    assert set(webhook_providers()) == {"github", "gitlab", "jira", "linear", "slack", "sentry"}


@pytest.mark.req("FP-22", "FT-17")
async def test_missing_delivery_id_is_rejected(dispatcher) -> None:
    body = _github_issue_event()
    headers = _github_headers(body)
    del headers["X-GitHub-Delivery"]
    with pytest.raises(WebhookPayloadError):
        await dispatcher.dispatch("github", headers=headers, body=body, config=_config())


@pytest.mark.req("FP-21", "FT-17")
async def test_gitlab_token_webhook(dispatcher) -> None:
    payload = {
        "object_kind": "issue",
        "project": {"path_with_namespace": "acme/shop"},
        "object_attributes": {
            "iid": 7,
            "title": "Login loop",
            "action": "open",
            "url": "https://gitlab.com/acme/shop/-/issues/7",
        },
        "labels": [{"title": "bugclone"}],
    }
    body = json.dumps(payload).encode()
    headers = {"X-Gitlab-Token": SECRET, "X-Gitlab-Event": "Issue Hook", "Idempotency-Key": "gl-delivery-1"}
    outcome = await dispatcher.dispatch("gitlab", headers=headers, body=body, config=_config())
    assert outcome.status == "accepted" and outcome.event is not None
    assert outcome.event.kind == "issue_opened" and outcome.event.suggested_action == "import_issue"
    assert (await dispatcher.dispatch("gitlab", headers=headers, body=body, config=_config())).status == "duplicate"
    with pytest.raises(WebhookVerificationError):
        await dispatcher.dispatch("gitlab", headers={**headers, "X-Gitlab-Token": "wrong"}, body=body, config=_config())


@pytest.mark.req("FP-21", "FT-17")
async def test_linear_signature_and_timestamp_tolerance(dispatcher, now) -> None:
    def delivery(ts_ms: int, delivery_id: str) -> tuple[dict[str, str], bytes]:
        payload = {
            "action": "create",
            "type": "Issue",
            "data": {"id": "uuid-1", "identifier": "ENG-5", "title": "Stale cache", "team": {"key": "ENG"}},
            "url": "https://linear.app/acme/issue/ENG-5",
            "webhookTimestamp": ts_ms,
        }
        body = json.dumps(payload).encode()
        return {
            "Linear-Signature": sign_linear(SECRET, body),
            "Linear-Delivery": delivery_id,
            "Linear-Event": "Issue",
        }, body

    headers, body = delivery(int(now.timestamp() * 1000), "lin-1")
    outcome = await dispatcher.dispatch("linear", headers=headers, body=body, config=_config({"teams": ["ENG"]}))
    assert outcome.status == "accepted" and outcome.event is not None
    assert outcome.event.kind == "issue_opened" and outcome.event.resource.key == "ENG-5"

    stale_headers, stale_body = delivery(int((now - timedelta(minutes=5)).timestamp() * 1000), "lin-2")
    with pytest.raises(WebhookVerificationError):
        await dispatcher.dispatch("linear", headers=stale_headers, body=stale_body, config=_config())


@pytest.mark.req("FP-22", "FT-17")
async def test_slack_url_verification_and_event_dedup(dispatcher, now) -> None:
    ts = str(int(now.timestamp()))
    secret = "8f742231b10e8888abcd99yyyzzz85a5"
    config = _config(ref="env:SLACK_SIGNING_T")

    challenge = json.dumps(
        {"type": "url_verification", "challenge": "3eZbrw1aBm2rZgRNFdxV2595E9CY3gmdALWMmHkvFXO7tYXAYM8P"}
    ).encode()
    headers = {
        "X-Slack-Request-Timestamp": ts,
        "X-Slack-Signature": sign_slack(secret, ts, challenge),
        "Content-Type": "application/json",
    }
    outcome = await dispatcher.dispatch("slack", headers=headers, body=challenge, config=config)
    assert outcome.http_status == 200
    assert outcome.response_body == {"challenge": "3eZbrw1aBm2rZgRNFdxV2595E9CY3gmdALWMmHkvFXO7tYXAYM8P"}

    event = json.dumps(
        {
            "type": "event_callback",
            "event_id": "Ev123",
            "team_id": "T1",
            "event": {"type": "app_mention", "channel": "C1", "text": "<@U1> status?"},
        }
    ).encode()
    headers = {
        "X-Slack-Request-Timestamp": ts,
        "X-Slack-Signature": sign_slack(secret, ts, event),
        "Content-Type": "application/json",
    }
    first = await dispatcher.dispatch("slack", headers=headers, body=event, config=config)
    retry = await dispatcher.dispatch("slack", headers={**headers, "X-Slack-Retry-Num": "1"}, body=event, config=config)
    assert first.status == "accepted" and first.event is not None and first.event.kind == "chat_event"
    assert retry.status == "duplicate"

    old = str(int((now - timedelta(minutes=10)).timestamp()))
    replay = {"X-Slack-Request-Timestamp": old, "X-Slack-Signature": sign_slack(secret, old, event)}
    with pytest.raises(WebhookVerificationError):
        await dispatcher.dispatch("slack", headers=replay, body=event, config=config)


@pytest.mark.req("FP-22", "FT-17")
async def test_slack_slash_command_form(dispatcher, now) -> None:
    ts = str(int(now.timestamp()))
    secret = "8f742231b10e8888abcd99yyyzzz85a5"
    body = b"team_id=T1&channel_id=C1&command=%2Fbugclone&text=status+case_1"
    headers = {
        "X-Slack-Request-Timestamp": ts,
        "X-Slack-Signature": sign_slack(secret, ts, body),
        "Content-Type": "application/x-www-form-urlencoded",
    }
    outcome = await dispatcher.dispatch("slack", headers=headers, body=body, config=_config(ref="env:SLACK_SIGNING_T"))
    assert outcome.event is not None and outcome.event.kind == "slash_command"
    assert outcome.event.action == "/bugclone"


@pytest.mark.req("FP-22", "FT-17")
async def test_sentry_webhook(dispatcher, now) -> None:
    payload = {
        "action": "created",
        "data": {
            "issue": {
                "id": "1234",
                "shortId": "SHOP-1A",
                "title": "ZeroDivisionError",
                "project": {"slug": "shop"},
                "web_url": "https://acme.sentry.io/issues/1234/",
            }
        },
    }
    body = json.dumps(payload).encode()
    headers = {
        "Sentry-Hook-Signature": sign_sentry(SECRET, body),
        "Sentry-Hook-Resource": "issue",
        "Request-ID": "req-1",
        "Sentry-Hook-Timestamp": str(int(now.timestamp())),
    }
    outcome = await dispatcher.dispatch("sentry", headers=headers, body=body, config=_config({"organization": "acme"}))
    assert outcome.event is not None and outcome.event.kind == "issue_opened"
    assert outcome.event.resource.external_id == "1234"
    with pytest.raises(WebhookVerificationError):
        await dispatcher.dispatch(
            "sentry",
            headers={**headers, "Sentry-Hook-Signature": "deadbeef"},
            body=body,
            config=_config({"organization": "acme"}),
        )


@pytest.mark.req("FP-21", "FT-17")
async def test_jira_webhook(dispatcher) -> None:
    payload = {
        "webhookEvent": "jira:issue_created",
        "issue": {"id": "10042", "key": "SHOP-42", "fields": {"summary": "Cart total wrong", "labels": ["bugclone"]}},
    }
    body = json.dumps(payload).encode()
    headers = {"X-Hub-Signature": sign_jira(SECRET, body), "X-Atlassian-Webhook-Identifier": "jira-1"}
    config = _config({"site_url": "https://acme.atlassian.net", "email": "bot@acme.test", "projects": ["SHOP"]})
    outcome = await dispatcher.dispatch("jira", headers=headers, body=body, config=config)
    assert outcome.event is not None and outcome.event.kind == "issue_opened"
    assert outcome.event.resource.url == "https://acme.atlassian.net/browse/SHOP-42"


@pytest.mark.req("FT-17")
async def test_delivery_store_ttl_and_bound() -> None:
    clock = [0.0]
    store = InMemoryDeliveryStore(max_entries=2, clock=lambda: clock[0])
    assert await store.claim("github", "a", ttl_s=10)
    assert not await store.claim("github", "a", ttl_s=10)
    clock[0] = 11
    assert await store.claim("github", "a", ttl_s=10)  # expired entries can be claimed again
    assert await store.claim("github", "b", ttl_s=10)
    assert await store.claim("github", "c", ttl_s=10)
    assert len(store) == 2
