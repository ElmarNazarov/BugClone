# @bugclone/browser-runner

Playwright executor for BugClone `UiAction`s (implementation guide §6 "browser runner contract",
FR-19/FR-23, FP-07, FT-05). It reads `/in/ui-plan.json`, drives Chromium, Firefox or WebKit
against the sandboxed services and **always** writes `/out/ui-result.json`. Infrastructure
problems end up in the result as typed errors. The runner never crashes silently and never
reports a fake success.

- Node >= 22. `playwright-core` is pinned to **1.66.1** and never downloads browsers. They come
  from the `mcr.microsoft.com/playwright:v1.66.1-noble` image (see
  `infrastructure/runner-images/browser-runner`).
- `zod` mirrors of the domain contracts (`UiAction`, `UiStep`, `Selector`, `UiObservation`). A
  drift test compares them with `schemas/*.json`.

## CLI

```text
node dist/cli.js --plan /in/ui-plan.json --out /out/ui-result.json [--timeout-ms N]
node dist/cli.js --probe [--no-launch]          # which engines are installed / launchable
node dist/cli.js --diff a.png --against b.png [--threshold 0-255] [--max-ratio 0-1] [--diff-out mask.png]
```

`--diff` prints a `bugclone.screenshot-diff.v1` report with the sha256 of both inputs, `comparable`,
`differing_pixels`, `ratio`, `max_delta`, `bbox`, `within_tolerance` and `font_profile`. It exits
`0` within the tolerance, `1` when the images differ, and `2` when they cannot be compared
(unreadable, not a PNG, different sizes).

| Exit code | Meaning |
|---|---|
| `0` | All items executed. Individual steps may still have `ok=false`; that is evidence, not an error. |
| `2` | Infrastructure problem: plan invalid, browser unavailable, run deadline hit, or cancelled (SIGTERM/SIGINT). `ui-result.json` explains it. |
| `3` | The result file could not be written. |
| `64` | Usage error. |

On SIGTERM/SIGINT the runner aborts and closes the browsers. If they have not closed after 5 s, it
synchronously flushes the partial result with `infra.errors = ["cancelled: ..."]`.

The library API (`src/index.ts`) exposes `main`, `runDiff`, `PlanExecutor`,
`createPlaywrightLauncher`, `probeBrowsers`, `ENGINE_PINS` / `checkEngineVersion` /
`fontProfile`, the PNG helpers (`decodePng`, `encodePng`, `diffImages`, `diffPngs`), the contract
schemas and the redaction helpers.

## Input: `ui-plan.json`

Guide contract:

```json
{
  "base_urls": {"web": "http://web:3000"},
  "items": [{"phase": "reproduce", "action_index": 0, "action": {"kind": "ui", "service": "web", "browser": "firefox", "viewport": [1280, 800], "steps": [...]}}],
  "artifacts_dir": "/out/artifacts"
}
```

The following keys are optional runner extensions. Unknown keys are ignored and reported in
`notes`.

| Key | Default | Purpose |
|---|---|---|
| `profile` | `{locale: "en-US", timezone_id: "UTC", color_scheme: "light", reduced_motion: "reduce", forced_colors: "none", dialog_policy: "accept", ...}` | Device profile: `device` (Playwright descriptor name), `device_scale_factor`, `user_agent`, `is_mobile`, `has_touch`, `ignore_https_errors`, `fixed_time`. |
| `actors` | `{}` | `actor -> {extra_http_headers, http_credentials}` for `UiAction.actor`. |
| `allow_origins` | `[]` | Extra origins the page may reach, on top of `base_urls`. Everything else is blocked. |
| `screenshot_on_failure` | `true` | Saves a `-failure.png` when a step fails. |
| `max_text_chars` | `2000` | Bounds observed text and values. |
| `run_timeout_ms` | none | Overall run deadline. `--timeout-ms` also sets it. |

### Steps

| Action | `target` | `value` | Observation |
|---|---|---|---|
| `goto` | none | none | `url`, `details.http_status`. `url` must be a service-relative path starting with `/`. |
| `click` | yes | `""` (single), `double` or `right` | `url` |
| `fill` | yes | the text to enter | `details.value`; password fields are reported as `[masked]` |
| `select` | yes | option value | `details.value` |
| `press` | optional | key name | `url` |
| `check` | yes | `true` / `false` | `details.value` |
| `expect_visible` | yes | none | `visible`, and `text` when visible (for `ui_text` checks on the same selector) |
| `expect_text` | yes | expected substring (whitespace-normalized) | `text`, `visible` |
| `wait_for` | optional | with a target: `visible` / `hidden` / `attached` / `detached`; without: `load` / `domcontentloaded` / `networkidle`, or `url` set to the expected path | `visible` / `details.count` |
| `screenshot` | optional | `full_page` | `screenshot_ref` |

Selectors use the guide's fallback order: role (+name), then testid, then text, then css.
Resolution polls until the step timeout. The first strategy that resolves to exactly one element
wins. If every strategy that matched found several elements, the step fails as
`selector_ambiguous`. `nth` picks an element explicitly.

### Failure semantics

- **Expectation steps** (`expect_visible`, `expect_text`) that observe a different UI record
  `ok=false` and `error = "expectation_failed: ..."`. The action continues, because the
  observation is the evidence.
- **Any other step failure** (`selector_not_found`, `selector_ambiguous`, `timeout`,
  `navigation_failed`, `egress_blocked`, `target_closed`, `action_failed`, `invalid_step`,
  `unknown_service`) stops that action. Its remaining steps are recorded as
  `skipped: previous step failed`. A failure screenshot is attached when possible.
- **Infrastructure failures** (`browser_unavailable`, `context_failed`, `deadline_exceeded`,
  `cancelled`) produce observations for every affected step and are appended to `infra.errors`
  with remediation text.

## Output: `ui-result.json`

Guide keys: `observations` (one `UiObservation` per step, in order), `infra`
(`browser_available`, `errors`) and `screenshots` (`name`, `sha256`, `path`).

The runner adds the following extension keys:

- `schema_version` (`bugclone.ui-result.v1`)
- `runner`, the actual `browsers` versions, and `sessions` (the exact context profile used)
- `details[]` (`value`, `count`, `selector_strategy`, `http_status`, `duration_ms`,
  `text_truncated`, `failure_screenshot` per observation)
- `console_errors`, `failed_requests`, `dialogs`
- `notes`, timing, and the extra infra fields `timed_out`, `runner_ok` and
  `blocked_egress_attempts`
- `screenshot_diffs[]` (FP-07): for each screenshot step that ran in several engines with an
  otherwise identical action, a pixel diff against the first engine in chromium, firefox, webkit
  order. Each entry has `baseline` / `candidate` (browser, action index, artifact name),
  `comparable`, `reason`, size, `differing_pixels`, `ratio`, `max_delta`, `threshold` (16),
  `bbox`, `mask` (an extra `ui-diff-*.png` artifact in `screenshots`) and `font_profile`

## Determinism and isolation

- Each `(browser, viewport, actor)` gets a fresh context. Contexts use a fixed locale and
  timezone, reduced motion, a fixed colour scheme and forced colours, service workers blocked, no
  downloads, no permissions, and screenshots in CSS pixels with animations disabled.
- Egress is default-deny. `context.route` aborts every request whose origin is not in
  `base_urls`/`allow_origins`, and WebSockets to other origins are closed. Attempts are counted;
  navigations to blocked origins fail as `egress_blocked`.
- Every step has its own timeout (`timeout_ms`, 100 ms to 120 s), bounded by the run deadline.
- Collections are bounded. Every URL in console errors, failed requests and errors is redacted:
  secret query parameters are replaced by `REDACTED`, userinfo and fragments are dropped, and
  token- or email-like path segments are masked. Text is masked for bearer tokens, JWTs,
  `key=value` secrets and emails. Raw plan values are never echoed in validation errors.

## Tests

```text
pnpm test                 # vitest unit tests (fake Playwright), no browsers needed
pnpm typecheck
uv run pytest packages/browser-runner -m docker   # builds the image, runs it against a sidecar app
```

- The real-engine suite (`test/browsers`, `pnpm test:browsers`) needs installed browsers. It runs
  inside the image's `test` stage, which the Docker pytest builds and executes, so browsers are
  never installed on the host.
- The Docker tests run the image hardened like the launcher should: read-only rootfs, a
  `--tmpfs /tmp`, cap-drop ALL, no-new-privileges, pids/memory limits, and a sidecar on an
  `--internal` network. They cover a three-engine plan validated with the domain `UiObservation` /
  `InfraStatus`, the invalid-plan result, SIGTERM partial flush, and a non-root probe.
- Vitest IDs are carried in `describe` names, e.g. `FR-23`, `FP-07`, `FT-05`, `TH-04`.

## Engine pins

`src/engines.ts` pins each engine build that playwright-core 1.66.1 ships, copied from its
`browsers.json`:

| Engine | Version | Playwright revision |
|---|---|---|
| chromium (Chrome for Testing) | 161.0.8219.4 | 1260 |
| firefox | 162.0.1 | 1589 |
| webkit | 27.2 | 2413 |

`test/engines.test.ts` fails when the installed playwright-core reports anything else, so a version
bump has to update the pins. At run time, a launched version that differs from its pin is added
to `notes`. The probe reports `expected_version` and `version_matches`.

## Decisions

- **One page per session key.** Steps of all items with the same `(browser, viewport, actor)`
  share one context and page, so a `reproduce` phase can continue where `setup` left off. Each
  engine is launched once per run.
- **Expectation failures do not abort the action.** The guide asks for observations, and the
  oracle decides. Any other failure aborts, because later steps would act on an unknown state.
- **Ambiguous selectors are errors**, never a silent first match (R11: no fragile selectors).
- **Dialogs** are accepted by default (`profile.dialog_policy` can switch to `dismiss`). Each
  dialog is recorded with its message masked.
- **Actors without configured credentials** run anonymously, with a note in `notes`.
- **HSTS-preloaded single-label hosts.** Hosts such as `web` or `app` are HSTS-preloaded TLDs,
  so Chromium and Firefox force them to HTTPS, and `http://web:3000` fails with SSL errors.
  - Firefox is launched with `network.stricttransportsecurity.preloadlist=false`.
  - Chromium runs as the full Chrome for Testing build (`channel: "chromium"`, new headless).
    The runner writes a managed `HSTSPolicyBypassList` policy for the plan's single-label hosts.
    The headless shell ignores policies.
  - WebKit is unaffected.
  - Dotted aliases under such TLDs (e.g. `api.web`) are not covered.
  - The hint is added to `navigation_failed` errors.
- **uid/gid 10001 and HOME=/tmp/bugclone** in the image. The runner image uses the same user, so
  the launcher starts every executor with `--user 10001:10001`. A read-only rootfs only needs one
  tmpfs at `/tmp` (Firefox needs a writable profile home); the runner creates HOME before the
  first browser launch because the tmpfs starts empty.
- **`expect_visible` also reads the element text.** `bugclone_oracle` evaluates a `ui_text` check
  against the observations of steps with the same target, and approved oracles often probe a
  summary with `expect_visible` only. Reading the text is best effort; visibility is the result.
- The Docker pytest lives in `integration/`, not `tests/`, to keep pytest discovery out of the
  vitest folders.
- **Version drift is recorded, not blocking.** The engine version is recorded next to every
  verdict, so a drifted engine still produces valid evidence for that version. The note and
  `version_matches: false` make the drift visible, and the pin test stops it at build time.
- **Screenshot diffs use a stdlib PNG codec** (`node:zlib`), so no image dependency is added to
  the runner. A pixel differs when any RGBA channel differs by more than the threshold: 16 in
  plans, 0 by default in `--diff`. Below that is anti-aliasing noise between engines.
  Interlaced PNGs and images over 40 megapixels are refused rather than guessed.
- **The first engine in chromium, firefox, webkit order is the diff baseline**, independent of
  item order, so the same plan always produces the same pairs. Screenshots kept for diffs are
  bounded (64 MiB, 32 comparisons); anything over the budget is noted and not compared.
- **The fixed font profile lives in the image** (`fonts.conf`), not in the page. CSS font
  overrides would change the application under test.

## Contract gaps

The repo-wide domain contracts were not changed. The runner defines locally:

- `UiObservation` has no `value` or `count` fields. Observed input values, match counts, HTTP
  status of `goto` and selector strategy are therefore in `details[i]` (same order as
  `observations`).
- `ui-result.json` has no domain model (`UiResult`), so it is mirrored here with
  `schema_version: bugclone.ui-result.v1`. The extension keys are listed above.
- No domain `BrowserProfile` / `DeviceProfile` for UI runs exists, so a local `profile` plan key
  is used. `schemas/device-profile.v1.json` describes something else.
- Actor credentials have no domain contract. The local `actors` map supplies them.
- `screenshot_ref` is the runner-local artifact name (`ui-<phase>-a<i>-s<j>-<browser>.png`),
  hashed in `screenshots[]`. Mapping it to a stored artifact id is the launcher's job.
- `infra` carries `timed_out`, `runner_ok` and `blocked_egress_attempts`, which are `InfraStatus`
  fields the guide's runner output did not list.
- `screenshot_diffs` and the probe's `expected_version`, `version_matches` and `font_profile` have
  no domain contract. They are extension keys, and the Python launcher reads the probe keys
  tolerantly (`bugclone_runner.browser_engines`).

## Cross-package requests

- `packages/domain`: a `UiResult` model with `screenshot_diffs` and a browser-engine profile
  (`browser`, `browser_version`, `expected_version`, `font_profile`, `image_digest`) would replace
  the local mirrors here and in `bugclone_runner.browser_engines`.

## Known limitations

- `goto` urls must be service-relative. Cross-service navigation goes through links or `base_urls`
  of the action's own service.
- Chromium device emulation (`is_mobile`) is not supported by Firefox. It is dropped with a note.
- No video and no trace recording (not in the wave-1 scope).
- Screenshot diffs compare pixels only. They cannot say whether a difference is a bug or an
  engine's normal rendering. The per-engine verdicts of a cross-browser experiment come from the
  oracle's checks, never from a diff.
