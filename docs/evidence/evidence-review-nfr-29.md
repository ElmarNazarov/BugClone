# Automated agent review: NFR-29 (fictional demo data, no proprietary information or credentials)

**Report committed** 2026-12-01

> **Automated agent review, pending maintainer acceptance.** An automated agent ran the scans below
> and read every flagged line; it is not a maintainer review and does not accept NFR-29. Result:
> **pass with one recommendation** (test fixtures use e-mail domains that are not reserved).

| Field | Value |
|---|---|
| Requirement | NFR-29 (Master §13.3): the public demo uses fictional data; no proprietary information of the organisation named in the Master, no access credentials |
| Reviewed tree | `wave3/evidence` at `867bd32` (base `main` `c8a9e2f`) |
| Executed by | automated agent (wave-3 evidence task); not a maintainer review |
| Command | `uv run python scripts/spec/review_scan.py --only demo-data --json` (values of matches are never printed; findings name file, line and kind) |
| Scope | tracked text files under `examples/` (94), `benchmarks/cases/` (15), `tests/` (19) and every `tests`, `fixtures`, `testdata`, `golden` directory of the packages (223): 343 files |

## Observations

| Check | Raw result | Review of every hit |
|---|---|---|
| Mentions of the proprietary organisation (Latin and Cyrillic spellings) | 0 | — |
| Binary files (images, archives, capsules, video) that would need a manual look | 0 | — |
| E-mail domains | `example.invalid` 256, `example.test` 41, `example.com` 30, `x.test` 8, `corp.example` 4, `example.org` 4, `acme.test` 2, `shop.test` 1, and **outside reserved names**: `corpmail-synthetic.com` 10, `mailbox.io` 6, `corp-mail.io` 2, `corp.io` 1 | All 19 non-reserved addresses are invented person names in privacy-detector and media-parser tests (`packages/privacy/tests/` 9, `workers/media-worker/tests/` 10). They are synthetic, but the domains are not RFC 2606/6761 reserved names, so they may belong to real third parties. The demo applications' reference data (`examples/*/reference/`) use only `example.invalid` (241 addresses). |
| Credential-shaped strings (private keys, AWS/GitHub/Slack/LLM-provider keys, JWTs, connection strings with an inline password) | 69 in 29 files: GitHub-token shape 22, connection string 15, AWS key id 12, JWT 7, Slack token 6, private-key header 5, LLM-provider key 2 | Every hit is in a test of a redaction, secret-detection or log-filter feature and is an obvious placeholder (`ghp_abcdefghijklmnopqrstuvwxyz0123456789`, `AKIAABCDEFGHIJKLMNOP`, `xoxb-123456789012-abcdefghijkl`, passwords such as `pass`, `hunter2`, `changeme`, JWTs with payloads such as `{"sub":"1"}` or `{"sub":"test"}`). Private-key hits are header lines with at most one line of body (`…syntheticKeyMaterialOnlyForTests…` or a single 64-character line); none is a usable key. Hosts are placeholders (`db`, `db.internal`, `127.0.0.1`, `*.test`, `example.com`); `host.io` and `api.github.com` appear only as URL shapes with fake userinfo. No hit is in `examples/` or `benchmarks/cases/`. |
| Demo database passwords | `examples/*/compose.yaml` require `DEMO_DB_PASSWORD` from the environment (`${DEMO_DB_PASSWORD:?…}`) and document generating a random value; the app manifests list `POSTGRES_PASSWORD` under `env_keys` (injected at run time) | no committed password |

## Recommendation (not applied: the files belong to other owners)

Replace the four non-reserved test domains with reserved ones (for example `corpmail.example`,
`mailbox.test`) in `packages/privacy/tests/` (privacy owner) and `workers/media-worker/tests/`
(media-worker owner). The detectors under test match any domain, so the change does not weaken
the tests.

## Limits of this review

Pattern scans find known credential shapes and e-mail addresses; they cannot prove that names,
addresses or business data are fictional. The reviewer read the flagged lines and sampled the demo
reference data, but did not read every fixture row. Files outside the scanned directories (source
code, documentation) were not part of this check.
