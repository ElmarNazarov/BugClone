# SPDX-License-Identifier: Apache-2.0
"""Per-provider webhook verification and parsing.

Verification always runs on the exact raw body *before* anything is parsed (spec §19.4: "signature
before processing"). Comparisons are constant-time. Timestamped schemes (Slack, Linear, Sentry)
enforce a freshness window. The ``sign_*`` helpers produce reference signatures for tests and
for local tooling.
"""

from __future__ import annotations

import hashlib
import hmac
import json
import re
from collections.abc import Mapping
from datetime import UTC, datetime
from typing import Any, ClassVar, Protocol
from urllib.parse import parse_qs

from bugclone_integrations.errors import WebhookPayloadError, WebhookVerificationError
from bugclone_integrations.redaction import Redactor, sanitize_url
from bugclone_integrations.secrets import Secret
from bugclone_integrations.webhooks.models import (
    ExternalResourceRef,
    NormalizedWebhookEvent,
    ParsedWebhook,
    VerifiedDelivery,
    WebhookKind,
    WebhookRequest,
)

_DELIVERY_ID_RE = re.compile(r"^[A-Za-z0-9._:\-]{1,200}$")


# ------------------------------------------------------------------------------------- signing
def hmac_sha256_hex(secret: str, message: bytes) -> str:
    return hmac.new(secret.encode("utf-8"), message, hashlib.sha256).hexdigest()


def constant_time_equals(left: str, right: str) -> bool:
    return hmac.compare_digest(left.encode("utf-8"), right.encode("utf-8"))


def sign_github(secret: str, body: bytes) -> str:
    """``X-Hub-Signature-256`` value."""
    return "sha256=" + hmac_sha256_hex(secret, body)


def sign_jira(secret: str, body: bytes) -> str:
    """Jira Cloud admin webhook ``X-Hub-Signature`` value."""
    return "sha256=" + hmac_sha256_hex(secret, body)


def sign_linear(secret: str, body: bytes) -> str:
    """``Linear-Signature`` value."""
    return hmac_sha256_hex(secret, body)


def sign_sentry(secret: str, body: bytes) -> str:
    """``Sentry-Hook-Signature`` value."""
    return hmac_sha256_hex(secret, body)


def sign_slack(secret: str, timestamp: int | str, body: bytes) -> str:
    """``X-Slack-Signature`` value (v0 scheme)."""
    base = b"v0:" + str(timestamp).encode("ascii") + b":" + body
    return "v0=" + hmac_sha256_hex(secret, base)


# ------------------------------------------------------------------------------------- helpers
def _fail(provider: str, message: str) -> WebhookVerificationError:
    return WebhookVerificationError(message, provider=provider, operation="verify_webhook")


def _bad_payload(provider: str, message: str) -> WebhookPayloadError:
    return WebhookPayloadError(message, provider=provider, operation="parse_webhook")


def _delivery_id(provider: str, value: str | None) -> str | None:
    if value is None:
        return None
    if not _DELIVERY_ID_RE.match(value):
        raise _bad_payload(provider, "delivery id header has an invalid format")
    return value


def _json(provider: str, body: bytes) -> Mapping[str, Any]:
    try:
        data = json.loads(body)
    except (ValueError, UnicodeDecodeError):
        raise _bad_payload(provider, "webhook body is not valid JSON") from None
    if not isinstance(data, Mapping):
        raise _bad_payload(provider, "webhook body must be a JSON object")
    return data


def _str(value: Any) -> str | None:
    if value is None or isinstance(value, dict | list):
        return None
    return str(value)


def _check_timestamp(provider: str, ts: datetime, now: datetime, tolerance_s: int) -> None:
    if abs((now - ts).total_seconds()) > tolerance_s:
        raise _fail(provider, "webhook timestamp is outside the accepted tolerance (possible replay)")


def _payload_sha(request: WebhookRequest) -> str:
    return hashlib.sha256(request.body).hexdigest()


def _clean(redactor: Redactor, value: Any, limit: int = 300) -> str | None:
    text = _str(value)
    if text is None:
        return None
    result = redactor.redact(text[: limit * 4])
    return "[withheld]" if result.blocked else result.text[:limit]


def _url(value: Any) -> str | None:
    text = _str(value)
    if not text or not text.startswith(("https://", "http://")):
        return None
    return sanitize_url(text, drop_query=True)


def _event(
    request: WebhookRequest,
    *,
    provider: str,
    delivery_id: str,
    event: str,
    action: str | None,
    kind: WebhookKind,
    resource: ExternalResourceRef | None,
    labels: list[str],
    title: str | None,
    suggested: str = "none",
) -> NormalizedWebhookEvent:
    return NormalizedWebhookEvent(
        provider=provider,
        delivery_id=delivery_id,
        event=event,
        action=action,
        kind=kind,
        resource=resource,
        labels=labels,
        title_sanitized=title,
        suggested_action=suggested,  # type: ignore[arg-type]
        received_at=request.received_at,
        payload_sha256=_payload_sha(request),
    )


def _label_match(labels: list[str], wanted: list[str]) -> bool:
    if not wanted:
        return True
    lowered = {lbl.lower() for lbl in labels}
    return any(w.lower() in lowered for w in wanted)


class WebhookHandler(Protocol):
    provider: str

    def verify(self, request: WebhookRequest, secret: Secret, *, settings: Any, now: datetime) -> VerifiedDelivery: ...

    def parse(
        self, request: WebhookRequest, delivery: VerifiedDelivery, *, settings: Any, redactor: Redactor
    ) -> ParsedWebhook: ...


# -------------------------------------------------------------------------------------- GitHub
class GitHubWebhook:
    provider: ClassVar[str] = "github"

    def verify(self, request: WebhookRequest, secret: Secret, *, settings: Any, now: datetime) -> VerifiedDelivery:
        signature = request.header("x-hub-signature-256")
        if not signature or not signature.startswith("sha256="):
            raise _fail(self.provider, "missing or malformed X-Hub-Signature-256")
        if not constant_time_equals(signature, sign_github(secret.reveal(), request.body)):
            raise _fail(self.provider, "X-Hub-Signature-256 does not match the payload")
        return VerifiedDelivery(
            provider=self.provider,
            delivery_id=_delivery_id(self.provider, request.header("x-github-delivery")),
            event=request.header("x-github-event"),
        )

    def parse(
        self, request: WebhookRequest, delivery: VerifiedDelivery, *, settings: Any, redactor: Redactor
    ) -> ParsedWebhook:
        event_name = delivery.event or ""
        data = _json(self.provider, request.body)
        if delivery.delivery_id is None:
            return ParsedWebhook(delivery_id=None)
        did = delivery.delivery_id
        repo = (
            _str((data.get("repository") or {}).get("full_name")) if isinstance(data.get("repository"), dict) else None
        )
        if event_name == "ping":
            event = _event(
                request,
                provider=self.provider,
                delivery_id=did,
                event="ping",
                action=None,
                kind="ping",
                resource=ExternalResourceRef(provider=self.provider, container=repo) if repo else None,
                labels=[],
                title=None,
            )
            return ParsedWebhook(delivery_id=did, event=event, response_body={"ok": True})
        allowlist = [r.lower() for r in getattr(settings, "repositories", [])]
        if allowlist and (repo is None or repo.lower() not in allowlist):
            return ParsedWebhook(delivery_id=did, ignored_reason="repository is not in the project allowlist")
        action = _str(data.get("action"))
        if event_name in ("issues", "issue_comment"):
            issue = data.get("issue") if isinstance(data.get("issue"), dict) else {}
            labels = [
                _clean(redactor, lbl.get("name"), 100) or ""
                for lbl in issue.get("labels") or []
                if isinstance(lbl, dict) and lbl.get("name")
            ]
            resource = ExternalResourceRef(
                provider=self.provider,
                container=repo,
                key=_str(issue.get("number")),
                external_id=f"{repo}#{issue.get('number')}" if repo and issue.get("number") else None,
                url=_url(issue.get("html_url")),
            )
            title = _clean(redactor, issue.get("title"), 1000)
            if event_name == "issue_comment":
                kind: WebhookKind = "comment_created" if action == "created" else "other"
                suggested = "refresh_status" if action == "created" else "none"
            else:
                kind = {
                    "opened": "issue_opened",
                    "labeled": "issue_labeled",
                    "edited": "issue_updated",
                    "reopened": "issue_updated",
                    "closed": "issue_closed",
                }.get(action or "", "other")  # type: ignore[assignment]
                wanted = list(getattr(settings, "webhook_labels", []))
                added = data.get("label") if isinstance(data.get("label"), dict) else None
                if action == "labeled":
                    trigger = added is not None and _label_match([str(added.get("name") or "")], wanted)
                else:
                    trigger = action in ("opened", "reopened") and _label_match(labels, wanted)
                suggested = "import_issue" if trigger and not issue.get("pull_request") else "none"
            event = _event(
                request,
                provider=self.provider,
                delivery_id=did,
                event=event_name,
                action=action,
                kind=kind,
                resource=resource,
                labels=labels,
                title=title,
                suggested=suggested,
            )
            return ParsedWebhook(delivery_id=did, event=event)
        if event_name == "pull_request":
            pr = data.get("pull_request") if isinstance(data.get("pull_request"), dict) else {}
            event = _event(
                request,
                provider=self.provider,
                delivery_id=did,
                event=event_name,
                action=action,
                kind="pull_request",
                resource=ExternalResourceRef(
                    provider=self.provider, container=repo, key=_str(pr.get("number")), url=_url(pr.get("html_url"))
                ),
                labels=[],
                title=_clean(redactor, pr.get("title"), 1000),
            )
            return ParsedWebhook(delivery_id=did, event=event)
        return ParsedWebhook(delivery_id=did, ignored_reason=f"event {event_name or 'unknown'} is not handled")


# -------------------------------------------------------------------------------------- GitLab
class GitLabWebhook:
    provider: ClassVar[str] = "gitlab"

    def verify(self, request: WebhookRequest, secret: Secret, *, settings: Any, now: datetime) -> VerifiedDelivery:
        token = request.header("x-gitlab-token")
        if not token:
            raise _fail(self.provider, "missing X-Gitlab-Token")
        if not constant_time_equals(token, secret.reveal()):
            raise _fail(self.provider, "X-Gitlab-Token does not match")
        delivery = request.header("idempotency-key") or request.header("x-gitlab-event-uuid")
        return VerifiedDelivery(
            provider=self.provider,
            delivery_id=_delivery_id(self.provider, delivery),
            event=request.header("x-gitlab-event"),
        )

    def parse(
        self, request: WebhookRequest, delivery: VerifiedDelivery, *, settings: Any, redactor: Redactor
    ) -> ParsedWebhook:
        data = _json(self.provider, request.body)
        if delivery.delivery_id is None:
            return ParsedWebhook(delivery_id=None)
        did = delivery.delivery_id
        project = data.get("project") if isinstance(data.get("project"), dict) else {}
        path = _str(project.get("path_with_namespace"))
        allowlist = [p.lower() for p in getattr(settings, "projects", [])]
        if allowlist and (path is None or path.lower() not in allowlist):
            return ParsedWebhook(delivery_id=did, ignored_reason="project is not in the project allowlist")
        kind_name = _str(data.get("object_kind")) or ""
        attrs = data.get("object_attributes") if isinstance(data.get("object_attributes"), dict) else {}
        labels = [
            _clean(redactor, lbl.get("title"), 100) or ""
            for lbl in data.get("labels") or []
            if isinstance(lbl, dict) and lbl.get("title")
        ]
        wanted = list(getattr(settings, "webhook_labels", []))
        if kind_name in ("issue", "work_item"):
            action = _str(attrs.get("action"))
            changes = data.get("changes") if isinstance(data.get("changes"), dict) else {}
            label_change = changes.get("labels") if isinstance(changes.get("labels"), dict) else None
            added: list[str] = []
            if label_change:
                before = {str(lbl.get("title")) for lbl in label_change.get("previous") or [] if isinstance(lbl, dict)}
                after = [str(lbl.get("title")) for lbl in label_change.get("current") or [] if isinstance(lbl, dict)]
                added = [lbl for lbl in after if lbl not in before]
            if action == "open":
                kind: WebhookKind = "issue_opened"
                trigger = _label_match(labels, wanted)
            elif action == "update" and added:
                kind = "issue_labeled"
                trigger = _label_match(added, wanted)
            elif action in ("update", "reopen"):
                kind, trigger = "issue_updated", action == "reopen" and _label_match(labels, wanted)
            elif action == "close":
                kind, trigger = "issue_closed", False
            else:
                kind, trigger = "other", False
            event = _event(
                request,
                provider=self.provider,
                delivery_id=did,
                event=delivery.event or kind_name,
                action=action,
                kind=kind,
                resource=ExternalResourceRef(
                    provider=self.provider,
                    container=path,
                    key=_str(attrs.get("iid")),
                    external_id=f"{path}#{attrs.get('iid')}" if path and attrs.get("iid") else None,
                    url=_url(attrs.get("url")),
                ),
                labels=labels,
                title=_clean(redactor, attrs.get("title"), 1000),
                suggested="import_issue" if trigger else "none",
            )
            return ParsedWebhook(delivery_id=did, event=event)
        if kind_name == "note":
            issue = data.get("issue") if isinstance(data.get("issue"), dict) else {}
            event = _event(
                request,
                provider=self.provider,
                delivery_id=did,
                event=delivery.event or "note",
                action="create",
                kind="comment_created",
                resource=ExternalResourceRef(
                    provider=self.provider, container=path, key=_str(issue.get("iid")), url=_url(issue.get("url"))
                ),
                labels=labels,
                title=_clean(redactor, issue.get("title"), 1000),
                suggested="refresh_status",
            )
            return ParsedWebhook(delivery_id=did, event=event)
        return ParsedWebhook(delivery_id=did, ignored_reason=f"object kind {kind_name or 'unknown'} is not handled")


# ---------------------------------------------------------------------------------------- Jira
class JiraWebhook:
    provider: ClassVar[str] = "jira"

    def verify(self, request: WebhookRequest, secret: Secret, *, settings: Any, now: datetime) -> VerifiedDelivery:
        signature = request.header("x-hub-signature")
        if not signature or not signature.startswith("sha256="):
            raise _fail(self.provider, "missing or malformed X-Hub-Signature")
        if not constant_time_equals(signature, sign_jira(secret.reveal(), request.body)):
            raise _fail(self.provider, "X-Hub-Signature does not match the payload")
        return VerifiedDelivery(
            provider=self.provider,
            delivery_id=_delivery_id(self.provider, request.header("x-atlassian-webhook-identifier")),
            event=None,
        )

    def parse(
        self, request: WebhookRequest, delivery: VerifiedDelivery, *, settings: Any, redactor: Redactor
    ) -> ParsedWebhook:
        data = _json(self.provider, request.body)
        if delivery.delivery_id is None:
            return ParsedWebhook(delivery_id=None)
        did = delivery.delivery_id
        event_name = _str(data.get("webhookEvent")) or ""
        issue = data.get("issue") if isinstance(data.get("issue"), dict) else {}
        fields = issue.get("fields") if isinstance(issue.get("fields"), dict) else {}
        key = _str(issue.get("key"))
        project = key.split("-", 1)[0] if key and "-" in key else None
        allowlist = list(getattr(settings, "projects", []))
        if allowlist and project not in allowlist:
            return ParsedWebhook(delivery_id=did, ignored_reason="Jira project is not in the allowlist")
        labels = [_clean(redactor, lbl, 100) or "" for lbl in fields.get("labels") or [] if isinstance(lbl, str)]
        site = getattr(settings, "site_url", None)
        resource = ExternalResourceRef(
            provider=self.provider,
            container=project,
            key=key,
            external_id=_str(issue.get("id")),
            url=f"{site}/browse/{key}" if site and key else None,
        )
        title = _clean(redactor, fields.get("summary"), 1000)
        if event_name == "jira:issue_created":
            kind: WebhookKind = "issue_opened"
            suggested = "import_issue"
        elif event_name == "jira:issue_updated":
            changelog = data.get("changelog") if isinstance(data.get("changelog"), dict) else {}
            label_items = [
                item
                for item in changelog.get("items") or []
                if isinstance(item, dict) and item.get("field") == "labels"
            ]
            kind = "issue_labeled" if label_items else "issue_updated"
            suggested = "import_issue" if label_items else "none"
        elif event_name == "comment_created":
            kind, suggested = "comment_created", "refresh_status"
        elif event_name == "jira:issue_deleted":
            kind, suggested = "issue_closed", "none"
        else:
            return ParsedWebhook(delivery_id=did, ignored_reason=f"event {event_name or 'unknown'} is not handled")
        event = _event(
            request,
            provider=self.provider,
            delivery_id=did,
            event=event_name,
            action=None,
            kind=kind,
            resource=resource,
            labels=labels,
            title=title,
            suggested=suggested,
        )
        return ParsedWebhook(delivery_id=did, event=event)


# -------------------------------------------------------------------------------------- Linear
class LinearWebhook:
    provider: ClassVar[str] = "linear"

    def verify(self, request: WebhookRequest, secret: Secret, *, settings: Any, now: datetime) -> VerifiedDelivery:
        signature = request.header("linear-signature")
        if not signature:
            raise _fail(self.provider, "missing Linear-Signature")
        if not constant_time_equals(signature.lower(), sign_linear(secret.reveal(), request.body)):
            raise _fail(self.provider, "Linear-Signature does not match the payload")
        data = _json(self.provider, request.body)
        ts_ms = data.get("webhookTimestamp")
        if not isinstance(ts_ms, int | float) or isinstance(ts_ms, bool):
            raise _fail(self.provider, "missing webhookTimestamp")
        timestamp = datetime.fromtimestamp(ts_ms / 1000, tz=UTC)
        _check_timestamp(self.provider, timestamp, now, int(getattr(settings, "webhook_timestamp_tolerance_s", 60)))
        return VerifiedDelivery(
            provider=self.provider,
            delivery_id=_delivery_id(self.provider, request.header("linear-delivery")),
            event=request.header("linear-event") or _str(data.get("type")),
            timestamp=timestamp,
        )

    def parse(
        self, request: WebhookRequest, delivery: VerifiedDelivery, *, settings: Any, redactor: Redactor
    ) -> ParsedWebhook:
        data = _json(self.provider, request.body)
        if delivery.delivery_id is None:
            return ParsedWebhook(delivery_id=None)
        did = delivery.delivery_id
        kind_name = _str(data.get("type")) or delivery.event or ""
        action = _str(data.get("action"))
        payload = data.get("data") if isinstance(data.get("data"), dict) else {}
        if kind_name == "Comment":
            issue = payload.get("issue") if isinstance(payload.get("issue"), dict) else {}
            identifier = _str(issue.get("identifier"))
            team = (identifier.split("-", 1)[0] if identifier and "-" in identifier else None) or _str(
                (issue.get("team") or {}).get("key") if isinstance(issue.get("team"), dict) else None
            )
            title_source = issue.get("title")
        else:
            identifier = _str(payload.get("identifier"))
            team = _str((payload.get("team") or {}).get("key")) if isinstance(payload.get("team"), dict) else None
            if team is None and identifier and "-" in identifier:
                team = identifier.split("-", 1)[0]
            title_source = payload.get("title")
        allowlist = list(getattr(settings, "teams", []))
        if allowlist and team not in allowlist:
            return ParsedWebhook(delivery_id=did, ignored_reason="Linear team is not in the allowlist")
        labels = [
            _clean(redactor, lbl.get("name"), 100) or ""
            for lbl in payload.get("labels") or []
            if isinstance(lbl, dict) and lbl.get("name")
        ]
        resource = ExternalResourceRef(
            provider=self.provider,
            container=team,
            key=identifier,
            external_id=_str(payload.get("id")),
            url=_url(data.get("url") or payload.get("url")),
        )
        if kind_name == "Issue":
            updated_from = data.get("updatedFrom") if isinstance(data.get("updatedFrom"), dict) else {}
            if action == "create":
                kind: WebhookKind = "issue_opened"
                suggested = "import_issue"
            elif action == "update" and "labelIds" in updated_from:
                kind, suggested = "issue_labeled", "import_issue"
            elif action == "update":
                kind, suggested = "issue_updated", "none"
            elif action == "remove":
                kind, suggested = "issue_closed", "none"
            else:
                kind, suggested = "other", "none"
        elif kind_name == "Comment" and action == "create":
            kind, suggested = "comment_created", "refresh_status"
        else:
            return ParsedWebhook(delivery_id=did, ignored_reason=f"event {kind_name or 'unknown'} is not handled")
        event = _event(
            request,
            provider=self.provider,
            delivery_id=did,
            event=kind_name,
            action=action,
            kind=kind,
            resource=resource,
            labels=labels,
            title=_clean(redactor, title_source, 1000),
            suggested=suggested,
        )
        return ParsedWebhook(delivery_id=did, event=event)


# --------------------------------------------------------------------------------------- Slack
class SlackWebhook:
    provider: ClassVar[str] = "slack"

    def verify(self, request: WebhookRequest, secret: Secret, *, settings: Any, now: datetime) -> VerifiedDelivery:
        signature = request.header("x-slack-signature")
        timestamp = request.header("x-slack-request-timestamp")
        if not signature or not signature.startswith("v0=") or not timestamp or not timestamp.isdigit():
            raise _fail(self.provider, "missing or malformed Slack signature headers")
        ts = datetime.fromtimestamp(int(timestamp), tz=UTC)
        _check_timestamp(self.provider, ts, now, int(getattr(settings, "signature_tolerance_s", 300)))
        if not constant_time_equals(signature, sign_slack(secret.reveal(), timestamp, request.body)):
            raise _fail(self.provider, "X-Slack-Signature does not match the payload")
        return VerifiedDelivery(
            provider=self.provider,
            delivery_id=None,
            event=None,
            timestamp=ts,
            extra={"signature_digest": hashlib.sha256(signature.encode()).hexdigest()[:32], "ts": timestamp},
        )

    def parse(
        self, request: WebhookRequest, delivery: VerifiedDelivery, *, settings: Any, redactor: Redactor
    ) -> ParsedWebhook:
        content_type = (request.header("content-type") or "").split(";")[0].strip().lower()
        if content_type == "application/x-www-form-urlencoded":
            return self._parse_form(request, delivery, redactor)
        data = _json(self.provider, request.body)
        kind_name = _str(data.get("type")) or ""
        if kind_name == "url_verification":
            challenge = _str(data.get("challenge")) or ""
            if not challenge or len(challenge) > 200:
                raise _bad_payload(self.provider, "invalid url_verification challenge")
            did = "challenge:" + hashlib.sha256(request.body).hexdigest()[:32]
            event = _event(
                request,
                provider=self.provider,
                delivery_id=did,
                event=kind_name,
                action=None,
                kind="url_verification",
                resource=None,
                labels=[],
                title=None,
            )
            return ParsedWebhook(delivery_id=did, event=event, response_body={"challenge": challenge})
        if kind_name == "event_callback":
            did = _delivery_id(self.provider, _str(data.get("event_id")))
            if did is None:
                return ParsedWebhook(delivery_id=None)
            inner = data.get("event") if isinstance(data.get("event"), dict) else {}
            inner_type = _str(inner.get("type")) or "unknown"
            event = _event(
                request,
                provider=self.provider,
                delivery_id=did,
                event=inner_type,
                action=None,
                kind="chat_event",
                resource=ExternalResourceRef(
                    provider=self.provider, container=_str(data.get("team_id")), key=_str(inner.get("channel"))
                ),
                labels=[],
                title=_clean(redactor, inner.get("text"), 500),
            )
            return ParsedWebhook(delivery_id=did, event=event)
        return ParsedWebhook(
            delivery_id="slack:" + hashlib.sha256(request.body).hexdigest()[:32],
            ignored_reason=f"Slack payload type {kind_name or 'unknown'} is not handled",
        )

    def _parse_form(self, request: WebhookRequest, delivery: VerifiedDelivery, redactor: Redactor) -> ParsedWebhook:
        try:
            form = parse_qs(request.body.decode("utf-8"), keep_blank_values=True, max_num_fields=100)
        except (UnicodeDecodeError, ValueError):
            raise _bad_payload(self.provider, "Slack form body is not valid") from None
        did = f"form:{delivery.extra.get('ts')}:{delivery.extra.get('signature_digest')}"
        if "payload" in form:
            try:
                payload = json.loads(form["payload"][0])
            except ValueError:
                raise _bad_payload(self.provider, "Slack interaction payload is not valid JSON") from None
            kind_name = _str(payload.get("type")) if isinstance(payload, dict) else None
            event = _event(
                request,
                provider=self.provider,
                delivery_id=did,
                event=kind_name or "interaction",
                action=None,
                kind="interaction",
                resource=None,
                labels=[],
                title=None,
            )
            return ParsedWebhook(delivery_id=did, event=event)
        command = form.get("command", [""])[0]
        if command:
            event = _event(
                request,
                provider=self.provider,
                delivery_id=did,
                event="slash_command",
                action=command[:50],
                kind="slash_command",
                resource=ExternalResourceRef(
                    provider=self.provider,
                    container=_str(form.get("team_id", [None])[0]),
                    key=_str(form.get("channel_id", [None])[0]),
                ),
                labels=[],
                title=_clean(redactor, form.get("text", [""])[0], 500),
            )
            return ParsedWebhook(delivery_id=did, event=event)
        return ParsedWebhook(delivery_id=did, ignored_reason="Slack form payload is not handled")


# -------------------------------------------------------------------------------------- Sentry
class SentryWebhook:
    provider: ClassVar[str] = "sentry"

    def verify(self, request: WebhookRequest, secret: Secret, *, settings: Any, now: datetime) -> VerifiedDelivery:
        signature = request.header("sentry-hook-signature")
        if not signature:
            raise _fail(self.provider, "missing Sentry-Hook-Signature")
        if not constant_time_equals(signature.lower(), sign_sentry(secret.reveal(), request.body)):
            raise _fail(self.provider, "Sentry-Hook-Signature does not match the payload")
        timestamp_header = request.header("sentry-hook-timestamp")
        timestamp = None
        if timestamp_header:
            try:
                timestamp = datetime.fromtimestamp(float(timestamp_header), tz=UTC)
            except (ValueError, OverflowError, OSError):
                raise _fail(self.provider, "malformed Sentry-Hook-Timestamp") from None
            _check_timestamp(
                self.provider, timestamp, now, int(getattr(settings, "webhook_timestamp_tolerance_s", 300))
            )
        return VerifiedDelivery(
            provider=self.provider,
            delivery_id=_delivery_id(self.provider, request.header("request-id")),
            event=request.header("sentry-hook-resource"),
            timestamp=timestamp,
        )

    def parse(
        self, request: WebhookRequest, delivery: VerifiedDelivery, *, settings: Any, redactor: Redactor
    ) -> ParsedWebhook:
        data = _json(self.provider, request.body)
        if delivery.delivery_id is None:
            return ParsedWebhook(delivery_id=None)
        did = delivery.delivery_id
        resource_name = delivery.event or ""
        action = _str(data.get("action"))
        payload = data.get("data") if isinstance(data.get("data"), dict) else {}
        if resource_name == "issue":
            issue = payload.get("issue") if isinstance(payload.get("issue"), dict) else {}
            project = _str((issue.get("project") or {}).get("slug")) if isinstance(issue.get("project"), dict) else None
            title_source, key, ext_id = issue.get("title"), _str(issue.get("shortId")), _str(issue.get("id"))
            url = _url(issue.get("web_url") or issue.get("permalink"))
            kind: WebhookKind = "issue_opened" if action == "created" else "issue_updated"
            suggested = "import_issue" if action == "created" else "none"
        elif resource_name in ("event_alert", "error"):
            event_data = payload.get("event") or payload.get("error") or {}
            event_data = event_data if isinstance(event_data, dict) else {}
            project = _str(event_data.get("project")) if not isinstance(event_data.get("project"), dict) else None
            title_source = event_data.get("title")
            ext_id = _str(event_data.get("issue_id"))
            key = ext_id
            url = _url(event_data.get("web_url") or event_data.get("issue_url"))
            kind, suggested = "error_event", "import_issue" if ext_id else "none"
        elif resource_name in ("metric_alert",):
            project, title_source, key, ext_id, url = None, None, None, None, None
            kind, suggested = "alert", "none"
        else:
            return ParsedWebhook(
                delivery_id=did, ignored_reason=f"resource {resource_name or 'unknown'} is not handled"
            )
        allowlist = list(getattr(settings, "projects", []))
        if allowlist and project is not None and project not in allowlist:
            return ParsedWebhook(delivery_id=did, ignored_reason="Sentry project is not in the allowlist")
        event = _event(
            request,
            provider=self.provider,
            delivery_id=did,
            event=resource_name,
            action=action,
            kind=kind,
            resource=ExternalResourceRef(
                provider=self.provider, container=project, key=key, external_id=ext_id, url=url
            ),
            labels=[],
            title=_clean(redactor, title_source, 1000),
            suggested=suggested,
        )
        return ParsedWebhook(delivery_id=did, event=event)


HANDLERS: dict[str, WebhookHandler] = {
    "github": GitHubWebhook(),
    "gitlab": GitLabWebhook(),
    "jira": JiraWebhook(),
    "linear": LinearWebhook(),
    "slack": SlackWebhook(),
    "sentry": SentryWebhook(),
}


__all__ = [
    "HANDLERS",
    "GitHubWebhook",
    "GitLabWebhook",
    "JiraWebhook",
    "LinearWebhook",
    "SentryWebhook",
    "SlackWebhook",
    "WebhookHandler",
    "constant_time_equals",
    "hmac_sha256_hex",
    "sign_github",
    "sign_jira",
    "sign_linear",
    "sign_sentry",
    "sign_slack",
]
