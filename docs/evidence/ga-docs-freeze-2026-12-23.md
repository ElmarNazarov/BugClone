# GA documents and v1 contract freeze (stage 29, item 8.2), 2026-12-23

> Automated agent record, pending maintainer acceptance. It records what was built and run; it accepts
> nothing and records no maintainer decision.

## Scope

Master stage 29 (GA), item 8.2: compatibility matrix, published capsule examples, API and schema v1
freeze, upgrade guide from pre-release versions, supported-versions and security-fix policy. Features
`specs/026-benchmark-final-release` and `specs/012-release-docs-extensibility`; requirements FR-48,
NFR-21, FP-30, T-17, T-32.

Base: `origin/main` 709f7198. Branch `feat/ga-docs-freeze`.

## Deliverables

| Item | Files | State |
|---|---|---|
| (a) Compatibility matrix | [docs/compatibility-matrix.md](../compatibility-matrix.md) | written from CI workflows and evidence records only; untested ranges marked *not tested* |
| (b) Sample capsules | [examples/sample-capsules](../../examples/sample-capsules/README.md), `tests/contract/test_sample_capsules.py`, `.github/workflows/sample-capsules.yml` | two signed capsules exported by the product; verified locally; replay runs in CI |
| (c) v1 contract baseline | [contracts/v1](../../specs/026-benchmark-final-release/contracts/v1/README.md), `scripts/spec/check_contract_freeze.py`, `tests/contract/test_contract_freeze.py` | baseline and check in place; the freeze decision is a **proposal** |
| (d) Upgrade guide | [docs/upgrade-guide.md](../upgrade-guide.md) | procedure for 0.x to 1.0; no 1.0 build exists, so no upgrade was performed |
| (e) Support policy | [docs/support-policy.md](../support-policy.md), `SECURITY.md` | versioning from Master §19.10; open items marked *proposed* |

## What is frozen and what is proposed

Enforced now (rules that the Master already sets): NFR-21 backward compatibility within a major
version, checked against the baseline of the REST API (`/api/v1`), the CLI (commands, options, exit
codes 0 and 10–15), the MCP tools (tool contract `1`), every JSON schema under `schemas/` (capsule
`bugclone.capsule.v1` included) and the protocol identifiers. No version identifier was changed.

Proposed, for the maintainer (listed in the baseline README): accepting this baseline as the 1.0
freeze point; `CONTRACTS_VERSION` 0.13 → 1.0 and `TOOL_VERSION` 0.9.0 → 1.0.0 in the release commit;
a deprecation window (at least two minor releases and six months, removal only in a major); refreshing
the baseline at each release; the rule for newly required fields in REST response DTOs; which
interfaces are not public; support of untested combinations. The deprecation register is empty.

## Sample capsules

Produced by the `capsule-replay` workflow on this branch (run 51165826039, all four jobs green,
including "Replay both variants on a fresh runner"): the demo run of `demo-order-system`
(`SOURCE_REFERENCE`) and of `demo-source-included` (`SOURCE_INCLUDED`), each
`VERIFIED_REPRODUCTION` with 3 of 3 matching replays and a passing negative control, exported and
signed by the stack's capsule key.

| Capsule | SHA-256 of capsule.bcz | Manifest hash | Local verification |
|---|---|---|---|
| order-system-source-reference | `fbeed3c7…026e6c` | `sha256:a79399a6…c77449` | valid, signature verified, warning `IMAGE_NOT_DIGEST_PINNED` |
| source-included | `5406ad55…7beb26` | `sha256:3d5a2641…efc9139` | valid, signature verified, warning `IMAGE_NOT_DIGEST_PINNED` |

The replay of the checked-in files on a fresh runner is the `sample-capsules` workflow; its run on the
pull request is recorded below once it completes.

## Commands run locally

Host: Windows 11 Pro 10.0.26300, Python 3.12 from the repository's `.venv` (Application Control
blocks the worktree interpreter), `PYTHONPATH` set to the worktree's `src` directories. No Docker
image was built (disk space).

| Command | Result |
|---|---|
| `python scripts/spec/validate.py` | OK (warning: the Master revision is a draft baseline, not approved) |
| `python scripts/dev/docs_check.py` | OK: 297 Markdown files, 823 links |
| `python scripts/spec/check_contract_drift.py` | OK; both sample `manifest.json` files validate against `capsule.v1.json` |
| `python scripts/spec/check_contract_freeze.py` | OK: 0 unregistered breaking, 0 registered, 0 version bumps, 0 additive |
| `python scripts/spec/analyze.py --check` | OK: every `analyze.md` current, 0 errors |
| `python scripts/spec/check_traceability.py` | OK (existing warnings about tests outside declared selectors) |
| `python -m ruff check .` and `ruff format --check` | all checks passed; 1210 files formatted |
| `python -m pytest -m "not integration and not docker and not e2e and not slow" tests/contract` | 398 passed, 25 deselected |

`tests/contract/test_contract_freeze.py` (10 tests) failed before the baseline existed (2 failures:
missing baseline) and passed after `--init`; `tests/contract/test_sample_capsules.py` has 5 tests.

## Not done here

* `specs/026-benchmark-final-release/tasks.md` is unchanged: re-deriving `analyze.md` needs the
  recorded test runs of every feature. The new files belong to GA-03 (final release) scope.
* Items 8.1 (signed tags, packages, images), 8.3–8.5 (independent install, independent user, final
  approval) are outside this change.
* The compatibility matrix found stale statements in `docs/known-limitations.md` (native and cluster
  profiles); they were updated with links to the stage 22 and 24 records. `README.md` line 103 still
  says the native tools and Kubernetes were absent on the reference host, which is true of that host.

## CI on the pull request

Pull request #55, head c7203ef3: every check green.

| Workflow run | Jobs | Result |
|---|---|---|
| ci 51168519972 | Spec guard and contracts (includes `check_contract_freeze.py` on Linux against the baseline generated on Windows), Python lint, types and tests, Rust engine, TypeScript packages | pass |
| sample-capsules 51168520116 | Verify and replay the published sample capsules (`ubuntu-24.04`) | pass |
| coverage 51168519791, codeql 51168519824, review 51168519664, guard 51168519782 | — | pass |

In run 51168520116, both `capsule.bcz` files matched their SHA-256 values and passed `bugclone capsule verify` with
signature and manifest hash. The `SOURCE_INCLUDED` replay returned `VERIFIED_REPRODUCTION` with a passing negative
control. The `SOURCE_REFERENCE` replay without a source was refused with `SOURCE_REQUIRED` (exit code 13). With
the exact demo revision it passed the `VERIFIED_REPRODUCTION`, `source_verified` and negative-control check. With
the fixed revision it was refused with `SOURCE_MISMATCH` (exit code 14) after 0 repetitions.
