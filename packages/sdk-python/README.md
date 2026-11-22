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
| Coverage | One typed method per REST v1 endpoint: health, identity, tokens, projects and members, sources, artifacts (multipart upload, signed download, project list), cases, analysis, plans, runs (case and project lists), events, datasets, oracle results, reports, approvals (case list, project inbox), capsules (request, manifest, replay, verify-fix, download), GitHub import/publish, integrations (configure, list, show, delete, test, report publication, publications) and webhooks, workers and pools, audit and audit export, capabilities, adapters (list, validate with trust evidence), experiments (create, list, get, cancel, wait), visual comparison (expected/actual/masks/threshold), fix proposals (create, list, get, reject, draft-PR request, wait), discovery campaigns, findings, coverage, review, reproduction, invariants and schedules. A test fails if a public method is not covered by the endpoint table, and `tests/test_real_api.py` drives every wave-2 route against the real `bugclone_api` app. |
| Types | Requests and responses use `bugclone_domain.models.api` DTOs. Shapes the API serves that the domain does not publish yet are typed in `bugclone_sdk.models` (see "Contract gaps"). A response that does not match raises `InvalidResponse` (`SCHEMA_MISMATCH`); the validation summary never includes payload values. |
| Errors | The `{"error": {...}}` envelope becomes a typed exception: `ApprovalRequired` (`.approval_id`), `ApprovalInvalid`, `PolicyDenied`, `Forbidden`, `Unauthenticated`, `NotFound`, `Conflict`, `IdempotencyConflict`, `VersionConflict`, `Gone`, `ValidationFailed`, `PayloadTooLarge`, `UnsupportedMedia`, `RateLimited`, `BudgetExhausted`, `ServerError`, `ServerUnavailable`, `ConnectionFailed`. Each one also subclasses the matching `bugclone_domain.errors` class. Every error carries `status_code`, `code`, `request_id`, `details` and `retry_after`. |
| Retries | Exponential backoff with jitter (`RetryPolicy`, 3 retries by default). Idempotent requests are retried on connect errors, read errors, 429, 502, 503 and 504. Non-idempotent requests are retried only when the server certainly did not process them: connect errors, 429 and 503. `Retry-After` is honoured. `BudgetExhausted` is never retried. All attempts share one `X-Request-ID`. |
| Idempotency | Every POST, PUT, PATCH and DELETE sends an `Idempotency-Key`. The key is generated when you do not pass one, reused across retries, and mirrored into DTO `idempotency_key` fields such as `RunCreate`, `CapsuleCreate` and `CampaignCreate`. |
| SSE | `stream_events()` / `events()` follow `GET /runs/{id}/events`. On reconnect they send `Last-Event-ID`, drop duplicate sequence numbers and honour `retry:`. Reconnects are bounded. When the resume cursor has expired (409/410), or the stream of a terminal run closes early, they catch up through `?after=N&limit=1000`, page by page until `next_cursor` is empty. A JSON response is polled instead. Iteration ends at `run_terminal`. |
| Pagination | List endpoints take `limit`/`cursor` and return `Page[T]`. Members, tokens, case artifacts, case approvals and run events return `ListPage[T]`: a plain `list` of one page that also carries `next_cursor`, so existing callers keep iterating a list. `client.paginate(client.list_cases, project_id)` works with both, yields every item and stops if the server repeats a cursor. Run events page by sequence number (`limit` 1..1000, `next_cursor` is the last `seq`). |
| Waiting | `wait_for_run`, `wait_for_capsule`, `wait_for_campaign`, `wait_for_experiment` and `wait_for_fix_proposal` poll (runs use the server hint `next_poll_seconds`) and accept an optional `timeout`. On expiry they raise `WaitTimeout`, a `TimeoutError` carrying `resource`, `resource_id`, `timeout`, `last_status` and the last polled DTO in `last`; nothing is cancelled on the server. |
| Downloads | `create_download_link` returns the signed link resolved to an absolute URL on the API origin (the API serves a server-relative `/api/v1/...?token=` path; `resolve_link()` does the same for any link). Files are streamed to `<dest>.part` and then renamed. Size is capped (`max_bytes`) and nothing is overwritten unless asked. `download_artifact_prefix(id, max_bytes)` returns `(prefix, truncated)` and stops reading at the cap (for previews such as the MCP artifact resource). A link to another origin is refused, so the capability token never goes to another host. |

## Configuration

| Setting | Source (first wins) |
|---|---|
| API URL | `base_url` argument, then `BUGCLONE_API_URL`, then `http://127.0.0.1:7460`. A trailing `/api/v1` is accepted and stripped. |
| Token | `token` argument, then `BUGCLONE_TOKEN`, then `{BUGCLONE_HOME}/token` (`BUGCLONE_HOME` defaults to `~/.bugclone`). |
| Plain HTTP | Allowed only to loopback hosts. Anything else needs `allow_insecure_http=True` or `BUGCLONE_ALLOW_INSECURE_HTTP=1`. |
| TLS | Certificates are always validated. Pass a CA bundle path as `verify=` for private CAs; `verify=False` is refused. |

## Development

```bash
uv run python -m pytest packages/sdk-python      # unit (respx) + real-API suite (bugclone_api in-process)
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
- **Flexible list shapes.** Endpoints that serve plain arrays (workers, pools, adapters, integrations)
  return `list[T]`; paged endpoints accept either a `Page` object or a JSON array.
- **`ListPage` instead of breaking return types.** Members, tokens, case artifacts, case approvals and
  run events used to return `list[T]`. The API now pages them, so they return `ListPage[T]` (a `list`
  subclass with `next_cursor`): scripts that iterate or index the result keep working, and
  `paginate()` walks every page. Without `limit` the server default page size applies (100 events,
  20 items elsewhere), so one call no longer silently means "everything".
- **Case approvals filter client-side.** `GET /cases/{id}/approvals` has no status filter; the SDK
  filters the returned page by effective status and keeps the server cursor. `list_project_approvals`
  filters on the server (`status`, `approval_type`).
- **`reproduce_finding` returns `FindingOut`.** That is what the API serves (202): the finding with
  its `case_id`. The reviewed plan then waits for a human `LAUNCH_PLAN` approval on that case, which
  `list_case_approvals(case_id, status="PENDING")` shows.
- **Typed waits.** `WaitTimeout` subclasses the built-in `TimeoutError` (not `BugCloneAPIError`: no
  request failed), so `except TimeoutError` keeps working and the CLI maps it to exit code 13.
- **Download links are absolute.** `DownloadLinkOut.url` from the SDK is always absolute on the API
  origin (`base_url` + the server path, which already contains `/api/v1`).
- **Status strings are normalised.** Fix proposal and publication `status` filters are upper-cased
  (the API compares upper-case values); enum filters accept the enum or its value.
- **Uploads re-read their source on retry.** A path or seekable file is re-read for every attempt.
  A non-seekable stream is sent once and never retried.
- **`stream_events(follow=False)`** returns when the server closes the stream. The default follows
  the run until it is terminal.

## Contract gaps

Closed in 0.9 (wave 2): `MeOut`, `AuditExportOut`, `FindingReproduceOut` and `WebhookAck` are
published by `bugclone_domain.models.api`; `from bugclone_sdk import MeOut` (and the other three)
re-exports the domain classes. `deliver_webhook` returns `WebhookAck(status="accepted")` for an empty
body and for provider-specific bodies such as Slack's `{"ok": true}`.

Still open (wave 3). The API serves these shapes but the domain does not publish them, so the SDK
types them in `bugclone_sdk.models` (lenient responses, strict requests). Each should move to
`packages/domain` (and `schemas/api`) and then be re-exported here:

| SDK model | API shape | Gap |
|---|---|---|
| `CapsuleManifestOut` | `GET /capsules/{id}/manifest` → `{manifest_hash, manifest}` | No shared envelope DTO. |
| `FixProposalRecord` | `/fix-proposals` responses | Domain `FixProposalOut.status` lacks `PENDING`/`FAILED` and the fields `files_artifact_id`, `max_context_files`, `created_at`, `finished_at`; the SDK keeps `status` an open string. |
| `PullRequestCreate` | `POST /fix-proposals/{id}/pull-request` body | Not shared. |
| `IntegrationPublishRequest`, `IssueCommentTarget`, `CheckRunTarget`, `ChatMessageTarget` | `POST /projects/{id}/integrations/{provider}/publish` body | Targets live in `bugclone_integrations`, which a client must not depend on. |
| `PublicationOut` | `/projects/{id}/publications`, `/publications/{id}` | Not shared. |
| `AdapterValidationOut` | `POST /adapters/validate` (200/202) | Domain `AdapterOut` lacks the trust fields and `approval_id`. |

Other known differences:

- `POST /discovery/findings/{id}/reproduce` returns `FindingOut` (202), not the published
  `FindingReproduceOut`; the SDK follows the API. `FindingReproduceOut` stays re-exported for
  compatibility but no method returns it.
- `GET /cases/{id}/approvals` ignores a `status` query; see "Decisions".
- `POST /integrations/{provider}/webhooks` answers `{accepted, status, receipt_id, delivery_id}` plus
  provider keys; the SDK decodes it as the lenient `WebhookAck`.

## Cross-package requests

- **bugclone-domain:** publish the shapes in the table above in `bugclone_domain.models.api` (and
  regenerate `schemas/`), so this package, the TypeScript SDK and the MCP server re-export one DTO each.
- **bugclone-api:** serve `FindingReproduceOut` from `POST /discovery/findings/{id}/reproduce` (or add
  the plan id and its `LAUNCH_PLAN` approval id to the response), and honour `status` (plus an
  `approval_type`) on `GET /cases/{id}/approvals`.
- **Root `pyproject.toml` / `uv.lock`:** declare `bugclone-api`, `uvicorn` and `pillow` in this
  package's dev dependency group; `tests/test_real_api.py` relies on `uv sync --all-packages` today and
  skips itself (`importorskip`) when they are absent.
- **benchmarks/runner:** the stack backend reads only the first page of run events; use `paginate`
  (or `limit=1000`) now that the route pages.

## Limitations

- The SSE client reconnects at most `max_reconnects` times in a row (default 10). Each successfully
  received event resets the counter.
- Downloads are capped at 512 MiB by default (`max_bytes`).
