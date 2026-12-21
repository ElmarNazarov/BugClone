# Automated agent review: NFR-29 re-run (fictional demo data, no proprietary information or credentials)

**Report committed** 2026-12-21

> **Automated agent review, pending maintainer acceptance.** An automated agent ran the scan below
> and read every flagged line; it is not a maintainer review and does not accept NFR-29.
> Result: **pass** — the recommendation of the previous review
> ([evidence-review-nfr-29.md](evidence-review-nfr-29.md)) is resolved.

| Field | Value |
|---|---|
| Requirement | NFR-29 (Master §13.3): the public demo uses fictional data; no proprietary information of the organisation named in the Master, no access credentials |
| Reviewed tree | `main` at `1c194f345954f4b7effad98a98fc8dbba4c12349` |
| Executed by | automated agent; not a maintainer review |
| Command | `uv run python scripts/spec/review_scan.py --only demo-data --json` (values of matches are never printed; findings name file, line and kind) |
| Tools | uv workspace Python 3.12, ruff 0.17.8 (not used by the scan) |
| Raw output | [data/review-scan-2026-12-21.json](data/review-scan-2026-12-21.json) |
| Scope | 1777 tracked files; 440 text files under `examples/`, `benchmarks/cases/`, `tests/` and every `tests`, `fixtures`, `testdata`, `golden` directory of the packages |

## Observations

| Check | Raw result | Review of every hit |
|---|---|---|
| Mentions of the proprietary organisation (Latin and Cyrillic spellings) | 0 | — |
| Binary files that would need a manual look | 0 | — |
| E-mail domains | `example.invalid` 258, `example.com` 46, `example.test` 45, `x.test` 10, `example.org` 8, `corp.example` 4, `mailbox.test` 4, `shop.test` 3, `acme.test` 2, `bugclone.test` 2, `corp.test` 1 | **0 addresses outside RFC 2606/6761 reserved names.** The four non-reserved domains reported on 2026-12-01 (`corpmail-synthetic.com`, `mailbox.io`, `corp-mail.io`, `corp.io`) no longer occur in any tracked file except the archived 2026-12-01 scan output. |
| Credential-shaped strings | 77 hits in 35 files: GitHub-token shape 27, connection string with password 17, AWS key id 12, JWT 7, Slack token 6, private-key header 6, LLM-provider key 2 | The reviewer printed and read every flagged line. All 77 are in test files (none in `examples/` or `benchmarks/cases/`), and every one is an input or assertion of a redaction, secret-detection, log-filter or token-injection test, or a DSN built at run time from a test container's generated password. Values are obvious placeholders (`ghp_abcdefghijklmnopqrstuvwxyz0123456789`, `ghp_SyntheticTestToken000000000000000000`, `AKIAABCDEFGHIJKLMNOP`, `xoxb-123456789012-abcdefghijkl`, `sk-live-0123456789abcdefghijklmnopqrstuv`, passwords `pass`, `hunter2`, `changeme`, `p4ssw0rd`). Private-key hits are header lines with at most one line of body; none is a usable key. The 8 hits more than on 2026-12-01 come from tests added in wave 4 (CLI/SDK/API GitHub-token injection and Helm DSN placeholders) and follow the same pattern. |
| Demo database passwords | unchanged: `examples/*/compose.yaml` require `DEMO_DB_PASSWORD` from the environment | no committed password |

## Limits of this review

Pattern scans find known credential shapes and e-mail addresses; they cannot prove that names,
addresses or business data are fictional. The reviewer read every flagged line and relied on the
2026-12-01 sample of the demo reference data; fixture rows were not all read. Source code and
documentation outside the scanned directories were not part of this check.
