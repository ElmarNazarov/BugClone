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
| `test`        | Vitest + Testing Library + MSW (unit, server-route and page tests). No Docker needed. |
| `test:e2e`    | Playwright keyboard-flow and axe gate against the built app (Docker, see below).      |
| `gen:types`   | Regenerates `src/lib/api/types.gen.ts` from `/schemas/api/*.json`.                    |
| `check:types` | Fails when the committed `types.gen.ts` is stale relative to the schemas.             |

### Running the standalone bundle

```sh
pnpm --filter @bugclone/web build
cp -r apps/web/.next/static apps/web/.next/standalone/apps/web/.next/static
PORT=7461 HOSTNAME=127.0.0.1 node apps/web/.next/standalone/apps/web/server.js
```

(`public/` is not used, so only `.next/static` has to be copied next to `server.js`.) Server-side
code reads `BUGCLONE_API_URL`; the browser only ever talks to its own origin (`/api/proxy/...`).

### End-to-end tests (`test:e2e`)

`pnpm --filter @bugclone/web test:e2e` (= `node scripts/e2e.mjs [playwright args]`) runs the
Playwright suite in `e2e/` against the real production build:

1. `next build` (skipped with `E2E_SKIP_BUILD=1`), then `.next/static` is copied next to the
   standalone `server.js`, which is started on a free `127.0.0.1` port (never 7460–7462).
2. The pinned browser image `mcr.microsoft.com/playwright:v<@playwright/test version>-noble`
   (currently `v1.66.1-noble`; override with `BUGCLONE_PLAYWRIGHT_IMAGE`) runs the Playwright
   browser server as `pwuser` with all capabilities dropped and `no-new-privileges`, in a
   container named `bctest-web-e2e-<random>` (label `bugclone.test=web-e2e`). The host's
   `playwright-core` is mounted read-only, so client and server versions are identical. The
   Docker socket is not mounted.
3. Networking: `E2E_DOCKER_NETWORK=bridge` (default on Windows/macOS; the browser reaches the app
   through `host.docker.internal`) or `host` (default on Linux).
4. The API is mocked in the browser by route interception (`e2e/mock-api.ts`, synthetic data
   only; unknown routes fail the test). Browser downloads are made by Chromium's download manager
   outside page routing, so they go through the real proxy to a synthetic upstream
   (`e2e/upstream.ts`) that only serves the capsule bytes and fails the run on anything else.
5. The container and the server are always removed, also on failure or Ctrl+C. Results:
   `e2e-results/results.json`, `e2e-results/web-server.log`, traces of failed tests in
   `e2e-results/artifacts/` (git-ignored).

Without a reachable Docker daemon the runner prints `BLOCKED` with the remediation and exits with
code **2**; it never reports tests that did not run as passed. `pnpm -r test` does not include the
e2e suite and needs no Docker.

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
  Discovery Lab (campaigns with live status, coverage, findings review and reproduction
  hand-off, invariants, schedules), project runs/artifacts/approvals listings with filters,
  experiments, fix proposals (diff, PR request behind approval), integrations and publications
  (secret references only), adapter validation, the visual lab (timeline, grounded regions,
  OCR/DOM correlation, masks, expected/actual/difference) and onboarding for an empty install.
- `src/lib/list-filters.ts` — URL-query filter parsers shared by server pages and client views
  (kept out of `"use client"` modules; `src/app/server-boundary.test.ts` enforces it).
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

- WCAG 2.2 AA (NFR-27, FP-31): skip link, landmark navigation with `aria-current`, labelled
  form controls with described help/error text, `aria-invalid`, keyboard-operable tabs
  (Arrow/Home/End), live regions for run/campaign status and asynchronous results, focus moved to
  the wizard step heading, into/out of the cancel confirmation and to reproduction hand-offs,
  visible focus rings, accessible names that start with the visible label, 24 px targets,
  content that reflows at a 390 px phone width (tables scroll inside their own region), contrast-checked
  tokens in both light and dark themes, `prefers-reduced-motion` respected.
- The axe gate (`e2e/accessibility.spec.ts`, tags wcag2a/aa, wcag21a/aa, wcag22aa) scans 22
  screens in light and dark, the main screens in Russian on a 390×844 viewport (including a
  horizontal-overflow check) and the BLOCKED capability notice. `e2e/keyboard-flow.spec.ts`
  (T-26) creates a case, reviews and approves the plan, starts and cancels a run and downloads a
  capsule using the keyboard only.
- BLOCKED states name the missing component, the reason and the remediation reported by the
  API; they are never shown as success (FT-26).
- English is the default; every UI string exists in English and a complete Russian catalog
  (NFR-28, FP-31). Tests enforce catalog parity, placeholder consistency, a label for every
  enum value the UI shows and that no human-readable text is hard-coded in components. The
  language and theme switchers persist in cookies so server-rendered pages (including
  `<html lang>` and page titles) match.

## Tests

`pnpm --filter @bugclone/web test` runs 156 tests in 23 files; `test:e2e` runs 48 Playwright
tests in 2 files. Test names carry requirement IDs (FR-/FP-/FT-/NFR-/TH-/T-). Server routes run
in the Node environment with injected `fetch`/config (ephemeral, non-7460–7462 URLs); pages run
in jsdom against an MSW mock API (`onUnhandledFrame: "error"`, so any unmocked request fails the
test). The run timeline uses a controllable fake `EventSource`. Evidence of the last full run:
`docs/evidence/web-accessibility-e2e.md`.

## Decisions

- **Session**: token sign-in verifies the token with `GET /me` and stores it in an httpOnly
  `SameSite=Lax` cookie (Lax so the session survives the OIDC top-level redirect); CSRF is handled
  by the same-origin check on every mutation.
- **OIDC**: the access token is stored by default (configurable to the id token); the API
  performs signature validation, the web tier checks issuer, audience, nonce and expiry and uses
  PKCE S256.
- **Approvals inbox**: uses `GET /projects/{id}/approvals?status=`; only against an older API
  that answers 404 it aggregates `GET /cases/{id}/approvals` over the 50 most recent cases and
  says so on screen. Pending-only is the default filter; each row shows what is approved, the
  scope hash it is bound to and the expiry; expired pending approvals are flagged as expired.
- **Artifacts and runs pages**: use `GET /projects/{id}/artifacts` and
  `GET /projects/{id}/runs?status=` with the filters in the URL. Only against an older API without
  the artifact listing the page falls back to the artifacts uploaded in this browser session
  (ids only, in `sessionStorage`, max 50) plus lookup by id, and says so.
- **Overview "failed runs"**: derived from the latest run of up to 10 recent cases
  (`FAILED`, `BUDGET_EXHAUSTED`, `POLICY_DENIED`); the full list is on the project runs page.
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
- **Finding reproduction**: `POST /discovery/findings/{id}/reproduce` is followed by an in-place
  hand-off notice (status, deduplication, links to the case, the run and a pending approval) that
  receives focus. The UI does not navigate away by itself, so the reviewer keeps the finding in
  view and screen readers announce the result. The response is decoded tolerantly (`FindingOut`
  today, `FindingReproduceOut` per contract).
- **Campaign live status**: a running campaign is re-fetched every 5 s while the tab is visible
  (paused in background tabs) and its findings are reloaded when `findings_count` changes; the
  status change is announced in a polite live region.
- **Visual lab (FP-09, FT-06)**: the case's visual tab lists every observation on a timeline of
  its screenshots/videos. Regions are drawn from `Locator.bbox` (normalized `x0,y0,x1,y1`; pixel
  boxes are normalized with the artifact viewport), OCR text is correlated with DOM observations
  and offered as WebVTT captions on videos. Every observation row links to its evidence. The
  expected/actual/difference comparison loads the default pair on open (no extra click); a
  manual comparison accepts another pair, a tolerance (0–255) and up to 16 normalized masks,
  which can be taken from a reported difference region. Missing capabilities and host media
  tools are shown as BLOCKED with the remediation; empty evidence says so. Observations are read
  in pages of 100, up to 2 000, and a truncation note is shown beyond that.
- **Conflicting evidence (FT-06)**: observations of kind `CONFLICT` (and analyses whose status
  reports conflicting evidence) are shown as a warning that lists each side with its source and
  locator and states that no root cause was chosen. The UI never derives a root cause or verdict
  of its own.
- **Onboarding (FP-31)**: an empty install shows the numbered steps to the first reproduction,
  the environment check from `GET /capabilities` (each blocked/unsupported component with its
  reason and remediation) and a reminder to use synthetic data. An empty project shows the next
  steps for that project, limited to what the user may do.
- **Capsule export approval**: a pending export approval is reviewed in place on the capsule
  page (the same hash-bound review as the approval page); the download appears once approved.
- **Russian terminology**: case = «кейс», approval = «одобрение», evidence tab = «Материалы»,
  run = «запуск»; product names (Discovery, BugClone) and codes stay untranslated.
- **E2E mock API**: the browser suite mocks the REST API by route interception instead of
  starting the Python API, so it needs only Docker and the pinned browser image, runs in about a
  minute and stays deterministic. The runner fails when a request reaches a route that the mock
  does not serve. The real API contract is covered by the API's own tests and by the typed
  client generated from `/schemas/api`.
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
- `DatasetOut.graph`, `VisualComparisonOut.regions`, `RunEventOut.payload` keys (`message`,
  `approval_id`) and the audit export response are free-form objects.
- `POST /discovery/findings/{id}/reproduce` answers `FindingOut` (202), while the domain
  contract defines `FindingReproduceOut` (`finding_id`, `case_id`, `run_id`, `approval_id`,
  `status`, `deduplicated`). The UI accepts both (`FindingHandoff` in `endpoints.ts`).
- The fix-proposal record, publications, the publish request, the pull-request request and the
  adapter validation response are not exported under `/schemas/api`; they are typed locally
  (`FixProposalRecord`, `PublicationOut`, `IntegrationPublishRequest`, `PullRequestCreate`,
  `AdapterValidationOut`) from the API routes and decoded tolerantly.
- `AnalysisOut.status` is optional and its values are not enumerated, so conflicting evidence is
  detected from observations (`fact_kind: CONFLICT`) as well as from the status.
- No producer emits DOM-snapshot or `CONFLICT` observations yet; the visual lab and the conflict
  view are covered by component tests with synthetic observations.
- Video keyframes are not stored as artifacts; the lab seeks the video to the keyframe time
  instead of showing a separate image.
- `DownloadLinkOut.url` form (absolute vs. relative) is unspecified; both are accepted when they
  point at `/api/v1/artifacts/{id}/download`.
- `CapsuleOut.manifest` is a free-form object; it is typed via `schemas/capsule.v1.json`.

## Known limitations

- Images in the visual lab and comparison are fetched through short-lived links on demand; they
  expire with the link and must be reloaded afterwards.
- The visual lab reads at most 2 000 observations per case (20 pages of 100) and says so when
  more exist.
- The e2e `host` network mode (default on Linux) has not been exercised on a Linux host yet; it
  was verified with Docker Desktop on Windows (`bridge`).
- The e2e suite uses a mocked API; a full-stack browser run against the real API and workers is
  not part of this package.

## Cross-package requests

- Root: commit the `pnpm-lock.yaml` update for the new `apps/web` devDependencies
  `@playwright/test@1.66.1` and `@axe-core/playwright@4.14.1` (run `pnpm install`; this package
  does not own the lockfile).
- API: return `FindingReproduceOut` from `POST /discovery/findings/{id}/reproduce` and export the
  locally typed shapes listed under "Contract gaps" as API schemas.
