# Automated agent review: NFR-28 (English-first, translatable UI, optional Russian)

**Report committed** 2026-12-01

> **Automated agent review, pending maintainer acceptance.** An automated agent collected the facts
> below with deterministic scans and tests; it is not a maintainer review and does not accept
> NFR-28. Result: **partial** — one required artifact (the English README) is missing.

| Field | Value |
|---|---|
| Requirement | NFR-28 (Master §13.3): English-first README, CLI/API errors and docs; UI strings translatable; optional Russian translation (SHOULD) |
| Reviewed tree | `wave3/evidence` at `aa409e1` (base `main` `071ddf8`) |
| Executed by | automated agent (wave-3 evidence task); not a maintainer review |
| Host | Windows 11 Pro 10.0.26300, Python 3.12.9, Node.js 26.13.0, pnpm 10.34.10 |
| Commands | `uv run python scripts/spec/review_scan.py --only language --json`; `pnpm exec vitest run src/i18n src/components/shell.test.tsx src/features/projects/projects.test.tsx` in `apps/web` |

## Criteria and observations

| # | Criterion (from the Master text) | Observation | Assessment |
|---|---|---|---|
| 1 | English-first **README** | No `README.md` is tracked at the repository root (`git ls-files` lists none). 44 package READMEs exist and are English. | **not met** — root file, proposed below |
| 2 | English docs | 158 tracked English Markdown files outside `docs/ru/`, `docs/specifications/` and `.specify/` were scanned for Cyrillic. Two hits: `docs/index.md` line 16 is the intended link label "на русском" to the Russian quickstart; `docs/progress-log.md` (133 lines) is the project's internal working log, written in Russian. | met for user documentation; the progress log is an internal record, not product documentation (maintainer to confirm) |
| 3 | English CLI/API errors | 428 first-party Python source files (`apps`, `packages`, `workers`, `adapters`, `mcp`, `integrations`, tests excluded) contain 16 string literals with Cyrillic, all inside regular expressions that *recognise* Russian input: prompt-injection patterns in `packages/analysis/src/bugclone_analysis/injection.py` (4) and Russian HTTP-status phrasing in `workers/media-worker/src/bugclone_media/statements.py` (12). None is a message shown to a user; no Cyrillic literal exists in `apps/api` or `apps/cli`. | met |
| 4 | Translatable UI strings | The Web UI renders through message catalogs `apps/web/src/i18n/messages/en.ts` and `ru.ts`; the locale comes from the `bc_locale` cookie, else `Accept-Language` (ru* → Russian), else English. | met |
| 5 | Optional Russian translation (SHOULD) | Both catalogs have 1008 keys. The vitest suites tagged NFR-28 passed: 3 files, 18 tests (Russian covers every English key with a non-empty string and matching placeholders; switching to Russian re-renders every label and persists the choice; the projects page renders in Russian). `docs/ru/quickstart.md` (114 lines) is the Russian quickstart. | met |

## Proposed changes (not applied)

* **Root `README.md`** (integrator; root files are outside this task's ownership): add an English
  README with the one-paragraph product description, the quickstart commands from
  [`docs/getting-started.md`](../getting-started.md), links to [`docs/index.md`](../index.md) and the
  [Russian quickstart](../ru/quickstart.md), the licence (Apache-2.0) and the contribution rules
  (`AGENTS.md`).
* Maintainer decision: whether `docs/progress-log.md` should stay Russian as an internal log or move
  out of `docs/` (it is the only Russian page in the English documentation tree).

## Limits of this review

The scans detect Cyrillic text, not English quality or completeness; no human read the documentation
for clarity. CLI and API messages built from f-strings were checked for Cyrillic only.
