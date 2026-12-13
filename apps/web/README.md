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
- `src/lib/api/` — `types.gen.ts` (generated from `/schemas/api`, contracts 0.11), `types.ts`
  (re-exports the generated DTOs plus runtime lists of their enum values; it defines no contract
  shape of its own), `client.ts` (typed fetch wrapper: error envelope →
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
  experiments (typed fault scenarios, browser/revision/variant arms), fix proposals (diff, PR
  request behind approval), integrations and publications (secret references only), adapter
  validation, typed evidence conflicts with their resolution, the visual lab on the
  visual-timeline routes (frames, OCR boxes, grounding, DOM correlation, corrections, masks,
  expected/actual/difference, overlays) and onboarding for an empty install.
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
- The axe gate (`e2e/accessibility.spec.ts`, tags wcag2a/aa, wcag21a/aa, wcag22aa) scans 32
  screens in light and dark (including the visual timeline lab with an open correction form, a
  grounding result and a comparison, the observation fallback, an evidence conflict with its
  resolution form, a run waiting for input, the fault profile editor, per-browser arms, fault
  events, filtered case approvals and the capsule signing key), the main screens in Russian on a
  390×844 viewport (including a horizontal-overflow check) and the BLOCKED media tool notices.
  `e2e/keyboard-flow.spec.ts` (T-26) creates a case, reviews and approves the plan, starts and
  cancels a run and downloads a capsule; resolves an evidence conflict, corrects an OCR text
  (opened, closed with Escape, saved) and grounds a region on its frame; and resumes a run that
  waits for input, all with the keyboard only.
- BLOCKED states name the missing component, the reason and the remediation reported by the
  API; they are never shown as success (FT-26).
- English is the default; every UI string exists in English and a complete Russian catalog
  (NFR-28, FP-31). Tests enforce catalog parity, placeholder consistency, a label for every
  enum value the UI shows and that no human-readable text is hard-coded in components. The
  language and theme switchers persist in cookies so server-rendered pages (including
  `<html lang>` and page titles) match.

## Tests

`pnpm --filter @bugclone/web test` runs 185 tests in 25 files; `test:e2e` runs 69 Playwright
tests in 2 files. Test names carry requirement IDs (FR-/FP-/FT-/NFR-/TH-/T-). Server routes run
in the Node environment with injected `fetch`/config (ephemeral, non-7460–7462 URLs); pages run
in jsdom against an MSW mock API (`onUnhandledFrame: "error"`, so any unmocked request fails the
test). The run timeline uses a controllable fake `EventSource`. Evidence of the last full runs:
`docs/evidence/web-accessibility-e2e.md` and `docs/evidence/wave4-web-accessibility-e2e.md`.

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
  hand-off notice (status `QUEUED`/`WAITING_APPROVAL`/`DEDUPLICATED`, links to the approval to
  review, the plan tab of the case, the run and the case) that receives focus. The UI does not
  navigate away by itself, so the reviewer keeps the finding in view and screen readers announce
  the result. The response is decoded tolerantly (`FindingReproduceOut` per contract, `FindingOut`
  from an API that has not switched yet); a finding shows its `reproduction_run_id`.
- **Case deep links**: `/cases/{id}?tab=plan` (any case tab id) opens that tab, so hand-offs and
  approvals can link to the plan review directly.
- **Campaign live status**: a running campaign is re-fetched every 5 s while the tab is visible
  (paused in background tabs) and its findings are reloaded when `findings_count` changes; the
  status change is announced in a polite live region.
- **Visual lab (FP-09, FT-26)**: the case's visual tab reads `GET /cases/{id}/visual-timeline`.
  `PENDING` is polled every 3 s; `NOT_BUILT` and `FAILED` show the API's reason (or a generic
  next step) with a refresh button — there is no build route, the media worker builds the
  timeline. A `READY` timeline shows: every `blocked`/`unsupported` media tool with its exact
  detail and remediation, notes and truncation; frames in time order (reference, screenshot,
  video keyframe) with their OCR status; the selected frame's stored image (`image_artifact_id`,
  otherwise a link to the source evidence) with numbered OCR boxes, optional word boxes and the
  focused grounding match; the frame's OCR/DOM observations with confidence, review status,
  word count and an evidence link each; region grounding (`POST .../ground`, text and/or
  selector, optional frame; BLOCKED answers show the reason and the OCR remediation; recorded
  queries refresh the timeline; a match can be shown on its frame, which moves focus to the
  viewer and is announced); DOM correlation (`dom_matches`) with the snapshot link; recorded
  differences and a new expected/actual comparison through `POST .../overlays` (pair, tolerance
  0–255, up to 32 normalized masks; images loaded on demand; "evidence, never a verdict");
  overlay images (latest per frame) and the correction history. Manual corrections (`confirm`,
  `reject`, `replace_text`, `set_bbox` with normalized edges, optional reason) are validated
  like the API, keep their idempotency key across retries and replace the timeline with the
  API's answer; the form is opened by a button with `aria-expanded`, takes focus and closes with
  Escape, returning focus. Corrections need `case:write`. Against an API without the timeline
  route (404/405) the lab says so and falls back to the observation-based lab (timeline of
  artifacts, `Locator.bbox` regions, WebVTT captions, `GET .../visual-comparison`).
- **Evidence conflicts (FT-06)**: typed `AnalysisOut.conflicts` (or the `conflict` payload of a
  `CONFLICT` observation) are shown per conflict: kind, severity, blocking, the lowered
  confidence (`confidence_impact`, derived from severity/resolution when absent), the question,
  each side (modality, claim, values/statuses, confidence, extractor, excerpt, evidence link),
  the expected/actual diff (field differences with delta, predicate checks, reference values,
  visual difference refs) and the recorded resolution. Members with `case:write` resolve a conflict
  by choosing which evidence to trust (only the modalities present, or "both") with an optional
  note (≤ 2 000 characters); the analysis is read again afterwards. The UI never derives a root
  cause or verdict of its own; untyped `CONFLICT` observations from older analyses are still
  listed with their sides.
- **Run resume**: a `WAITING_INPUT` run offers "Resume run" (`run:write`) with an optional audited
  reason (≤ 500 characters); the confirmation stays when the API already reports the run back at
  work.
- **Capsule signing (FR-36)**: the capsule page shows the key the manifest was signed with and the
  deployment key from `GET /capsules/signing-key` (key id, fingerprint, PEM, save as
  `bugclone-capsule-key.pem`) and the offline `bugclone capsule verify` command with
  `--public-key … --require-signature --manifest-hash …`. Comparing key ids is a hint only: the
  page says it did not verify the signature itself, flags a key whose id does not match its
  fingerprint, and flags a manifest hash that differs between the capsule and its manifest
  envelope. Portability and experiment summaries of the manifest are shown.
- **Experiments**: the free-form `fault_profile` JSON editor was replaced by a structured
  `FaultProfile` editor (target service, port, protocol, direction, seed, max events and 1–16
  typed scenarios: delay, failure — reset, HTTP 503 or timeout —, retry, duplicate delivery and
  reorder, with their methods/path filters), validated with the domain's bounds before submission
  and sent as `fault`. The seed is
  limited to `Number.MAX_SAFE_INTEGER` because a browser number cannot represent the full
  64-bit range. Revision refs follow `source:<id>`, `commit:<sha>` or `snapshot:sha256:<hex>`;
  `differential` requires a variant ref and `version_variant` takes up to 8 `<service>=<image>`
  arms pinned by digest or an explicit tag other than `latest`, checked client-side. Results show one row per arm (kind,
  ref, matches/samples, interval, negative control, strict verdict — `NOT_EVALUATED` stays
  neutral) and the fault events download.
- **Case approvals**: the case's approvals tab uses the server-side `status`/`approval_type`
  filters and shows all statuses by default (the project inbox keeps pending-only).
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

Every DTO now comes from `types.gen.ts` (contracts 0.11); the UI no longer types API shapes
locally. Remaining gaps, handled defensively:

- `POST /discovery/findings/{id}/reproduce` still declares `response_model=FindingOut` in the API
  (`apps/api/.../routers/discovery.py`), while the contract defines `FindingReproduceOut`. The UI
  accepts both (`FindingHandoff` in `endpoints.ts`).
- `FindingReproduceOut.status` is an open `string`; the UI labels the documented values
  `QUEUED`, `WAITING_APPROVAL`, `DEDUPLICATED` and shows any other value verbatim.
- `PublicationOut.status` is documented as `PENDING_APPROVAL | QUEUED | …`, but the API answers
  `AWAITING_APPROVAL`; the UI follows the API and shows any other value verbatim.
- `TimelineFrame.ocr_status` is an open `string`; the UI labels `OK`, `BLOCKED`, `FAILED`,
  `TIMEOUT`, `SKIPPED` and shows others verbatim.
- There is no route to (re)build a visual timeline: a `NOT_BUILT` or `FAILED` timeline can only
  be refreshed.
- The visual-timeline routes, `POST /cases/{id}/conflicts/{conflict_id}/resolution` and
  `GET /capsules/signing-key` are part of contracts 0.11 but not served by the API in this
  branch; the UI falls back (observation lab), shows the API error (resolution) or says the key
  is not published, and the e2e suite exercises them against the mock only.
- `DatasetOut.graph`, `VisualComparisonOut.regions`, `RunEventOut.payload` keys (`message`,
  `approval_id`) and the audit export response are free-form objects.
- `AnalysisOut.status` is optional and its values are not enumerated, so legacy conflicting
  evidence is also detected from the status.
- `DownloadLinkOut.url` form (absolute vs. relative) is unspecified; both are accepted when they
  point at `/api/v1/artifacts/{id}/download`.

## Known limitations

- Images in the visual lab and comparison are fetched through short-lived links on demand; they
  expire with the link and must be reloaded afterwards.
- The observation fallback of the visual lab reads at most 2 000 observations per case (20 pages
  of 100) and says so when more exist; the timeline view shows what the API returns and its
  `truncated` flag.
- Boxes in the visual lab are edited as numeric edges (0–1), not by dragging on the image.
- The fault seed is limited to `Number.MAX_SAFE_INTEGER` (2^53 − 1) instead of the domain's
  64-bit maximum.
- The e2e `host` network mode (default on Linux) has not been exercised on a Linux host yet; it
  was verified with Docker Desktop on Windows (`bridge`).
- The e2e suite uses a mocked API; a full-stack browser run against the real API and workers is
  not part of this package.

## Cross-package requests

- API: declare `response_model=FindingReproduceOut` on `POST /discovery/findings/{id}/reproduce`;
  serve `GET /cases/{id}/visual-timeline` (+ `/ground`, `/corrections`, `/overlays`),
  `POST /cases/{id}/conflicts/{conflict_id}/resolution` and `GET /capsules/signing-key` as
  specified in contracts 0.11 (the UI already consumes them).
- Domain: align the `PublicationOut.status` description with the API (`AWAITING_APPROVAL`) and
  consider enumerating `FindingReproduceOut.status` and `TimelineFrame.ocr_status`.
- Domain/API: a route to request a (re)build of the visual timeline, so the UI can offer it for
  `NOT_BUILT`/`FAILED` timelines.
- Specs: add `apps/web` to the `test_selectors` of FR-08, FR-26, FR-36, FR-39, FR-44, FP-14,
  FP-15, FP-28, FT-11, BD-12, BD-13, DT-07, NFR-28, T-16 and TH-11 in `specs/traceability.yaml`;
  `scripts/spec/check_traceability.py` passes but warns that the web tests carrying these IDs are
  outside the declared selectors.
