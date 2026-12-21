# Automated agent review: NFR-28 re-run (English-first, translatable UI, optional Russian)

**Report committed** 2026-12-21

> **Automated agent review, pending maintainer acceptance.** An automated agent collected the facts
> below with deterministic scans and tests; it is not a maintainer review and does not accept
> NFR-28. Result: **pass** — the one gap of the previous review
> ([evidence-review-nfr-28.md](evidence-review-nfr-28.md), missing root README) is closed.

| Field | Value |
|---|---|
| Requirement | NFR-28 (Master §13.3): English-first README, CLI/API errors and docs; UI strings translatable; optional Russian translation (SHOULD) |
| Reviewed tree | `main` at `1c194f345954f4b7effad98a98fc8dbba4c12349` |
| Executed by | automated agent; not a maintainer review |
| Host | Windows 11 Pro 10.0.26300, Python 3.12 (uv workspace), Node.js 26.13.0, vitest from `apps/web/node_modules` |
| Commands | `uv run python scripts/spec/review_scan.py --only language --json`; in `apps/web`: `node_modules/.bin/vitest run src/i18n src/components/shell.test.tsx src/features/projects/projects.test.tsx` |
| Raw output | [data/language-scan-2026-12-21.json](data/language-scan-2026-12-21.json) |

## Criteria and observations

| # | Criterion (from the Master text) | Observation | Assessment |
|---|---|---|---|
| 1 | English-first **README** | `README.md` is tracked at the repository root (185 lines, no Cyrillic). It describes the product, the quick start, the project stage, links the [Russian quick start](../ru/quickstart.md), `AGENTS.md` and the Apache-2.0 licence. The scan reports `root_readme: true`. | met |
| 2 | English docs | 232 English Markdown files scanned for Cyrillic; 5 files with 7 lines, all intended: `docs/index.md` line 16 (link label to the Russian quick start); `apps/web/README.md` lines 285–286 (the Russian terminology glossary for translators); `packages/oracle/README.md` lines 120–121 (quoted Russian wording of the Master spec); two evidence reports quoting Russian strings they reviewed. The Russian internal working log of the 2026-12-01 review is no longer in the repository. | met |
| 3 | English CLI/API errors | 457 first-party Python source files scanned; 16 string literals with Cyrillic, the same 16 as on 2026-12-01: regular expressions that *recognise* Russian input in `packages/analysis/src/bugclone_analysis/injection.py` (4, prompt-injection patterns) and `workers/media-worker/src/bugclone_media/statements.py` (12, Russian HTTP-status phrasing). None is a message shown to a user; `apps/api/src`, `apps/cli/src` and `mcp/server/src` contain no Cyrillic source text. | met |
| 4 | Translatable UI strings | The Web UI renders through the catalogs `apps/web/src/i18n/messages/en.ts` and `ru.ts`. | met |
| 5 | Optional Russian translation (SHOULD) | Both catalogs have 1008 keys. The NFR-28 vitest suites passed: 4 files, 26 tests (Russian covers every English key with a non-empty string and matching placeholders; switching locale re-renders and persists; pages render in Russian). `docs/ru/quickstart.md` is the Russian quick start. | met |

## Limits of this review

The scans detect Cyrillic text, not English quality or completeness; no human read the
documentation for clarity. CLI and API messages built from f-strings were checked for Cyrillic only.
