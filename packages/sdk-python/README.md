# bugclone-sdk

Typed Python client for the BugClone REST API v1 (Master spec §10.1, §10.3; REST table in the
implementation guide §7).

```python
from bugclone_sdk import BugCloneClient, ApprovalRequired

async with BugCloneClient() as client:  # BUGCLONE_API_URL, BUGCLONE_TOKEN or {BUGCLONE_HOME}/token
    project = await client.create_project(name="shop")
    case = await client.create_case(
        project.id, "Overshipment", expected="shipped <= ordered", observed="Shipped 18 / Ordered 15"
    )
    artifact = await client.upload_artifact(project.id, "screenshot.png", role="screenshot")
    await client.attach(case.id, artifact.id)
    run = await client.start_run(case.id, data_mode="synthetic_only")
    async for event in client.events(run.id, from_sequence=0):
        print(event.seq, event.event_type)
    report = await client.get_report(run.id)
    try:
        capsule = await client.request_capsule(run.id)
    except ApprovalRequired as exc:
        print("a human must approve", exc.approval_id)
```

`BugCloneSyncClient` has exactly the same methods without `await` (`with BugCloneSyncClient() as c:`).

## Features

| Area | Behaviour |
|---|---|
| Coverage | One typed method per REST v1 endpoint: health, identity, tokens, projects and members, sources, artifacts (multipart upload, signed download), cases, analysis, plans, runs, events, datasets, oracle results, reports, approvals, capsules (request, manifest, replay, verify-fix, download), GitHub import/publish, integrations and webhooks, workers and pools, audit and audit export, capabilities, adapters, experiments, visual comparison, fix proposals, discovery campaigns, findings, coverage, invariants and schedules. A test fails if a public method is not covered by the endpoint table. |
| Types | Requests and responses use `bugclone_domain.models.api` DTOs. A response that does not match raises `InvalidResponse` (`SCHEMA_MISMATCH`); the validation summary never includes payload values. |
| Errors | The `{"error": {...}}` envelope becomes a typed exception: `ApprovalRequired` (`.approval_id`), `ApprovalInvalid`, `PolicyDenied`, `Forbidden`, `Unauthenticated`, `NotFound`, `Conflict`, `IdempotencyConflict`, `VersionConflict`, `Gone`, `ValidationFailed`, `PayloadTooLarge`, `UnsupportedMedia`, `RateLimited`, `BudgetExhausted`, `ServerError`, `ServerUnavailable`, `ConnectionFailed`. Each one also subclasses the matching `bugclone_domain.errors` class. Every error carries `status_code`, `code`, `request_id`, `details` and `retry_after`. |
| Retries | Exponential backoff with jitter (`RetryPolicy`, 3 retries by default). Idempotent requests are retried on connect errors, read errors, 429, 502, 503 and 504. Non-idempotent requests are retried only when the server certainly did not process them: connect errors, 429 and 503. `Retry-After` is honoured. `BudgetExhausted` is never retried. All attempts share one `X-Request-ID`. |
| Idempotency | Every POST, PUT, PATCH and DELETE sends an `Idempotency-Key`. The key is generated when you do not pass one, reused across retries, and mirrored into DTO `idempotency_key` fields such as `RunCreate`, `CapsuleCreate` and `CampaignCreate`. |
| SSE | `stream_events()` / `events()` follow `GET /runs/{id}/events`. On reconnect they send `Last-Event-ID`, drop duplicate sequence numbers and honour `retry:`. Reconnects are bounded. When the resume cursor has expired (409/410) they catch up through `?after=N`. A JSON response is polled instead. Iteration ends at `run_terminal`. |
| Pagination | List endpoints return `Page[T]`. `client.paginate(client.list_cases, project_id)` yields every item, and stops if the server repeats a cursor. |
| Waiting | `wait_for_run`, `wait_for_capsule` and `wait_for_campaign` poll with the server hint (`next_poll_seconds`) and accept an optional `timeout`, which raises `TimeoutError`. |
| Downloads | Files are streamed to `<dest>.part` and then renamed. Size is capped (`max_bytes`) and nothing is overwritten unless asked. A signed link is followed only on the API's own origin, so the bearer token never goes to another host. |

## Configuration

| Setting | Source (first wins) |
|---|---|
| API URL | `base_url` argument, then `BUGCLONE_API_URL`, then `http://127.0.0.1:7460`. A trailing `/api/v1` is accepted and stripped. |
| Token | `token` argument, then `BUGCLONE_TOKEN`, then `{BUGCLONE_HOME}/token` (`BUGCLONE_HOME` defaults to `~/.bugclone`). |
| Plain HTTP | Allowed only to loopback hosts. Anything else needs `allow_insecure_http=True` or `BUGCLONE_ALLOW_INSECURE_HTTP=1`. |
| TLS | Certificates are always validated. Pass a CA bundle path as `verify=` for private CAs; `verify=False` is refused. |

## Development

```bash
uv run pytest packages/sdk-python
uv run python packages/sdk-python/tools/generate_sync.py          # regenerate sync.py after editing client.py
uv run python packages/sdk-python/tools/generate_sync.py --check  # drift check (also a test)
```

## Decisions

- **Generated sync client.** `sync.py` is generated from `client.py` by an AST script, so the two
  clients cannot drift. A test checks the generated file and compares every signature.
- **Private event loop for sync calls.** `BugCloneSyncClient` runs the async client on its own
  event loop thread (an anyio blocking portal). It therefore also works inside Jupyter or any code
  that already has a running loop.
- **`readyz()` never raises on 503.** A 503 response carrying `ReadyOut` is returned as
  `ready=False`, so callers can show which dependencies are down.
- **DELETE returns the approval.** `DELETE /projects/{id}` and `DELETE /cases/{id}` return the
  `ApprovalOut` from the 202 response, because deletion always needs a human approval (§10.1).
- **Approval decisions.** `decide_approval` exists for parity, but the CLI only calls it
  after an interactive review. The server rejects decisions made by service principals.
- **Flexible list shapes.** List endpoints whose shape §7 does not fix (members, tokens, workers,
  pools, adapters, run events, case artifacts) accept either a JSON array or a `Page` object.
- **Uploads re-read their source on retry.** A path or seekable file is re-read for every attempt.
  A non-seekable stream is sent once and never retried.
- **`stream_events(follow=False)`** returns when the server closes the stream. The default follows
  the run until it is terminal.

## Contract gaps

Closed in 0.9 (wave 2): `MeOut`, `AuditExportOut`, `FindingReproduceOut` and `WebhookAck` are now
published by `bugclone_domain.models.api` (and `schemas/api`). The local lenient copies in
`bugclone_sdk.models` were removed; `from bugclone_sdk import MeOut` (and the other three) re-exports
the domain classes. `deliver_webhook` returns `WebhookAck(status="accepted")` for an empty body and
for provider-specific bodies such as Slack's `{"ok": true}`.

Still open, documented as assumptions:

- `FindingReproduceOut.status` is an open string (`QUEUED`, `WAITING_APPROVAL`, `DEDUPLICATED`)
  until the reproduce endpoint ships in the API.
- The 202 body of `DELETE /projects/{id}` and `DELETE /cases/{id}` is assumed to be `ApprovalOut`.
- `POST /cases/{id}/plans` is assumed to return `AnalysisOut`, holding the accepted plan and the
  pending approval.
- `POST /integrations/github/issues/publish` is assumed to return the `PUBLISH_ISSUE` `ApprovalOut`.

## Limitations

- The SSE client reconnects at most `max_reconnects` times in a row (default 10). Each successfully
  received event resets the counter.
- Downloads are capped at 512 MiB by default (`max_bytes`).
