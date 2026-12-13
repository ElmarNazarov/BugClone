# Evidence: wave-4 web screens — axe gate and keyboard flows (NFR-27, FP-31, T-26, FT-26, FP-09, FT-06)

This record states what was run, where, by what and with which raw results. It is an
**automated agent record**, not a maintainer approval: the checks were run by an automated coding
agent (the wave-4 web implementer of the BugClone workflow), and no human reviewed the results
before this file was written. It extends `docs/evidence/web-accessibility-e2e.md` (wave 3) to the
screens added in wave 4.

## Context

| Item            | Value                                                                                      |
| --------------- | ------------------------------------------------------------------------------------------ |
| Report date            | 2026-12-13 (final e2e run started 10:02:25Z UTC, 175.9 s)                                   |
| Run by          | Automated coding agent (not a maintainer)                                                  |
| Branch / commit | `wave4/web`; the final e2e run used a working tree identical to commit `7e8a25e`           |
| Host OS         | Windows 11 Pro 10.0.26300                                                                  |
| Node / pnpm     | Node v26.13.0, pnpm 10.34.10                                                               |
| Docker          | Docker Desktop, engine 29.7.2 (linux/amd64)                                                |
| Browser image   | `mcr.microsoft.com/playwright:v1.66.1-noble`, image id `sha256:6e51ecafc37cbc4a35e851b5610767561f89e7f0de7d2e91032b74a24f854199` |
| Test libraries  | `@playwright/test` 1.66.1, `@axe-core/playwright` 4.14.1, Chromium from the image          |
| Network mode    | `bridge` (browser reaches the app through `host.docker.internal`)                          |
| Data            | Synthetic only: the API is mocked in the browser (`apps/web/e2e/mock-api.ts`)              |

## What was added to the suite

- `apps/web/e2e/mock-api.ts` now serves, with synthetic data: a `READY` visual timeline (a
  reference and a screenshot frame, OCR observations with word boxes, a DOM match, a recorded
  difference, `tesseract` supported and `ffmpeg` blocked with detail and remediation) and its
  `ground`, `corrections` and `overlays` routes; a typed evidence conflict in the analysis and the
  conflict resolution route; a run in `WAITING_INPUT` and the resume route; a cross-browser
  experiment with per-browser arms and a fault-injection experiment with a fault events artifact;
  the capsule signing key and the manifest envelope (`{manifest, manifest_hash}`) with a synthetic
  signature naming that key; case approvals with `status`/`approval_type` filters. A scenario flag
  keeps an API without the visual-timeline route (404) to cover the observation fallback.
- `apps/web/e2e/accessibility.spec.ts` scans 32 screens (was 22) in the light and the dark theme.
  New screens: the case analysis with an evidence conflict and its resolution form; the visual
  timeline lab; the lab with an open correction form (box editor), a grounding result and a new
  comparison; the observation fallback lab (empty and with a grounded screenshot); the fault
  profile editor with two scenarios and validation errors shown; filtered case approvals; a run
  waiting for input; experiment arms per browser; experiment fault events; the capsule signing key
  with the PEM expanded and the verification command. The FT-26 check now covers the BLOCKED tool
  in the timeline lab and in the observation fallback.
- `apps/web/e2e/keyboard-flow.spec.ts` adds two keyboard-only flows (no mouse events):
  - FP-09 / FT-06: on the visual lab, resolve the evidence conflict (radio group with arrow keys,
    note, submit; the analysis is read again and reports the conflict resolved), select the
    screenshot frame, open the correction form (focus moves into it), close it with Escape (focus
    returns to the button), reopen it, choose "Replace the text" with arrow keys, edit and save the
    text, then ground a text and show the match on its frame. The requests, their bodies and
    idempotency keys are asserted, and no request may reach a route outside the mock;
  - FR-39: resume a run that waits for input with an audited reason.

## Commands and raw results

All commands were run from the worktree root.

| Command                                     | Exit | Result                                                                                 |
| ------------------------------------------- | ---- | -------------------------------------------------------------------------------------- |
| `pnpm --filter @bugclone/web test:e2e` (run 1) | 1 | 68 passed, 1 failed (1.6 min)                                                          |
| `pnpm --filter @bugclone/web test:e2e` (run 2, final) | 0 | 69 passed, 0 failed, 0 skipped, 0 flaky (2.9 min); `results.json` stats `{"expected":69,"skipped":0,"unexpected":0,"flaky":0}` |
| `pnpm --filter @bugclone/web lint`          | 0    | 0 errors, 0 warnings (`--max-warnings 0`)                                              |
| `pnpm --filter @bugclone/web typecheck`     | 0    | `next typegen` + `tsc --noEmit` clean                                                  |
| `pnpm --filter @bugclone/web test`          | 0    | 25 files, 185 passed, 0 failed, 0 skipped                                              |
| `pnpm --filter @bugclone/web build`         | 0    | standalone `server.js` produced                                                        |

Run 1 found a real defect: after "Resume run", the API answered with the run already back at
work, the resume panel (shown only for `WAITING_INPUT`) disappeared and took its confirmation with
it, so the user got no feedback. The fix (commit `ad306a2`) keeps the confirmation on the run page;
a unit test covers it. Run 2 passed every test. Each run removed its browser container
(`bctest-web-e2e-*`) and stopped the web server.

## Limits of this evidence

- The API is mocked, so these runs show how the UI behaves against the contract 0.11 shapes in the
  mock. The visual-timeline routes, the conflict resolution route and the signing-key route are
  not served by the API in this branch, so no run against the real API covered them.
- Only Chromium was used, and only the `bridge` network mode on Windows was exercised.
- An axe scan with no violations does not prove WCAG conformance. Manual screen-reader testing
  was not performed.
