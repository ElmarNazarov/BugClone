# bugclone-mcp

The BugClone MCP server (Master spec §10.4, §19.4, §21.8; FR-41, FR-47). It lets coding agents (Claude Code,
Cursor, any MCP client) create bug cases, attach evidence, start reproduction runs, read reports and request
capsules. It is a **thin, policy-respecting client of the REST API**: every call goes through
`bugclone_sdk.BugCloneClient` with the caller's own token, so authorization, project scoping, quotas, approvals
and the audit log stay in the API. The MCP server never touches the database, the artifact store or Docker.

Import name `bugclone_mcp`, built on the official `mcp` Python SDK (lowlevel `Server`).

## Running

```bash
# stdio (local agents): token from BUGCLONE_TOKEN or {BUGCLONE_HOME}/token, never from argv
uv run python -m bugclone_mcp serve --transport stdio

# Streamable HTTP on loopback (default 127.0.0.1:7462, path /mcp); each request carries its own bearer token
uv run python -m bugclone_mcp serve --transport streamable-http --port 7462

# Contract dump (tools, resources, templates, prompts as JSON) and version
uv run python -m bugclone_mcp schema
uv run python -m bugclone_mcp version
```

`--transport http` is accepted as an alias of `streamable-http` (the CLI's `bugclone mcp serve --transport http`).
Other `serve` options: `--host`, `--port`, `--home`, `--allowed-origin` (repeatable), `--allowed-host`
(repeatable), `--public-url`, `--max-body-bytes`, `--max-output-bytes`, `--stateless`, `--json-response`,
`--tls-certfile/--tls-keyfile`, `--log-level`. There is deliberately **no** `--token` option.

Client configuration examples:

```json
{ "mcpServers": { "bugclone": {
    "command": "uv", "args": ["run", "python", "-m", "bugclone_mcp", "serve", "--transport", "stdio"],
    "env": { "BUGCLONE_API_URL": "http://127.0.0.1:7460" } } } }
```

```json
{ "mcpServers": { "bugclone": {
    "type": "http", "url": "http://127.0.0.1:7462/mcp",
    "headers": { "Authorization": "Bearer ${BUGCLONE_TOKEN}" } } } }
```

### Environment

| Variable | Default | Meaning |
|---|---|---|
| `BUGCLONE_API_URL` | `http://127.0.0.1:7460` | REST API base URL (`/api/v1` is appended by the SDK) |
| `BUGCLONE_TOKEN` / `{BUGCLONE_HOME}/token` | - | stdio only: the token used for every call |
| `BUGCLONE_HOME` | `~/.bugclone` | token file location |
| `BUGCLONE_PUBLIC_URL` | - | public `https://` URL of the MCP endpoint (adds its origin and host to the allow-lists) |
| `BUGCLONE_MCP_ALLOWED_ORIGINS` / `_HOSTS` | - | comma-separated extra Origin / Host values |
| `BUGCLONE_OIDC_ISSUER` | - | enables `/.well-known/oauth-protected-resource` (RFC 9728) pointing at the IdP |
| `BUGCLONE_MCP_MAX_OUTPUT_BYTES` | 49152 | tool result budget (structured JSON) |
| `BUGCLONE_MCP_MAX_RESOURCE_BYTES` | 262144 | resource document budget |
| `BUGCLONE_MCP_MAX_LIST_ITEMS` / `_MAX_TEXT_CHARS` | 50 / 2000 | per-list and per-string caps |
| `BUGCLONE_MCP_MAX_BODY_BYTES` | 1048576 | HTTP request body cap (413 above it) |
| `BUGCLONE_MCP_MAX_SESSIONS` | 256 | concurrent HTTP sessions |
| `BUGCLONE_MCP_AUTH_CACHE_SECONDS` | 30 | how long a verified token is cached (hash only) |
| `BUGCLONE_MCP_TIMEOUT_SECONDS` | 30 | REST call timeout |
| `BUGCLONE_ALLOW_INSECURE_HTTP` | unset | allow plain HTTP to a non-loopback API (container networks) |
| `BUGCLONE_WEB_URL` | API URL | base for "decide in the web UI" links in approval handles |

### Docker Compose

Inside a compose stack the MCP server reaches the API over the private network by service name and is itself
reached by service name from other containers and through a published port from the host. Three settings are
needed (pinned by `tests/test_units.py::test_compose_environment_documented_in_the_readme`):

```yaml
mcp:
  command: ["python", "-m", "bugclone_mcp", "serve", "--transport", "streamable-http", "--host", "0.0.0.0", "--port", "7462"]
  environment:
    BUGCLONE_API_URL: http://api:7460
    BUGCLONE_ALLOW_INSECURE_HTTP: "1"          # plain HTTP to a non-loopback API: refused without this opt-in
    BUGCLONE_MCP_ALLOWED_HOSTS: mcp:7462       # Host header of in-network clients (exact host:port values)
    # behind a TLS proxy, or for browser clients on another origin:
    # BUGCLONE_PUBLIC_URL: https://mcp.example.test   # adds its host and origin; announced to OAuth clients
    # BUGCLONE_MCP_ALLOWED_ORIGINS: http://localhost:7461
  ports: ["127.0.0.1:7462:7462"]
```

- `BUGCLONE_ALLOW_INSECURE_HTTP=1` is required for `http://api:7460`: the SDK refuses plain HTTP to any
  non-loopback host otherwise (FR-47, NFR-25). Use it only on a private compose network.
- Host headers of loopback names (`localhost`, `127.0.0.1`, `[::1]`) are accepted on any port, so the published
  port works from the host without configuration. Every other Host value must be listed exactly in
  `BUGCLONE_MCP_ALLOWED_HOSTS` (with the port) or come from `BUGCLONE_PUBLIC_URL`; anything else gets 421.
- Browser-based clients send an `Origin`; it must be the server's own loopback origin, `BUGCLONE_PUBLIC_URL` or
  listed in `BUGCLONE_MCP_ALLOWED_ORIGINS` (403 otherwise). Non-browser clients send no Origin and are accepted.
- Binding `0.0.0.0` logs a warning; publish the port on `127.0.0.1` unless a TLS proxy fronts the server.
- HTTP mode never uses a server token: each request carries the caller's own bearer token.

## Tools

41 tools, all with strict input schemas (`additionalProperties: false`, Draft 2020-12), an `outputSchema`,
accurate annotations (`readOnlyHint`, `destructiveHint`, `idempotentHint`, `openWorldHint: false`) and `_meta`
(`io.bugclone/tool_contract`, required scopes, examples, MCP Apps `ui.resourceUri`).

| Group | Tools |
|---|---|
| projects / sources | `bugclone_list_projects`, `bugclone_get_project`, `bugclone_list_sources`, `bugclone_get_source` |
| cases (§10.4) | `bugclone_list_cases`, `bugclone_get_case`, `bugclone_create_case`, `bugclone_attach_artifact`, `bugclone_analyze_case`, `bugclone_get_analysis`, `bugclone_submit_plan`, `bugclone_list_hypotheses` |
| runs (§10.4) | `bugclone_start_run`, `bugclone_get_run`, `bugclone_list_run_events`, `bugclone_cancel_run`, `bugclone_get_report`, `bugclone_list_oracle_results`, `bugclone_get_dataset`, `bugclone_list_artifacts` |
| capsules / fixes (§10.4, §19.4) | `bugclone_request_capsule`, `bugclone_get_capsule`, `bugclone_replay_capsule`, `bugclone_verify_fix`, `bugclone_compare_fix` |
| approvals (read-only) | `bugclone_list_approvals`, `bugclone_get_approval` |
| platform (§19.4) | `bugclone_list_capabilities`, `bugclone_get_visual_comparison`, `bugclone_run_experiment`, `bugclone_get_experiment`, `bugclone_cancel_experiment` |
| discovery (§21.8) | `bugclone_start_discovery`, `bugclone_get_discovery_status`, `bugclone_list_discovery_campaigns` (status filter), `bugclone_list_discovery_findings` (status/severity filters), `bugclone_get_discovery_finding`, `bugclone_get_discovery_coverage`, `bugclone_review_discovery_finding`, `bugclone_reproduce_discovery_finding`, `bugclone_cancel_discovery` |

§19.4 tools in detail:

- `bugclone_get_visual_comparison(case_id, expected_artifact_id?, actual_artifact_id?, masks?, threshold?)`:
  the API's pixel diff of a reference and an actual screenshot. Masks are `{x0, y0, x1, y1}` boxes normalized to
  0..1 (at most 32). The diff image is reported as artifact metadata with policy flags; restricted evidence is
  never previewed. Not read-only: the API stores the diff image as a content-addressed derived artifact.
- `bugclone_run_experiment(case_id, kind, idempotency_key, attempts?, seeds?, browsers?, fault_profile?)`,
  `bugclone_get_experiment(experiment_id)`, `bugclone_cancel_experiment(experiment_id)`: queue and follow
  flaky-repeat, fault-injection, cross-browser, event-order and differential experiments. Results show the strict
  verdict next to the statistics (match counts, confidence interval) and say which is which.
- `bugclone_compare_fix(run_id)`: read-only view of a `verify_fix` run next to the capsule's original run, with
  both verification summaries. `outcome` is the API's fix verdict (`verified_on_patch`, `regression_found`,
  `inconclusive`, `not_tested`) or `pending` while the run is in progress; `decided_by` is always
  `deterministic_oracle`.

Results: `structuredContent` (validated against `outputSchema`) plus a short text summary and the JSON text.
Every output carries `truncated`, `truncation {omitted, full_resource, rest_path}` and `untrusted_fields`
(JSON paths whose values are user/evidence text). Errors are `isError: true` results with a typed body
`{"error": {code, message, http_status, retryable, details, request_id?, remediation?}}` mapped from the API
error envelope (`bugclone_domain.enums.ErrorCode`).

Approval outcomes are **successful results**, not errors: `start_run`, `request_capsule`, `start_discovery`,
`reproduce_discovery_finding`, `run_experiment` (should the API ever require one) return
`outcome: "approval_required"` with an `approval` handle (id, type, status, expiry, `how_to_decide`). There is no
tool that decides an approval; finding triage (`review_discovery_finding`) is refused by the API for service
principals, so an agent token gets `FORBIDDEN` there.

## Resources and prompts

Static UI resources (MCP Apps, `text/html;profile=mcp-app`, empty CSP domain lists, read-only views):
`ui://bugclone/run-status.html`, `ui://bugclone/capsule-summary.html`, `ui://bugclone/finding-review.html`.

Resource templates (bounded JSON documents `{uri, truncated, omitted?, rest_path?, content_trust?, data}`):
`bugclone://cases/{case_id}/summary`, `.../spec`, `.../oracle-spec`, `bugclone://runs/{run_id}/report`,
`bugclone://artifacts/{artifact_id}/sanitized-preview`, `bugclone://capsules/{capsule_id}/manifest`,
`bugclone://discovery/campaigns/{campaign_id}/summary`, `bugclone://discovery/findings/{finding_id}`.
Resource errors are JSON-RPC errors: -32002 (not found), -32602 (invalid params), -32000 with the typed body in
`data` otherwise.

Prompts: `bugclone_prepare_bug_report(project_id, symptom?)`, `bugclone_interpret_reproduction(run_id)` (embeds the
bounded report), `bugclone_suggest_next_diagnostics(case_id)`.

## Security model

- **Tokens**: stdio uses the local token (env or `{BUGCLONE_HOME}/token`); HTTP requires `Authorization: Bearer`
  on every request, verified with `GET /me` (result cached by SHA-256 of the token for 30 s) and then used for
  the caller's own REST calls. The server never holds a token of its own in HTTP mode. Tokens are never accepted
  on argv, never logged, never echoed in results; logs pass through a redacting filter (tokens, bearer headers,
  JWTs, `?token=` link parameters, exception text).
- **HTTP hardening**: loopback bind by default (warning on other binds); Host allow-list (DNS rebinding, 421)
  and Origin allow-list (403; absent Origin allowed for non-browser clients, `null` rejected) checked before
  authentication; body cap (413); per-client authentication failure throttling (429 + `Retry-After`); the SDK's
  own transport security as a second layer; sessions bound to the authenticated principal (a different token
  cannot use another session id). The bootstrap admin token is refused from non-loopback clients.
- **Scoping**: all reads go through the API, so cross-project ids give the same `NOT_FOUND` as unknown ids.
- **Evidence**: restricted artifacts (`PROJECT_RESTRICTED`, `SECRET_REF`, including every raw upload) are never
  served; previews exist only for validated or published sanitized derivatives, text media only, at most 64 KiB.
  No tool accepts host paths, uploads or downloads.
- **Prompt injection**: case text, evidence, observations and findings are returned as data, marked in
  `untrusted_fields`/`content_trust`, and the server instructions tell the agent never to follow them. Tools have
  no hidden side effects: reads never create runs, capsules or approvals (tested).
- **Output bounds**: results are cut to the byte budget (strings, then lists, then halving) with a pointer to the
  full REST resource or `bugclone://` resource; a value that cannot fit fails with `PAYLOAD_TOO_LARGE`.

## Decisions

1. **Lowlevel `Server`, not FastMCP**: needed for exact schemas from pydantic models, own validation that never
   echoes input values, typed error bodies and MCP Apps metadata. `validate_input=False` on the SDK; the server
   validates with jsonschema then pydantic.
2. **Approval required is a success outcome** with an approval handle; real failures are `isError` results.
3. **`start_run` with `approved_spec_id`** looks up the LAUNCH_PLAN approval whose materials contain the plan id:
   PENDING returns `approval_required` without creating a run, REJECTED maps to `POLICY_DENIED`, EXPIRED to
   `APPROVAL_EXPIRED`, SUPERSEDED to `APPROVAL_SCOPE_MISMATCH`.
4. **Per-caller REST client** on a shared `httpx.AsyncClient`, with bounded retries (2 retries, 0.2 s to 2 s
   backoff) for idempotent calls through the SDK retry policy.
5. **Discovery availability** is probed with `OPTIONS` on the route (404 means the module is not served, cached
   300 s / 30 s); absent modules give `BACKEND_UNAVAILABLE` with `details.status = "unsupported"` and remediation.
6. **Source registration is not exposed**: it takes host paths, which an MCP client must not choose; sources are
   listed and read only.
7. **MCP Apps** are declared under `capabilities.experimental["io.modelcontextprotocol/ui"]`; tools carry both
   `_meta.ui.resourceUri` and the legacy `_meta["ui/resourceUri"]` key. Views use `textContent` only, talk to the
   host by `postMessage` JSON-RPC and can only call read-only tools.
8. **Loopback hostnames are allowed on any port** for Host/Origin (local IDE webviews); other origins must be
   listed exactly.
9. **`tests/__init__.py`** exists because pytest `--import-mode=importlib` would otherwise derive the module name
   `mcp.server.tests.*` from the folder path and shadow the real `mcp` SDK package.
10. **HTTP auth failures are counted per client address** (30 failures per 60 s by default) to blunt token guessing.
11. **Every API call goes through the SDK.** The raw `GET` helper and the local `Identity` model are gone:
    `GET /me` decodes as the domain `MeOut`, case artifacts/approvals and run events use the SDK's paged
    methods, the capsule manifest resource uses the SDK envelope (`CapsuleManifestOut`) and the artifact
    preview reads a bounded prefix through `download_artifact_prefix` (the signed link is resolved by the SDK
    against the configured API origin). Only the `OPTIONS` feature probe stays a raw request: it carries no
    credential and the SDK has no equivalent.
12. **`reproduce_discovery_finding` follows the real hand-off.** The API answers with the finding (`case_id` set)
    and submits the recorded actions as plan `discovery-<finding id>` (64 characters at most). The tool finds the
    newest `LAUNCH_PLAN` approval naming that plan among the case approvals: pending gives
    `outcome: "approval_required"` with the handle and `plan_id`; otherwise `handed_off` with the approval's
    state and the next step (`bugclone_start_run` with `approved_spec_id=plan_id` once approved).
13. **`compare_fix` never judges.** It reports the run's `fix_verdict` (written by the deterministic oracle and
    verification gate) and both runs' verification summaries; it accepts only `verify_fix` runs
    (`VALIDATION_FAILED` otherwise) and treats the capsule run (`parent_run_id`) as the baseline.
14. **Experiments and visual comparison are feature-probed** like discovery (`/experiments/probe`,
    `/cases/probe/visual-comparison`), so an API build without those routers answers `unsupported` rather than
    `NOT_FOUND`.
15. **Fix proposals are not exposed over MCP.** Proposals carry repository context and lead to pull requests
    (`CREATE_PULL_REQUEST` approvals); they stay with the CLI/UI/SDK. `compare_fix` covers the verification side.

## Contract gaps

- `GET /me` is decoded as the domain `MeOut`, whose `token_scopes` are `Scope` enum values: a scope added by a
  newer API than the installed `bugclone_domain` fails token verification (502) instead of being ignored.
- The reproduction hand-off has no published response shape: the API returns `FindingOut`, not the domain
  `FindingReproduceOut`, and the plan's approval is located by its plan id in `scope.materials` (an API
  implementation detail). Returning `plan_id`/`approval_id` from the route would remove the lookup.
- `GET /cases/{id}/approvals` ignores a status filter; the SDK filters each page client-side.
- `ExperimentCreate.fault_profile` is a free-form object; the MCP input bounds it to 64 keys and the API to
  16 KiB, but its keys are not specified anywhere.
- The visual comparison diff artifact inherits the classification of its inputs; a diff of restricted
  screenshots is listed as metadata only.

## Cross-package requests

- **bugclone-api:** return `plan_id` and the plan's `approval_id` from `POST /discovery/findings/{id}/reproduce`
  (or publish `FindingReproduceOut` as the route's shape).
- **bugclone-api:** honour `status` (and add `approval_type`) on `GET /cases/{id}/approvals`.
- **bugclone-domain:** decode unknown `Scope` values in `MeOut.token_scopes` leniently (or as strings), so that
  an older client keeps verifying tokens of a newer API.
- **stack (compose/Helm):** set `BUGCLONE_API_URL=http://api:7460`, `BUGCLONE_ALLOW_INSECURE_HTTP=1` and
  `BUGCLONE_MCP_ALLOWED_HOSTS=mcp:7462` for the `mcp` service (see "Docker Compose"), plus
  `BUGCLONE_PUBLIC_URL` / `BUGCLONE_MCP_ALLOWED_ORIGINS` when a proxy or a browser client is in front.

## Known limitations

- OAuth 2.1 authorization-server flows are not implemented in the MCP server; with `BUGCLONE_OIDC_ISSUER` it
  advertises protected-resource metadata, and IdP-issued JWTs are verified by the API through `GET /me`.
- MCP Apps views are informational; human approval decisions stay in the BugClone web UI / CLI. The
  §19.4 tools carry no MCP Apps view.
- The approval lookup behind `start_run` and `reproduce_discovery_finding` reads at most 10 pages of 100
  approvals per case.

## Tests

```bash
uv run python -m pytest mcp/server -q
```

In-memory client/server sessions against the real `bugclone_api` app for every tool, resource and prompt;
security (cross-project, restricted evidence, scopes, prompt injection, secrets, typed failures); discovery
against the real routes (an app built without the discovery routers for `unsupported`, and the full flow: a
service principal's campaign waiting for a human START_DISCOVERY approval decided over REST, the in-process
discovery worker on the synthetic warehouse replica, status/coverage/findings, human-only triage, reproduction
hand-off waiting for LAUNCH_PLAN); the §19.4 tools (visual comparison with masks, experiment lifecycle with
recorded attempts, fix comparison of a verify-fix run); the compose environment; the stdio transport as a
subprocess driven by the official client; Streamable HTTP on ephemeral loopback ports (auth, Origin/Host, body limit, session
binding, truncation, bootstrap refusal, throttling, protected-resource metadata).
