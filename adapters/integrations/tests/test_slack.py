# SPDX-License-Identifier: Apache-2.0
from __future__ import annotations

import json

import httpx
import pytest
import respx

from bugclone_domain.models.api import IntegrationConfig
from bugclone_integrations.errors import (
    IntegrationAuthError,
    IntegrationPolicyError,
    IntegrationValidationError,
    PublishBlockedError,
)
from bugclone_integrations.providers.slack import SlackClient
from bugclone_integrations.publisher import ChatMessageTarget, InMemoryApprovalLedger, Publisher
from bugclone_integrations.rendering import ParagraphBlock, ReportDocument, render_slack
from bugclone_integrations.secrets import DefaultSecretResolver

API = "https://slack.com/api"


@pytest.fixture
def publisher(now) -> Publisher:
    return Publisher(clock=lambda: now, ledger=InMemoryApprovalLedger())


def _doc(text: str) -> ReportDocument:
    return ReportDocument(title="BugClone: case reproduced", blocks=[ParagraphBlock(text=text)])


@pytest.mark.req("FP-22", "TH-13", "T-10")
async def test_incoming_webhook_notification_is_sanitized_and_unfurl_disabled(
    make_client, publisher, project_id, make_approval, tokens
) -> None:
    client = make_client(SlackClient, {"mode": "incoming_webhook"}, secret_ref="env:SLACK_WEBHOOK_T")
    preview = publisher.prepare(
        project_id=project_id,
        target=ChatMessageTarget(),
        idempotency_key="slack-1",
        document=_doc(
            "Reproduced 3/3. <!channel> ping @here, user bob@example.com, key xoxb-123456789012-abcdefghijkl"
        ),
        case_id="case_s",
    )
    body_text = json.dumps(preview.payload.body)
    assert "bob@example.com" not in body_text and "xoxb-" not in body_text
    assert "<!channel>" not in body_text  # broadcast mentions are escaped
    async with respx.mock(assert_all_called=True) as mock:
        route = mock.post(tokens["SLACK_WEBHOOK_T"]).mock(return_value=httpx.Response(200, text="ok"))
        receipt = await publisher.publish(preview, approval=make_approval(preview.approval_scope()), client=client)
        await client.aclose()
    sent = json.loads(route.calls.last.request.content)
    assert sent["unfurl_links"] is False and sent["unfurl_media"] is False
    assert sent["text"] == preview.payload.body["text"]
    assert receipt.external_id.startswith("webhook:")
    assert tokens["SLACK_WEBHOOK_T"] not in receipt.model_dump_json()


@pytest.mark.req("FP-22", "TH-13")
def test_invalid_incoming_webhook_secret_is_rejected_without_echo(make_client) -> None:
    resolver = DefaultSecretResolver(env={"BAD_HOOK": "https://evil.example/services/T/B/x"})
    config = IntegrationConfig(settings={"mode": "incoming_webhook"}, secret_ref="env:BAD_HOOK")
    with pytest.raises(IntegrationValidationError) as info:
        SlackClient.from_config(config, project_id="p", secrets=resolver)
    assert "evil.example" not in str(info.value)
    assert "evil.example" not in repr(info.value.details)


@pytest.mark.req("FP-22")
async def test_incoming_webhook_cannot_target_a_channel(make_client, publisher, project_id, make_approval) -> None:
    client = make_client(SlackClient, {"mode": "incoming_webhook"}, secret_ref="env:SLACK_WEBHOOK_T")
    preview = publisher.prepare(
        project_id=project_id,
        target=ChatMessageTarget(channel="C0123456789"),
        idempotency_key="slack-2",
        document=_doc("x"),
    )
    async with respx.mock(assert_all_mocked=True) as mock:
        with pytest.raises(IntegrationPolicyError):
            await publisher.publish(preview, approval=make_approval(preview.approval_scope()), client=client)
        assert mock.calls.call_count == 0
    await client.aclose()


@pytest.mark.req("FP-22", "FR-42")
async def test_bot_mode_posts_to_allowlisted_channel_then_updates(
    make_client, publisher, project_id, make_approval, tokens
) -> None:
    client = make_client(SlackClient, {"mode": "bot", "channels": ["C0123456789"]}, secret_ref="env:SLACK_BOT_T")
    first = publisher.prepare(
        project_id=project_id,
        target=ChatMessageTarget(channel="C0123456789"),
        idempotency_key="slack-3",
        document=_doc("run 1"),
        case_id="case_b",
    )
    async with respx.mock(base_url=API, assert_all_called=True) as mock:
        post = mock.post("/chat.postMessage").mock(
            return_value=httpx.Response(200, json={"ok": True, "ts": "1700000000.000100"})
        )
        mock.get("/chat.getPermalink").mock(
            return_value=httpx.Response(200, json={"ok": True, "permalink": "https://acme.slack.com/archives/x"})
        )
        receipt = await publisher.publish(first, approval=make_approval(first.approval_scope()), client=client)
    request = post.calls.last.request
    assert request.headers["authorization"] == f"Bearer {tokens['SLACK_BOT_T']}"
    assert json.loads(request.content)["channel"] == "C0123456789"
    assert receipt.external_id == "1700000000.000100"
    assert receipt.url == "https://acme.slack.com/archives/x"

    second = publisher.prepare(
        project_id=project_id,
        target=ChatMessageTarget(channel="C0123456789"),
        idempotency_key="slack-4",
        document=_doc("run 2"),
        case_id="case_b",
    )
    async with respx.mock(base_url=API) as mock:
        update = mock.post("/chat.update").mock(
            return_value=httpx.Response(200, json={"ok": True, "ts": "1700000000.000100"})
        )
        mock.get("/chat.getPermalink").mock(return_value=httpx.Response(200, json={"ok": False}))
        receipt = await publisher.publish(
            second, approval=make_approval(second.approval_scope(), approval_id="apr_s2"), client=client
        )
    assert json.loads(update.calls.last.request.content)["ts"] == "1700000000.000100"
    assert receipt.operation == "updated"
    await client.aclose()


@pytest.mark.req("FP-22", "FT-17")
async def test_bot_mode_channel_allowlist_and_api_errors(make_client, publisher, project_id, make_approval) -> None:
    client = make_client(SlackClient, {"mode": "bot", "channels": ["C0123456789"]}, secret_ref="env:SLACK_BOT_T")
    outside = publisher.prepare(
        project_id=project_id, target=ChatMessageTarget(channel="C9999999999"), idempotency_key="s5", document=_doc("x")
    )
    async with respx.mock(base_url=API, assert_all_mocked=True) as mock:
        with pytest.raises(IntegrationPolicyError):
            await publisher.publish(outside, approval=make_approval(outside.approval_scope()), client=client)
        assert mock.calls.call_count == 0

    inside = publisher.prepare(
        project_id=project_id, target=ChatMessageTarget(channel="C0123456789"), idempotency_key="s6", document=_doc("x")
    )
    async with respx.mock(base_url=API) as mock:
        mock.post("/chat.postMessage").mock(
            return_value=httpx.Response(200, json={"ok": False, "error": "invalid_auth"})
        )
        with pytest.raises(IntegrationAuthError):
            await publisher.publish(
                inside, approval=make_approval(inside.approval_scope(), approval_id="apr_s6"), client=client
            )
    await client.aclose()


@pytest.mark.req("FP-22", "FT-17")
async def test_connection_tests_for_both_modes(make_client) -> None:
    hook = make_client(SlackClient, {"mode": "incoming_webhook"}, secret_ref="env:SLACK_WEBHOOK_T")
    async with respx.mock(assert_all_mocked=True) as mock:
        result = await hook.test_connection()
        assert mock.calls.call_count == 0  # never posts a message just to test
    assert result.ok and "not exercised" in result.detail
    await hook.aclose()

    bot = make_client(SlackClient, {"mode": "bot"}, secret_ref="env:SLACK_BOT_T")
    async with respx.mock(base_url=API) as mock:
        mock.post("/auth.test").mock(
            return_value=httpx.Response(
                200, json={"ok": True, "team": "Acme"}, headers={"x-oauth-scopes": "chat:write,channels:read"}
            )
        )
        result = await bot.test_connection()
    assert result.ok and result.scopes == ["chat:write", "channels:read"]
    assert "posting is disabled" in result.detail
    await bot.aclose()


@pytest.mark.req("FP-22", "T-10")
def test_canary_in_notification_blocks_publication(publisher, project_id) -> None:
    with pytest.raises(PublishBlockedError):
        publisher.prepare(
            project_id=project_id,
            target=ChatMessageTarget(),
            idempotency_key="s7",
            document=_doc("leak bcx_canary_ab12cd34ef56"),
        )


@pytest.mark.req("FP-22")
def test_slack_rendering_escapes_control_sequences() -> None:
    text, blocks = render_slack(_doc("<https://evil.example|click> & <@U123> <!here>"))
    rendered = json.dumps(blocks)
    assert "<https://evil.example|click>" not in rendered
    assert "<!here>" not in rendered and "<@U123>" not in rendered
    assert "&amp;" in rendered
    assert text.startswith("BugClone: case reproduced")
