# Evidence: web UI accessibility gate and keyboard flow (NFR-27, FP-31, T-26, FT-26)

This record states what was run, where, by what and with which raw results. It is an
**automated agent record**, not a maintainer approval: the checks were run by an automated coding
agent (the wave-3 web implementer of the BugClone workflow), and no human reviewed the results
before this file was written.

## Context

| Item            | Value                                                                                      |
| --------------- | ------------------------------------------------------------------------------------------ |
| Report date            | 2026-11-25 (final run 00:56:15Z–00:56:56Z UTC)                                              |
| Run by          | Automated coding agent (not a maintainer)                                                  |
| Branch / commit | `wave3/web` at `b9ea27d` (code under test; README and this file were committed afterwards) |
| Host OS         | Windows 11 Pro 10.0.26300                                                                  |
| Node / pnpm     | Node v26.13.0, pnpm 10.34.10                                                               |
| Docker          | Docker Desktop, engine 29.7.2 (linux/amd64)                                                |
| Browser image   | `mcr.microsoft.com/playwright:v1.66.1-noble`, image id `sha256:6e51ecafc37cbc4a35e851b5610767561f89e7f0de7d2e91032b74a24f854199` |
| Test libraries  | `@playwright/test` 1.66.1, `@axe-core/playwright` 4.14.1, Chromium from the image          |
| Network mode    | `bridge` (browser reaches the app through `host.docker.internal`)                          |
| Data            | Synthetic only: the API is mocked in the browser (`apps/web/e2e/mock-api.ts`); downloads go through the real proxy to a synthetic upstream (`apps/web/e2e/upstream.ts`) |

## What the suite checks

- `apps/web/e2e/accessibility.spec.ts`:
  - an axe scan with the tags `wcag2a`, `wcag2aa`, `wcag21a`, `wcag21aa` and `wcag22aa` of 22
    screens, each in the light and the dark theme (44 tests). The screens are sign-in, first run
    with no projects, projects, project overview, the new-case wizard, case overview, case
    analysis, case plan review, the visual lab (empty and with a grounded screenshot selected),
    case experiments, a run in progress, the approvals inbox, approval review, project runs,
    project artifacts, integrations, discovery, experiment results, a fix proposal, a capsule
    and capabilities. Any violation fails the test, whatever its impact level;
  - the main screens in Russian on a 390×844 viewport: an axe scan plus a check that the page
    does not scroll horizontally (1 test);
  - FT-26: a blocked media tool is shown with its exact reason and remediation (1 test).
- `apps/web/e2e/keyboard-flow.spec.ts`:
  - T-26: using the keyboard only, the test creates a case, reviews and approves its plan, starts
    a run, cancels it and downloads the capsule. The downloaded bytes are compared, and the test
    asserts that no API route outside the mock was requested (1 test);
  - FP-31: the language switch is reachable by keyboard and persists across reloads (1 test).

## Commands and raw results (final run)

All commands were run from the worktree root.

| Command                                                                              | Exit | Result                                           |
| ------------------------------------------------------------------------------------ | ---- | ------------------------------------------------ |
| `pnpm --filter @bugclone/web lint`                                                   | 0    | 0 errors, 0 warnings (`--max-warnings 0`)        |
| `pnpm --filter @bugclone/web typecheck`                                              | 0    | `next typegen` + `tsc --noEmit` clean            |
| `pnpm --filter @bugclone/web test`                                                   | 0    | 23 files, 156 passed, 0 failed, 0 skipped        |
| `pnpm --filter @bugclone/web build`                                                  | 0    | standalone `server.js` produced                  |
| `pnpm -r test`                                                                       | 0    | sdk-typescript 176, browser-runner 71, capture-extension 104, web 156 passed; 0 failed |
| `pnpm --filter @bugclone/web test:e2e`                                               | 0    | 48 passed, 0 failed, 0 skipped, 0 flaky (34.6 s); `results.json` stats `{"expected":48,"skipped":0,"unexpected":0,"flaky":0}` |
| `DOCKER_HOST=tcp://127.0.0.1:9 E2E_SKIP_BUILD=1 node scripts/e2e.mjs` (in `apps/web`) | 2    | prints `BLOCKED: Docker is not available (...)` plus the remediation; no test is reported as run |

After the run, `docker ps -a --filter name=bctest-` listed no containers. The runner removed the
browser container `bctest-web-e2e-73adede8` and stopped the web server itself.

## Earlier runs on the same day

These runs found real defects, which were fixed before the final run:

| Run | Result                 | Findings and fixes                                                                                          |
| --- | ---------------------- | ----------------------------------------------------------------------------------------------------------- |
| 1   | 35 passed, 9 failed    | The project approvals, runs and artifacts pages answered HTTP 500, because server pages called functions exported from `"use client"` modules. Fixed in `75ebe9b`, which also adds `apps/web/src/app/server-boundary.test.ts`. Other failures in this run: horizontal overflow at 390 px (in Russian), a language-test locator that did not follow the translated label, and the download test (Chromium's download manager bypasses page routing). |
| 2   | 41 passed, 3 failed    | axe `label-content-name-mismatch` (serious) on the approvals inbox links, in both themes. The phone test had no running run to cancel. |
| 3   | 47 passed, 1 failed    | axe `target-size` (serious) on breadcrumb links on a phone.                                                  |
| 4   | 48 passed              | Not applicable: no failures. The fixes for runs 2 and 3 (accessible names that start with the visible text, 24 px breadcrumb targets, wrapping badges, shrinkable grid and key-value columns) are in `97c96aa`. |

There were also two runs of a temporary diagnostic spec, used to locate the overflowing elements
and to inspect the download. That spec was deleted and never committed.

## Limits of this evidence

- The API is mocked, so these runs show how the UI behaves against the contract shapes in the
  mock. They do not show a full-stack run against the real API and workers.
- Only Chromium was used, and only the `bridge` network mode on Windows was exercised. The Linux
  `host` network mode has not been run.
- An axe scan with no violations does not prove WCAG conformance. Manual screen-reader testing
  was not performed.
