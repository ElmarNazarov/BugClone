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

## Tools

36 tools, all with strict input schemas (`additionalProperties: false`, Draft 2020-12), an `outputSchema`,
accurate annotations (`readOnlyHint`, `destructiveHint`, `idempotentHint`, `openWorldHint: false`) and `_meta`
(`io.bugclone/tool_contract`, required scopes, examples, MCP Apps `ui.resourceUri`).

| Group | Tools |
|---|---|
| projects / sources | `bugclone_list_projects`, `bugclone_get_project`, `bugclone_list_sources`, `bugclone_get_source` |
| cases (§10.4) | `bugclone_list_cases`, `bugclone_get_case`, `bugclone_create_case`, `bugclone_attach_artifact`, `bugclone_analyze_case`, `bugclone_get_analysis`, `bugclone_submit_plan`, `bugclone_list_hypotheses` |
| runs (§10.4) | `bugclone_start_run`, `bugclone_get_run`, `bugclone_list_run_events`, `bugclone_cancel_run`, `bugclone_get_report`, `bugclone_list_oracle_results`, `bugclone_get_dataset`, `bugclone_list_artifacts` |
| capsules / fixes (§10.4, §19.4) | `bugclone_request_capsule`, `bugclone_get_capsule`, `bugclone_replay_capsule`, `bugclone_verify_fix` |
| approvals (read-only) | `bugclone_list_approvals`, `bugclone_get_approval` |
| capabilities | `bugclone_list_capabilities` |
| discovery (§21.8) | `bugclone_start_discovery`, `bugclone_get_discovery_status`, `bugclone_list_discovery_campaigns`, `bugclone_list_discovery_findings`, `bugclone_get_discovery_finding`, `bugclone_get_discovery_coverage`, `bugclone_review_discovery_finding`, `bugclone_reproduce_discovery_finding`, `bugclone_cancel_discovery` |

Results: `structuredContent` (validated against `outputSchema`) plus a short text summary and the JSON text.
Every output carries `truncated`, `truncation {omitted, full_resource, rest_path}` and `untrusted_fields`
(JSON paths whose values are user/evidence text). Errors are `isError: true` results with a typed body
`{"error": {code, message, http_status, retryable, details, request_id?, remediation?}}` mapped from the API
error envelope (`bugclone_domain.enums.ErrorCode`).

Approval outcomes are **successful results**, not errors: `start_run`, `request_capsule`, `start_discovery`,
`reproduce_discovery_finding` return `outcome: "approval_required"` with an `approval` handle (id, type, status,
expiry, `how_to_decide`). There is no tool that decides an approval.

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

## Contract gaps

- `bugclone_sdk.BugCloneClient.get_capsule_manifest` decodes the response as a `CapsuleManifest`, but the API
  returns `{manifest_hash, manifest}`; the server reads `/capsules/{id}/manifest` directly.
- The SDK `MeOut` drops `is_bootstrap_admin`, `token_scopes` and `token_project_ids`; the server uses a local
  `Identity` model for `GET /me`.
- SDK `list_case_artifacts` / `list_case_approvals` have no `cursor`/`limit`, and `list_run_events` has no
  `limit`; the server issues those paged GETs itself.
- `GET /cases/{id}/approvals` ignores a status filter; the server filters client-side.
- The wave-1 API serves no discovery endpoints; the discovery tools are complete against the §21.8 contract
  (`bugclone_domain.models.api.CampaignOut`, `FindingOut`, `CoverageOut`, `FindingReview`) and report
  `unsupported` until the API module lands.

## Known limitations

- Experiment tools (§19.4 `compare_fix`, visual comparison, experiment matrices) are not exposed: the API has no
  endpoints for them yet.
- OAuth 2.1 authorization-server flows are not implemented in the MCP server; with `BUGCLONE_OIDC_ISSUER` it
  advertises protected-resource metadata, and IdP-issued JWTs are verified by the API through `GET /me`.
- MCP Apps views are informational; human approval decisions stay in the BugClone web UI / CLI.

## Tests

```bash
uv run python -m pytest mcp/server -q
```

In-memory client/server sessions against the real `bugclone_api` app for every tool, resource and prompt;
security (cross-project, restricted evidence, scopes, prompt injection, secrets, typed failures); discovery
(unsupported and a contract-faithful router mounted on the real app); the stdio transport as a subprocess driven
by the official client; Streamable HTTP on ephemeral loopback ports (auth, Origin/Host, body limit, session
binding, truncation, bootstrap refusal, throttling, protected-resource metadata).
