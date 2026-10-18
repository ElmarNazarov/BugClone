# BugClone Capture (browser extension)

BugClone Capture is an opt-in Manifest V3 extension for Chromium-based browsers and Firefox
(FR-06, FP-08, spec §12.2). It records a redacted bug reproduction from **one tab and one
origin**, lets the user review and redact it locally, and exports a `.bugclone-evidence.json`
that matches `bugclone_domain.models.evidence.EvidenceBundle`. Uploading to a configured BugClone
API is optional.

## What is captured, and what never is

| Captured (only while recording, only from the allowlisted origin) | Never captured |
|---|---|
| User steps: click, input (that a field was edited), submit, navigation, with locator candidates (`testid=`, `role=…[name=…]`, `text=`, `css=`) | Input values, keystrokes, `checked`/`selected` state |
| Console errors, uncaught errors, unhandled rejections (class + masked message) | Events in password, OTP, payment or identity fields: not recorded at all, only counted |
| Network summaries: method, URL (secret query params stripped, other values masked), status, duration; failed resources | Request/response headers, cookies, bodies (an opt-in setting records only the JSON *shape* of same-origin responses: keys and type names) |
| Screenshot (`captureVisibleTab`) with every form field blacked out automatically | Frames, other tabs, other origins (cross-origin URLs are reduced to the origin) |
| Masked DOM snapshot of the visible page: no scripts, handlers, iframes, hidden inputs or form state; emails, long numbers and tokens masked | Anything before Start, after Stop, or while paused |

Redaction runs inside the page, in the content script, **before** data reaches the extension's
buffer (FT-07). The background enforces the scope again: only the recorded tab's top frame on an
allowlisted origin, only while recording, with bounded sizes.

## Using it

1. Build: `pnpm install`, then `pnpm build`. This produces `dist/chromium` and `dist/firefox`.
   Load the folder unpacked: `chrome://extensions` → Developer mode → *Load unpacked*, or
   `about:debugging` → *Load Temporary Add-on* → `dist/firefox/manifest.json`.
2. Open the page to record and click the toolbar button, then **Start recording this tab**. The
   browser asks for access to that one origin. A red *BugClone is recording this tab* indicator
   with a **Stop** button stays on the page.
3. Reproduce the bug. *Mark bug moment*, *Screenshot* and *DOM snapshot* are in the popup.
   *Pause* stops recording until *Resume*.
4. **Stop**, then **Review & export**. The preview page lists every event, request and console
   error with checkboxes, shows the redactions applied, and lets you draw black boxes on
   screenshots. Snapshots render in a sandboxed iframe that cannot fetch anything.
5. Download the bundle (`.json`), or the bundle plus artifacts (`.zip`), or **Upload to
   BugClone** when configured. Then **Discard**.

Optional upload settings live on the options page: API URL, token, project id and an optional
case id. Saving asks for host permission for exactly that API origin. Plain `http` is only
accepted for `localhost` / `127.0.0.1`. Uploads use `POST /api/v1/projects/{id}/artifacts` for
each artifact and then the bundle, followed by `POST /api/v1/cases/{id}/artifacts` when a case
is set. API error envelopes (including `APPROVAL_REQUIRED`) are shown to the user.

## Layout

| Path | Contents |
|---|---|
| `src/shared/redact.ts` | URL and text redaction, sensitive-field detection |
| `src/shared/dom.ts` | Masked DOM serializer; sensitive rectangles for screenshot masking |
| `src/shared/locators.ts` | Locator candidates (role/testid first, values never read) |
| `src/shared/capture.ts` | Page-hook payloads and user steps → redacted capture items |
| `src/shared/session.ts` | Pure session state machine: opt-in states, allowlist, limits, TTL |
| `src/shared/bundle.ts`, `zip.ts` | EvidenceBundle export with `sha256:` artifact references; deterministic zip |
| `src/shared/settings.ts`, `upload.ts` | Settings validation; upload client |
| `src/shared/manifest.ts`, `scripts/build.mjs` | Per-target MV3 manifests; esbuild IIFE bundles and generated icons |
| `src/background/` | Controller behind an injectable `Platform` (storage, scripting, tabs) and screenshot masking |
| `src/content/index.ts` | Content script: indicator, user steps, hook bridge, snapshots |
| `src/content/page-hook.ts` | Self-contained main-world hook: console, errors, fetch/XHR, failed resources, SPA navigation |
| `src/ui/` | Popup, options and review/export pages |

## Permissions

The manifest requests `activeTab`, `alarms`, `scripting` and `storage`. Host access is
**optional** (`http://*/*`, `https://*/*`) and is requested at runtime for exactly one origin:
the recorded page, or the API. There are no `content_scripts`, `host_permissions`,
`web_accessible_resources`, `tabs`, `webRequest` or `downloads` permissions.

The extension-page CSP is `script-src 'self'; object-src 'none'; base-uri 'none'; form-action
'none'`, and `incognito` is `not_allowed`.

Firefox differences are applied at build time:

- `background.scripts` instead of `service_worker`.
- `browser_specific_settings.gecko` (id `capture-extension@bugclone.dev`,
  `strict_min_version` 140, Android 142).
- `data_collection_permissions`: `required: ["none"]`, optional `websiteActivity` and
  `websiteContent`, requested when the user uploads.

## Tests

```text
pnpm typecheck
pnpm test                       # vitest (happy-dom): 104 tests
pnpm lint:firefox               # Mozilla addons-linter on dist/firefox
uv run pytest apps/capture-extension -m docker   # real Chromium end-to-end (see below)
```

The vitest suites cover:

- redaction and masking;
- the DOM serializer;
- locators and payload processing;
- the session state machine (allowlist, limits, expiry);
- bundle export validated with ajv against `schemas/evidence-bundle.v1.json`;
- zip, settings and upload (fake fetch);
- the background controller (fake platform), the page hook and the content script;
- manifests and build output, including a check that the serialized page hook is
  self-contained, and `addons-linter` with zero errors and warnings.

Requirement IDs are carried in `describe` names: `FR-06`, `FP-08`, `FT-07`, `TH-05`, `§12.2`.

`integration/test_capture_extension_chromium.py` builds the Chromium package and loads it into
Chrome for Testing inside the `bugclone/browser-runner:dev` image. The container runs non-root
with a read-only rootfs and no capabilities. `integration/e2e-chromium.mjs` then:

- records a session on a local test app through the real background, content script and hook,
  using trusted Playwright input;
- takes a screenshot (the input fields are verified to be black pixels);
- takes a DOM snapshot;
- navigates off-origin;
- exports through the preview page's download buttons.

The Python test validates the downloaded bundle and zip with the domain `EvidenceBundle`,
checks the hash references, and asserts that none of the app's secrets or PII appear in any
exported file. Automation can neither answer the permission prompt nor click the toolbar button,
so that test loads a copy whose manifest also declares `host_permissions: ["<all_urls>"]`. All
code is the shipped build.

## Decisions

- **Memory-only buffer instead of an encrypted disk buffer.** FP-08 asks for an "encrypted local
  buffer/automatic expiration". Captures live only in `storage.session`, which is held in memory,
  never written to disk, unavailable to content scripts, and cleared when the browser closes. An
  encryption key would have to live in the same memory, so encryption would add nothing.
  - Expiration: a sliding inactivity TTL (default 60 min, configurable 5–240) enforced on every
    access and by a 1-minute `alarms` sweep.
  - Closing the tab discards its capture.
- **Top frame only.** Iframes are neither recorded nor serialized (they become placeholders). This
  keeps the "single allowlisted origin" guarantee simple and strict.
- **Navigation away from the origin** records one `navigation` event with
  `url_pattern: "[outside origin allowlist]"` and nothing else, until the tab returns to the
  origin. Then the recorder is re-attached automatically.
- **Input steps** are one event per field edit burst (700 ms debounce), stamped at the last edit
  and flushed before a click or submit, so steps keep their real order. Exported events are
  sorted by `relative_ms`.
- **Locator candidates** are strongest first: testid, then role with accessible name (only
  content-named roles take their name from text), then text, stable `#id`, then a short css
  path. Generated ids (`react-select-123`, `:r1:`) are ignored. Names are masked and bounded.
- **Artifacts and roles.**
  - `screenshot-N.png` → `screenshot`.
  - `dom-snapshot-N.html` and `network.json` (full request summaries) → `other`.
  - `console-errors.log` (one line per error) → `log`.
  - The bundle → `evidence_bundle`.
  - Events reference artifacts as `sha256:<hex>`.
- **Upload consent on Firefox** (data collection permissions) is requested when the user
  uploads, because recording alone keeps everything in the browser.
- **The page hook is identified by a per-session nonce.** It lives in the page's main world, so a
  hostile page can read the nonce and inject fake console/network observations into the user's
  own capture. Those still pass redaction and the user's review. User steps only come from
  trusted (`isTrusted`) events, and the in-page Stop button ignores synthetic clicks.
- **Build with esbuild** into IIFE bundles (no ES-module workers, works in both browsers).
  Syntax-only minification removes dead per-target branches and keeps the code readable for store
  review.
- **The token is stored in `storage.local`** of the extension (browser profile storage, not
  synced). It is only sent in the `Authorization` header to the configured origin, with
  `credentials: "omit"` and `redirect: "error"`.

## Contract gaps

The domain contract was not changed. Local models used instead:

- `CaptureEvent` has no duration or message fields. Request durations, full redacted URLs and
  console messages are therefore in the `network.json` / `console-errors.log` artifacts, which
  the events reference by hash.
- `ArtifactRole` has no `dom_snapshot` (or `network_log`) role, so DOM snapshots and
  `network.json` are uploaded as `other`.
- The EvidenceBundle has no field for the per-kind redaction counters. They are rendered as
  human-readable strings in `redactions[]`.
- No contract exists for the recorder session or for extension settings. They are local types in
  `src/shared/types.ts`.

## Known limitations

- **Firefox is checked statically only**: addons-linter plus manifest tests. Playwright cannot
  load extensions into Firefox, so the real-browser end-to-end test runs on Chromium only.
- **Console errors emitted while a page is loading are missed.** After a full page reload the
  recorder is re-injected when the load completes, so errors emitted during the load are not
  captured. Failed resources of that load are still reported (buffered resource timing). SPA
  navigations are unaffected.
- **Firefox popup.** If the popup closes while Firefox shows the origin permission prompt, click
  **Start** again; the grant is remembered.
- **Screenshots need the toolbar button.** Screenshots need the `activeTab` grant that opening
  the popup from the toolbar gives.
- **Restricted pages cannot be recorded.** Browser pages, web stores, `file://` and PDF viewers
  report "could not be started".
