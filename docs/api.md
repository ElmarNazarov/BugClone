# REST API v1

All interfaces — CLI, Web UI, SDKs and the MCP server — use this API. The machine-readable
contract is the OpenAPI document generated from the API and checked into the repository, from
which the SDKs are generated; request and response bodies are the `bugclone_domain.models.api`
types, also exported as JSON Schema in `schemas/`.

* Base path: `/api/v1`. Local default: `http://127.0.0.1:7460/api/v1`.
* JSON (UTF-8) for requests and responses, except multipart uploads, downloads and SSE.
* Remote deployments require TLS; plain HTTP is only accepted on loopback.

## Authentication

| Mode | How |
|---|---|
| Local bootstrap | `bugclone init` writes a short-lived bootstrap token to `~/.bugclone/token`; it is accepted only from loopback clients. |
| Service tokens | `POST /tokens` creates a scoped token (name, scopes, projects, role, expiry). The secret is returned once. |
| Team (OIDC) | `Authorization: Bearer <JWT>`; issuer, audience and JWKS come from `BUGCLONE_OIDC_*`. |

Send tokens as `Authorization: Bearer <token>`. Tokens never appear in URLs, except the short-lived
signed download links described below, and are never logged.

`GET /me` returns the current principal, its kind (`user` or `service`), roles and scopes.

## Errors

Every error uses the same envelope:

```json
{
  "error": {
    "code": "APPROVAL_REQUIRED",
    "message": "External provider access requires project approval",
    "request_id": "0b5f8f0e-5b1c-4c1e-9a43-2f5b8f5a1d10",
    "details": {"approval_id": "apr_01J9Z6Q4K2"}
  }
}
```

| HTTP | Typical `code` | Meaning |
|---|---|---|
| 400 | `INVALID_REQUEST` | Malformed request. |
| 401 | `UNAUTHENTICATED` | Missing, expired or invalid credentials. |
| 403 | `FORBIDDEN`, `POLICY_DENIED`, `APPROVAL_REQUIRED`, `APPROVAL_EXPIRED`, `APPROVAL_SCOPE_MISMATCH` | Not allowed, denied by policy, or a human approval is needed (`details.approval_id`). |
| 404 | `NOT_FOUND` | Not found **or not accessible**; other projects' resources are indistinguishable from missing ones. |
| 409 | `CONFLICT`, `VERSION_CONFLICT`, `IDEMPOTENCY_CONFLICT` | State conflict, stale `If-Match` version, or an idempotency key reused with a different body. |
| 413 | `PAYLOAD_TOO_LARGE` | Upload or body exceeds the limit. |
| 415 | `UNSUPPORTED_MEDIA` | Unsupported or mismatched media type. |
| 422 | `VALIDATION_FAILED`, `SCHEMA_MISMATCH`, `UNSUPPORTED_CONSTRAINT`, `UNSUPPORTED_PROFILE` | Schema or semantic validation failed. |
| 429 | `QUOTA_EXCEEDED`, `BUDGET_EXHAUSTED` | Rate limit, quota or budget reached. |
| 503 | `BACKEND_UNAVAILABLE` | Database, workflow backend or runner unavailable. |
| 500 | `INTERNAL` | Unexpected error; the message is generic and the `request_id` correlates with server logs. |

Messages never contain secrets, raw uploads or dataset values. Quote the `request_id` (also
returned in the `X-Request-ID` header) when reporting problems.

## Idempotency and concurrency

* Mutations that could create duplicates on retry (creating cases, starting runs, retries,
  capsule exports, replays, fix verification, discovery commands) require an idempotency key —
  the `Idempotency-Key` header or the `idempotency_key` body field. Repeating the same request with
  the same key returns the original result; the same key with a different body returns `409
  IDEMPOTENCY_CONFLICT`.
* Updatable resources carry a `version`. `PATCH` requires `If-Match: <version>`; a stale version
  returns `409 VERSION_CONFLICT`.
* Clients must not silently retry non-idempotent requests without a key.

## Pagination

List endpoints use opaque cursors: `?limit=20&cursor=<next_cursor>`. `limit` defaults to 20 and is
capped at 100. Responses are pages:

```json
{"items": [ ... ], "next_cursor": "eyJvIjoyMH0"}
```

`next_cursor` is `null` on the last page. Cursors are opaque and may expire.

## Asynchronous work

Starting a run, a capsule export, a replay, a fix verification or a deletion returns
`202 Accepted` with the resource (for runs a `RunOut` with `status`, `verdict`, `progress`,
`budget`, `waiting_reason`, `pending_approval_id` and `next_poll_seconds`). Poll the resource or
subscribe to events.

## Run events (SSE)

`GET /runs/{id}/events` with `Accept: text/event-stream` streams ordered events:

```text
id: 42
event: stage_progress
data: {"run_id":"run_01J9Z…","seq":42,"event_type":"stage_progress","stage":"reduce","state":"SEARCHING","payload":{"done":12,"total":40},"occurred_at":"2026-12-19T10:15:02Z"}
```

Event types: `stage_started`, `stage_progress`, `status_changed`, `approval_required`,
`input_required`, `candidate_evaluated`, `artifact_ready`, `oracle_completed`, `run_terminal`.
Reconnect with `Last-Event-ID: <seq>` to resume; if the events have expired, read `GET /runs/{id}`
and continue from the latest events. `GET /runs/{id}/events?after=<seq>` returns the same events as
a JSON page for clients without SSE. Payloads contain sanitized data only.

## Approvals

When an action needs a human decision the API answers `403` with `APPROVAL_REQUIRED` and
`details.approval_id`. `GET /approvals/{id}` shows the actor, materials, destinations, expected
effect, plan hash and expiry. `POST /approvals/{id}/decide` accepts the decision together with the
reviewed plan hash; only human principals with `approval:decide` may call it — service principals
and MCP agents never can.

## Uploads and downloads

* `POST /projects/{id}/artifacts` takes `multipart/form-data` with `file`, `role` and optional
  `media_type`. The artifact starts `QUARANTINED` and becomes `VALIDATED` or `REJECTED` after
  validation and scanning.
* `POST /artifacts/{id}/download-link` returns a short-lived signed URL (`url`, `expires_at`)
  served by the API itself; restricted artifacts need `artifact:restricted-read`.

## Endpoints

| Area | Endpoints |
|---|---|
| Health | `GET /healthz` (liveness: `status`, `build_version`), `GET /readyz` (operators only). Both are also served without the prefix. |
| Identity and tokens | `GET /me`; `POST/GET /tokens`, `DELETE /tokens/{id}` |
| Projects | `POST/GET /projects`; `GET/PATCH /projects/{id}`; `POST/GET /projects/{id}/members`, `DELETE /projects/{id}/members/{principal}`; `DELETE /projects/{id}` (202 + `DELETE_PROJECT` approval) |
| Sources | `POST/GET /projects/{id}/sources`, `GET /sources/{id}` |
| Artifacts | `POST /projects/{id}/artifacts`, `GET /artifacts/{id}`, `POST /artifacts/{id}/download-link`, `GET /artifacts/{id}/download` |
| Cases | `POST/GET /projects/{id}/cases`; `GET/PATCH/DELETE /cases/{id}`; `POST/GET /cases/{id}/artifacts`; `POST /cases/{id}/analyze`, `GET /cases/{id}/analysis`; `GET /cases/{id}/observations`, `GET /cases/{id}/hypotheses`; `POST /cases/{id}/plans` |
| Runs | `POST /cases/{id}/runs` (202), `GET /cases/{id}/runs`, `GET /runs/{id}`, `GET /runs/{id}/events`, `POST /runs/{id}/cancel`, `POST /runs/{id}/retry`, `GET /runs/{id}/datasets`, `GET /runs/{id}/oracle-results`, `GET /runs/{id}/report` |
| Approvals | `GET /cases/{id}/approvals`, `GET /approvals/{id}`, `POST /approvals/{id}/decide` |
| Capsules | `POST /runs/{id}/capsules` (202), `GET /capsules/{id}`, `GET /capsules/{id}/manifest`, `POST /capsules/{id}/replays`, `POST /capsules/{id}/verify-fix` |
| GitHub | `POST /integrations/github/issues/import`, `POST /integrations/github/issues/publish` |
| Integrations | `PUT /projects/{id}/integrations/{provider}`, `POST /projects/{id}/integrations/{provider}/test`, `POST /integrations/{provider}/webhooks` (signature verified before processing) |
| Capabilities and adapters | `GET /capabilities`, `GET /adapters`, `POST /adapters/validate` |
| Experiments and fixes | `POST /cases/{id}/experiments`, `GET /experiments/{id}`, `POST /experiments/{id}/cancel`, `GET /cases/{id}/visual-comparison`, `POST /cases/{id}/fix-proposals` |
| Operations | `GET /admin/workers`, `GET /worker-pools`, `GET /worker-pools/{id}/health` |
| Audit | `GET /projects/{id}/audit`, `POST /projects/{id}/audit-exports` |
| Discovery | `POST/GET /projects/{id}/discovery/campaigns`, `GET /discovery/campaigns/{id}`, `POST /discovery/campaigns/{id}/pause`, `…/resume`, `…/cancel`, `GET /discovery/campaigns/{id}/coverage`, `GET /discovery/campaigns/{id}/findings`, `GET /discovery/findings/{id}`, `POST /discovery/findings/{id}/review`, `POST /discovery/findings/{id}/reproduce`, `GET/POST /projects/{id}/invariants`, `GET/POST /projects/{id}/discovery/schedules` |

Permissions per endpoint follow the role and scope model in [Concepts](concepts.md#project-members-and-roles);
the server enforces them regardless of what a client displays.

## Example: start a run

```sh
curl -sS -X POST "$BUGCLONE_API_URL/api/v1/cases/$CASE_ID/runs" \
  -H "Authorization: Bearer $(cat ~/.bugclone/token)" \
  -H "Content-Type: application/json" \
  -H "Idempotency-Key: $(uuidgen)" \
  -d '{"kind": "reproduce", "data_mode": "synthetic_only"}'
```

The response is `202` with the run. If the plan has not been approved yet, the run waits in
`WAITING_APPROVAL` and `pending_approval_id` names the approval to review.

## SDKs

The Python SDK (`BugCloneClient`, async, plus `BugCloneSyncClient`) and the TypeScript SDK (Node and
server-side use only; never ship an admin token to a browser) are generated from and checked
against the OpenAPI contract. They raise typed errors (`ApprovalRequired`, `NotFound`,
`Forbidden`, `Conflict`, `ValidationFailed`, `ServerUnavailable`) and never retry non-idempotent
calls silently.

```python
client = BugCloneClient(base_url="http://127.0.0.1:7460", token=token)
case = await client.create_case(project_id, title, expected, observed, source_id)
job = await client.start_run(case.id, data_mode="synthetic_only", idempotency_key=key)
async for event in client.events(job.id, from_sequence=0):
    ...
report = await client.get_report(job.id)
```
