# @bugclone/web — BugClone web UI

Next.js 16 (App Router, React 19, TypeScript strict) user interface for BugClone. It runs on
port **7461** and talks to the BugClone REST API (`BUGCLONE_API_URL`, default
`http://127.0.0.1:7460`, base path `/api/v1`) exclusively through a server-side, same-origin
proxy. The API token lives in an httpOnly cookie and never reaches browser JavaScript.

The UI is one of four equal clients (CLI, SDK, REST, Web — FR-40): every screen calls the public
REST contract only; there is no private backend channel.

## Scripts

Run from the repository root with `pnpm --filter @bugclone/web <script>`:

| Script        | What it does                                                                         |
| ------------- | ------------------------------------------------------------------------------------ |
| `dev`         | Development server on `127.0.0.1:7461`.                                              |
| `build`       | Production build (`output: "standalone"`).                                           |
| `start`       | `next start` on `127.0.0.1:7461` (the standalone bundle is preferred for deployment). |
| `lint`        | ESLint 9 flat config (Next core-web-vitals, TypeScript, jsx-a11y), zero warnings.     |
| `typecheck`   | `next typegen` (typed routes/params) + `tsc --noEmit`.                                |
| `test`        | Vitest + Testing Library + MSW (unit, server-route and page tests).                   |
| `gen:types`   | Regenerates `src/lib/api/types.gen.ts` from `/schemas/api/*.json`.                    |
| `check:types` | Fails when the committed `types.gen.ts` is stale relative to the schemas.             |

### Running the standalone bundle

```sh
pnpm --filter @bugclone/web build
cp -r apps/web/.next/static apps/web/.next/standalone/apps/web/.next/static
PORT=7461 HOSTNAME=127.0.0.1 node apps/web/.next/standalone/apps/web/server.js
```

(`public/` is not used, so only `.next/static` has to be copied next to `server.js`.)

## Configuration

| Variable                          | Default                  | Meaning                                                                                   |
| --------------------------------- | ------------------------ | ----------------------------------------------------------------------------------------- |
| `BUGCLONE_API_URL`                | `http://127.0.0.1:7460`  | API origin (optionally with a path prefix). `/api/v1` is appended. Credentials in the URL are rejected. |
| `BUGCLONE_OIDC_ISSUER`            | —                        | OIDC issuer (team mode). OIDC sign-in is enabled when this and the client id are set.     |
| `BUGCLONE_WEB_OIDC_CLIENT_ID`     | —                        | OIDC client id of the web UI.                                                             |
| `BUGCLONE_WEB_OIDC_CLIENT_SECRET` | —                        | Optional client secret (confidential client). Never logged or sent to the browser.        |
| `BUGCLONE_WEB_OIDC_SCOPES`        | `openid profile email`   | Requested scopes.                                                                         |
| `BUGCLONE_WEB_OIDC_TOKEN`         | `access_token`           | Which token from the provider is stored as the API bearer (`access_token` or `id_token`). |
| `BUGCLONE_WEB_PUBLIC_URL`         | request origin           | External URL of the UI, used for the OIDC redirect URI behind a reverse proxy.            |
| `BUGCLONE_WEB_SECURE_COOKIES`     | auto                     | Force `Secure` cookies (`1/true/yes/on`). Otherwise `Secure` is set for HTTPS requests (incl. `x-forwarded-proto: https`). |

## Architecture

```
browser ──(same origin)──▶ Next.js server :7461 ──(Bearer token)──▶ BugClone API :7460/api/v1
         /api/proxy/...        src/server/api-proxy.ts
         /api/auth/...         src/server/auth.ts, src/server/oidc.ts
```

- `src/server/` — server-only code: configuration, cookie/session helpers, the API proxy
  (header allow-lists both ways, path-segment validation, CSRF origin check, SSE pass-through
  with buffering disabled, upstream `Set-Cookie` never relayed, 401 clears the session),
  token sign-in (verified with `GET /me` before the cookie is set) and OIDC (authorization code
  + PKCE S256, state, nonce, issuer/audience/expiry checks).
- `src/proxy.ts` — Next 16 request proxy: page requests without a session cookie are redirected
  to `/login?next=…`.
- `src/lib/api/` — `types.gen.ts` (generated from `/schemas/api`), `types.ts` (hand-written
  contract additions and runtime enum lists), `client.ts` (typed fetch wrapper: error envelope →
  `ApiError`, `APPROVAL_REQUIRED` → `approvalId`, idempotency keys, `If-Match`, cursor pages),
  `endpoints.ts` (one function per REST route), `events.ts` (SSE with Last-Event-ID resume,
  in-order exactly-once delivery and JSON polling fallback), `download.ts` (short-lived download
  links rewritten to the proxy; anything else is refused).
- `src/lib/hooks/use-resource.ts` — small data hooks (`useResource`, `usePaged`) with abort on
  key change; no third-party data library.
- `src/i18n/` — typed message catalogs (`en`, `ru`), ICU-lite interpolation, `Intl` formatting,
  locale cookie + `Accept-Language` negotiation, localized page titles.
- `src/components/` — accessible primitives (fields with programmatic labels/descriptions/errors,
  WAI-ARIA tabs, meters/progress bars, live notices, data tables with captions), app shell,
  theme provider, session provider.
- `src/features/<area>/` — screens: projects & overview, sources, artifacts (upload with
  validation/redaction status), case wizard, case detail (overview, evidence, analysis with
  locators/hypotheses/missing inputs, plan review with OracleSpec viewer and inline LAUNCH_PLAN
  approval, runs, approvals, visual comparison), run detail (live stage timeline, progress,
  budgets, events, dataset report, oracle results, verification gate, report, capsule export),
  capsule page (manifest, download, replay, verify-fix), approvals inbox and review, audit log,
  project settings (policy, members, deletion), API tokens, workers/pools, capabilities/adapters,
  Discovery Lab (campaigns, findings, invariants, schedules).
- `src/app/` — thin App Router pages (server components) that await route params and render a
  feature component.

## Security notes

- The bearer token is stored only in the `bc_session` httpOnly, `SameSite=Lax` cookie (8 h).
  Client code never sees it; tokens are never logged or embedded in errors.
- Every state-changing proxy/auth request must be same-origin (`Origin` host or
  `Sec-Fetch-Site: same-origin`) — TH-15.
- Proxy paths are validated segment by segment (no `..`, `/`, `\`, encoded separators or control
  characters) before the upstream URL is built — TH-07.
- CSP `connect-src 'self'`, `frame-ancestors 'none'`, `X-Frame-Options: DENY`,
  `Referrer-Policy: no-referrer` — restricted case content cannot be sent to another origin from
  the UI (TH-04).
- Downloads use the API's short-lived links, rewritten to `/api/proxy/artifacts/{id}/download`;
  links to any other location are refused (NFR-25, T-25).
- Approval decisions always send the reviewed `scope_hash`; the approve button stays disabled
  until the reviewer confirms the exact scope; service principals cannot decide (TH-11, TH-17).

## Accessibility and internationalisation

- WCAG 2.1 AA basics (NFR-27): skip link, landmark navigation with `aria-current`, labelled
  form controls with described help/error text, `aria-invalid`, keyboard-operable tabs
  (Arrow/Home/End), live regions for run status and asynchronous results, focus moved to the
  wizard step heading and into/out of the cancel confirmation, colour contrast-checked tokens in
  both light and dark themes, `prefers-reduced-motion` respected.
- Every UI string exists in English and Russian (NFR-28); a test enforces catalog parity and
  placeholder consistency. The language and theme switchers persist in cookies so server-rendered
  pages (including `<html lang>` and page titles) match.

## Tests

`pnpm --filter @bugclone/web test` runs 106 tests in 16 files. Test names carry requirement IDs
(FR-/NFR-/TH-/T-). Server routes run in the Node environment with injected `fetch`/config
(ephemeral, non-7460–7462 URLs); pages run in jsdom against an MSW mock API
(`onUnhandledFrame: "error"`, so any unmocked request fails the test). The run timeline uses a
controllable fake `EventSource`.

## Decisions

- **Session**: token sign-in verifies the token with `GET /me` and stores it in an httpOnly
  `SameSite=Lax` cookie (Lax so the session survives the OIDC top-level redirect); CSRF is handled
  by the same-origin check on every mutation.
- **OIDC**: the access token is stored by default (configurable to the id token); the API
  performs signature validation, the web tier checks issuer, audience, nonce and expiry and uses
  PKCE S256.
- **Approvals inbox**: uses `GET /projects/{id}/approvals`; when the API answers 404/405 it
  aggregates `GET /cases/{id}/approvals` over the 50 most recent cases and says so on screen.
  Pending-only is the default filter; expired pending approvals are flagged as expired.
- **Artifacts page**: the API has no project-wide artifact listing, so the page lists artifacts
  uploaded in this browser session (ids only, in `sessionStorage`, max 50) plus lookup by id;
  case artifacts are listed on each case.
- **Overview "failed runs"**: derived from the latest run of up to 10 recent cases
  (`FAILED`, `BUDGET_EXHAUSTED`, `POLICY_DENIED`), because there is no project run listing.
- **Status vs verdict**: process status and quality verdict are separate axes; only
  `VERIFIED_REPRODUCTION` gets the success colour, a `COMPLETED` run is neutral and shows
  "Finished without a verified reproduction" unless verified (T-13, T-14, TH-17).
- **Stage timeline**: stage pipelines per run kind are derived on the client from `RunOut.stage`
  / `progress` and run events (the API exposes no pipeline definition).
- **DatasetOut.graph**: rendered defensively (list- or map-shaped table metadata, relations as
  `from/to`, `child/parent` or `source/target`); raw values are never shown.
- **Policy editor**: edits are merged over the current policy so fields the UI does not know are
  preserved; saves send `If-Match: <version>` and 409/412 show a conflict notice.
- **Retries**: idempotency keys are kept across failed attempts of the same submission and
  rotated after success (NFR-15, T-20).
- **Live events**: SSE first (the browser reconnects transient drops with `Last-Event-ID`); when
  the stream closes for good or `EventSource` is unavailable, the client polls
  `GET /runs/{id}/events?after=N` every 2 s and tries SSE again after 30 s. Duplicates and
  out-of-order events are dropped by sequence number. The run itself is re-fetched on
  status-relevant events and otherwise paced by `next_poll_seconds`.
- **Local replay hint**: the capsule page shows `bugclone replay ./bugclone-{id}.bcz`, matching
  the download file name.
- **Finding reproduction**: navigates to `case_id` (or `id`) returned by
  `POST /discovery/findings/{id}/reproduce`.
- **No third-party UI/data libraries**: Tailwind v4 semantic tokens, own primitives, own data
  hooks and own typed i18n keep the dependency surface small.
- **Test environment**: Vitest's jsdom compatibility layer cannot serialise jsdom 31 `Blob`s, so
  the test setup uses Node's `FormData`/`File`/`Blob`/`Request` consistently (as a browser has a
  single implementation); multipart bodies are asserted on their wire format.

## Contract gaps

Shapes the web UI needed that `/schemas/api` does not (yet) define; they are typed locally in
`src/lib/api/types.ts` and handled defensively:

- `ErrorEnvelope` (`{error:{code,message,request_id,details}}`) and `ApprovalDecision` are not
  exported as API schemas.
- The generic cursor page `Page<T>` (`{items,next_cursor}`) is not exported; list endpoints are
  also accepted as bare arrays.
- `GET /me` returns `PrincipalOut` "+ roles"; the role/scope shape is unspecified.
- No project-wide listings for approvals (`GET /projects/{id}/approvals`) or artifacts
  (`GET /projects/{id}/artifacts`); no project-wide run listing.
- `DatasetOut.graph`, `VisualComparisonOut.regions`, `RunEventOut.payload` keys (`message`,
  `approval_id`), the `POST /discovery/findings/{id}/reproduce` response and the audit export
  response are free-form objects.
- `DownloadLinkOut.url` form (absolute vs. relative) is unspecified; both are accepted when they
  point at `/api/v1/artifacts/{id}/download`.
- `CapsuleOut.manifest` is a free-form object; it is typed via `schemas/capsule.v1.json`.

## Known limitations

- No screens yet for GitHub integrations, experiments and fix proposals (their DTOs are generated
  but not part of this package's scope).
- The artifacts page cannot list artifacts uploaded in other browsers until the API offers a
  project-wide listing.
- Images in the visual comparison are fetched through short-lived links on demand; they expire
  with the link and must be reloaded afterwards.
