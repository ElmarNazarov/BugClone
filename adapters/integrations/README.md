# bugclone-integrations

`bugclone_integrations` connects BugClone to external trackers, chat and observability systems.
It is an async library built on `httpx`. It depends only on `bugclone-domain`, `pydantic` and `httpx`;
`keyring` is an optional extra.

| Area | What it does |
| --- | --- |
| Issue import | GitHub, GitLab, Jira Cloud (REST v3, ADF) and Linear (GraphQL) issues become a `CaseDraft` (a `CaseCreate` plus evidence links and provenance). Attachments are never downloaded during import. |
| Attachment fetch | `client.fetch_attachment(...)` downloads one evidence link only with a `FETCH_PRIVATE_REPO` approval bound to that exact URL. It allows only provider hosts, enforces a 25 MiB cap, an image/text/archive media allowlist and no redirects. |
| Publishing | `Publisher.prepare(...)` renders a sanitized preview and its `spec_hash`. `Publisher.publish(preview, approval=..., client=...)` sends exactly that payload after validating and consuming the approval. Supported targets: issue/MR comments (GitHub, GitLab, Jira, Linear), GitHub check runs, GitHub draft pull requests and Slack messages. |
| Observability import | Sentry issues and latest events are turned into a sanitized event document plus observations. Jaeger/Tempo trace JSON and OTLP JSON are parsed into `TraceDocument` plus observations (summary, error spans, slowest span). |
| Webhooks | `WebhookDispatcher` is framework-agnostic: it verifies the signature, then claims the delivery id, then parses and returns a `NormalizedWebhookEvent`. Covers GitHub, GitLab, Jira, Linear, Slack and Sentry. A webhook never starts a run; every event carries `requires_approval_to_run=True`. |
| Registry | `get_integration(provider)` returns an `IntegrationDescriptor`: settings model, `AdapterManifest`, `CapabilityReport`s, config validation and a client factory. `capability_matrix()` returns the support table below. |

## Public API (selection)

```python
from bugclone_integrations import (
    get_integration,
    validate_integration_config,
    integration_out,
    capability_matrix,
    Publisher,
    ReportDocument,
    report_document_from_report,
    IssueCommentTarget,
    CheckRunTarget,
    PullRequestTarget,
    PullRequestProposal,
    FileChange,
    ChatMessageTarget,
    DefaultRedactor,
    ChainedRedactor,
    ScanFunctionRedactor,
    DefaultSecretResolver,
    SecretRef,
    WebhookDispatcher,
    InMemoryDeliveryStore,
    import_trace_file,
    import_sentry_event,
)

descriptor = get_integration("github")  # IntegrationNotFoundError for unknown providers
settings = validate_integration_config("github", config)  # rejects secrets pasted into settings
async with descriptor.client(config, project_id=project_id, secrets=DefaultSecretResolver()) as gh:
    draft = await gh.import_case(GithubIssueImport(project_id=project_id, repo="acme/shop", issue_number=42))
    # draft.case is a CaseCreate; draft.evidence lists links (not downloaded)

publisher = Publisher(redactor=DefaultRedactor())  # inject ledger/receipt stores backed by the DB
preview = publisher.prepare(
    project_id=project_id,
    target=IssueCommentTarget(provider="github", container="acme/shop", item="42"),
    idempotency_key="run_1:comment",
    document=report_document_from_report(report),
)
# -> show preview.body to a human, create an ApprovalRecord (PUBLISH_ISSUE) with scope
#    preview.approval_scope(); after approval:
receipt = await publisher.publish(preview, approval=approval_record, client=gh)
```

Errors are typed. All of them derive from `IntegrationError`, a subclass of `bugclone_domain.errors.BugCloneError`
that carries an `ErrorCode`, the provider, the operation and remediation text:

- `IntegrationAuthError`, `IntegrationScopeError`, `IntegrationNotFoundError`, `IntegrationConflictError`
- `RateLimitedError` (with `retry_after_s`), `IntegrationUnavailableError`, `IntegrationResponseError`
- `IntegrationValidationError`, `IntegrationPolicyError`, `UnsupportedOperationError`
- `PublishApprovalError`, `PublishBlockedError`, `SecretResolutionError`
- `WebhookVerificationError`, `WebhookPayloadError`, `PayloadTooLargeError`

Error messages never contain secrets, tokens, raw bodies or dataset values.

## Security model

- **Secrets are references only.** Supported forms: `env:NAME` (or a bare `NAME`), `file:/path` (the first line of
  a small file) and `keyring:name` (needs the `keyring` extra). `Secret` hides its value in `repr`/`str`.
  `validate_integration_config` scans `settings` with the redactor. It rejects tokens, credentials in URLs,
  sensitive field names and high-entropy values, and it rejects literal secrets passed as `secret_ref`.
- **Publishing needs an approval.** `Publisher` is the only outbound write path. Client `deliver()` methods refuse
  to run without the publisher's internal authorization token. The approval is validated before anything is sent:
  status `APPROVED` with a recorded approver, not expired, an intact `scope_hash`, the right project and approval
  type, and a scope that covers the provider, destination, action and `spec_hash` of the exact rendered payload. Single-use approvals are consumed
  before sending and released again only when the provider certainly did not apply the write.
- **Only sanitized content is sent.** Reports are rendered from a `ReportDocument` (facts, not raw evidence). The
  rendered body (Markdown, Jira ADF or Slack blocks) is redacted, then checked as a fixed point: redacting it
  again must change nothing. Content with a canary token or a private key is blocked (`PublishBlockedError`).
  Markdown control characters and mentions are escaped; link URLs must be https with no credentials or query
  secrets.
- **Redaction is injectable.** Any object with `redact(text) -> RedactionResult` works. `DefaultRedactor` is
  conservative: tokens of known providers, JWTs, private keys, canary tokens, credentials and secret query values
  in URLs, authorization and cookie headers, `secret=value` pairs, sensitive JSON field names, high-entropy
  strings, e-mail addresses, phone numbers, IP addresses and Luhn-valid card numbers. The PII rules can be
  switched off individually. `ChainedRedactor` composes redactors, and `ScanFunctionRedactor` adapts an external scanner (for
  example the `bugclone_privacy` scanner when present).
- **HTTP.** Clients use `trust_env=False` (no ambient proxies or netrc) and follow no redirects. Timeouts are
  bounded and https is required; plain http is allowed only for loopback or with an explicit
  `allow_insecure_http`. Retries with jittered exponential backoff apply only to idempotent requests (or POSTs
  with an idempotency key) and honour `Retry-After` and `X-RateLimit-Reset` up to a cap. After that a
  `RateLimitedError` is raised.
- **Allowlists.** Writes need a repository, project, team or channel allowlist. Imports outside the allowlist are
  rejected when one is configured. Fix pull requests are always drafts (`PullRequestTarget.draft` is
  `Literal[True]`). They never touch `.git/` or `.github/workflows/`, and their head branch must be new: an
  existing branch is never overwritten.
- **Webhooks.** Verification uses a constant-time comparison:
  - GitHub: `X-Hub-Signature-256` HMAC-SHA256.
  - GitLab: `X-Gitlab-Token`.
  - Jira: `X-Hub-Signature` HMAC-SHA256.
  - Linear: `Linear-Signature` HMAC-SHA256 plus a `webhookTimestamp` tolerance.
  - Slack: `v0` signing secret plus an `X-Slack-Request-Timestamp` tolerance.
  - Sentry: `Sentry-Hook-Signature` HMAC-SHA256 plus a `Sentry-Hook-Timestamp` tolerance.

  Verification happens before parsing, and bodies over 5 MiB are rejected. Replay protection claims the delivery
  id per project in a `DeliveryStore` (TTL 7 days); duplicates get a `200 duplicate` reply and are not re-emitted.
  A provider must be opted in (`enabled` plus `webhook_secret_ref`).

## Providers and minimal token scopes

| Provider | Secret | Minimal scopes |
| --- | --- | --- |
| GitHub | fine-grained PAT or GitHub App installation token | Import: Metadata read + Issues read. Comment: Issues write. Check run: Checks write (GitHub Apps only). Draft PR: Contents write + Pull requests write. |
| GitLab | project/group access token (`PRIVATE-TOKEN`) or OAuth bearer | Import: `read_api`. Notes: `api` with the Reporter role. |
| Jira Cloud | API token + account e-mail (basic) or OAuth bearer | OAuth: `read:jira-work` for import, `write:jira-work` for comments. API token: Browse Projects and Add Comments permissions. |
| Linear | API key or OAuth bearer | OAuth: `read` for import, `comments:create` for comments. |
| Slack | incoming-webhook URL, or bot token for `chat.postMessage` | Bot: `chat:write`, and the bot must be a member of the allowlisted channels. Inbound: signing secret. |
| Sentry | auth token (bearer) | `org:read`, `project:read`, `event:read`. |
| Jaeger / Tempo | none, or bearer token for a protected gateway | read-only query API (`/api/traces/{id}`). |
| OTLP JSON | none (file import) | n/a |

## Capability matrix

`S` = supported, `-` = unsupported (returns `UnsupportedOperationError` with remediation). Nothing here is marked
live-verified (see Limitations).

| Feature | github | gitlab | jaeger | jira | linear | otlp | sentry | slack | tempo |
| --- | --- | --- | --- | --- | --- | --- | --- | --- | --- |
| import_issue | S | S | - | S | S | - | S | - | - |
| import_comments | S | S | - | S | S | - | - | - | - |
| evidence_links | S | S | - | S | S | - | S | - | - |
| attachment_download | S | S | - | S | S | - | - | - | - |
| publish_comment | S | S | - | S | S | - | - | - | - |
| publish_check_run | S | - | - | - | - | - | - | - | - |
| create_pull_request | S | - | - | - | - | - | - | - | - |
| chat_notification | - | - | - | - | - | - | - | S | - |
| inbound_webhook | S | S | - | S | S | - | S | S | - |
| import_events | - | - | - | - | - | - | S | - | - |
| import_traces | - | - | S | - | - | S | - | - | S |
| connection_test | S | S | S | S | S | - | S | S | S |

## Limitations

- **No live verification.** Every provider is tested against recorded HTTP behaviour with `respx` and an autouse
  guard that blocks real sockets. `integration_out(...).live_verified` is always `False`, and manifests report
  `tested_versions["live_verified"] = "false"`.
- GitLab merge requests, Jira/Linear "pull requests" and check runs outside GitHub are unsupported. Fix proposals
  are GitHub draft pull requests only.
- In incoming-webhook mode, Slack `test_connection` only checks the URL format. It does not post a test message.
- Attachments are only fetched from the provider's own hosts: the configured API or site host, GitHub's
  user-content hosts plus `attachment_hosts`, and `uploads.linear.app`. Other URLs found in issue text are
  recorded as evidence links and never fetched.
- Imported issue text stays `REPORTED`/`UNCERTAIN` evidence; BugClone never treats it as confirmed.
- The in-memory ledger, receipt and delivery stores are process-local. A multi-process deployment must inject
  database-backed implementations (see Contract gaps).
- The GitHub Action (`integrations/github-action`) is tested with a fake CLI and has not run on a live runner.

## Decisions

- **Approval types.** The specification's "GITHUB_PUBLISH approval" maps to `ApprovalType.PUBLISH_ISSUE`, which
  covers comments and check runs on every tracker and Slack messages. Fix pull requests need
  `CREATE_PULL_REQUEST`. Attachment downloads need `FETCH_PRIVATE_REPO`, bound to the exact attachment URL and
  digest scope via `attachment_fetch_scope`.
- **Binding.** The approval scope binds the provider, the destination, the action and a `spec_hash` (SHA-256 of
  the canonical rendered payload). Any change after preview invalidates the approval.
- **Consume before send.** Single-use approvals are consumed atomically before the request. They are released
  only on errors where the provider refused the write: auth, scope, not found, validation, policy, conflict,
  rate limit or unsupported. Ambiguous failures (5xx, timeouts, malformed responses) keep the approval consumed,
  so a write is never repeated without a new review.
- **Idempotency.** Receipts are keyed by destination and idempotency key. A retry with the same key and the same
  payload returns the stored receipt; a different payload raises `IntegrationConflictError`. Comments carry a
  hidden `bugclone:publish:<id>` marker. Updates touch only comments that this integration's own account authored.
- **Pull requests.** They are always drafts on a new head branch that differs from the base branch. Workflow
  files are denied, and existing branches are never overwritten. If a later step fails, the branch that was just
  created is deleted again.
- **HTTP.** `trust_env=False` and no redirects. Allowlists are required for every write. Rate limits are retried
  only within a bounded budget.
- **Webhook opt-in.** A provider receives webhooks only when `webhook_secret_ref` is configured. A missing
  delivery id is a payload error, never a silent accept.
- **Rendering.** Untrusted text in Markdown has HTML, link/image brackets and `@` mentions neutralised. Code and
  log excerpts are fenced with a fence longer than any backtick run inside them. ADF and Slack output is
  built from structured blocks, never from user Markdown. ADF link hrefs are kept as text on import, so evidence
  links survive.
- **Sentry and traces.** Both are normalised into fixed, allowlisted document schemas
  (`bugclone.sentry-event.sanitized.v1`, `TraceDocument`). Query strings, headers, cookies, user data and unknown
  attributes are dropped before observations are created.

## Contract gaps

`bugclone_domain` has no shared contract for the following, so they are defined locally (in
`bugclone_integrations.models`, `.publisher`, `.webhooks` and `.settings`):

- Evidence and import models: `EvidenceLink`, `ExternalIssue`, `CaseDraft`, `ImportProvenance`, `SourceHint`.
- Publishing models: `ReportDocument`, `PublishPayload`, `PublishPreview`, `PublishReceipt`, `PullRequestTarget`,
  `PullRequestProposal` and `FileChange`. Since contracts 0.11 `IssueCommentTarget`, `CheckRunTarget` and
  `ChatMessageTarget` (and the `GITHUB_REPO_RE`, `GITLAB_PATH_RE`, `JIRA_KEY_RE`, `LINEAR_ID_RE` patterns) live
  in `bugclone_domain.models.integrations` with the same wire form and validation; `publisher` re-exports them,
  and the API request body is the domain `IntegrationPublishRequest`.
- Delivery and webhook models: `DeliveryResult`, `FetchedAttachment`, `NormalizedWebhookEvent`, `WebhookOutcome`.
- Provider settings models: `GitHubSettings`, `GitLabSettings`, `JiraSettings`, `LinearSettings`,
  `SlackSettings`, `SentrySettings`, `TraceBackendSettings`, `OtlpFileSettings`.
- `ApprovalType` has no dedicated members for check runs, chat messages, tracker comments outside GitHub or
  attachment downloads. `PUBLISH_ISSUE` and `FETCH_PRIVATE_REPO` are reused (see Decisions).
- There is no persistence contract for `ApprovalLedger.consume/release`, `PublishReceiptStore` or `DeliveryStore`.
  The API should back them with the `approvals` and `webhook_receipts` tables.

## Development

```bash
uv run --no-sync pytest adapters/integrations -q
uv run ruff check adapters/integrations integrations/github-action
uv run ruff format --check adapters/integrations integrations/github-action
```

The tests also cover the GitHub Action helper script (`tests/test_github_action.py`), because the root pytest
`testpaths` do not include `integrations/`.
