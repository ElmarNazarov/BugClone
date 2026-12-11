# Evidence: client packages, wave 4 (SDKs, CLI, MCP server)

What was run, where, by whom and with which raw result. This file records test and lint runs only. It
is not a review or an approval: an automated agent ran the commands, and no maintainer has reviewed the
result (automated agent review, pending maintainer acceptance).

| Field | Value |
|---|---|
| Run by | An automated coding agent (wave 4 "clients" implementer). This is not a maintainer approval. |
| Report date | 2026-12-11; the full suite (run 9) ran from about 10:30:35Z to 10:39:48Z |
| Branch | `wave4/clients`, worktree `.claude/worktrees/wf_d7d12817-e94-5`, based on `34d787e` |
| Host | Windows 11 Pro 10.0.26300 (x86_64), Docker Engine 29.7.2 reachable |
| Toolchain | uv 0.11.32, Python 3.12.9, Node.js v26.13.0, pnpm 10.34.10, TypeScript 7 (`tsc`), vitest 5.1.2 |
| Environment | `BUGCLONE_ENGINE_IMAGE=bugclone/engine:dev` for the pytest runs |
| Data | Synthetic only: generated PNGs, `synthetic log line` text, `example.com`/`.test` hosts, the `examples/warehouse-crm` replica, a synthetic capsule signed with a fixed, public, test-only Ed25519 seed (`packages/sdk-typescript/tests/fixtures/make_signed_capsule.py`). |

## Commands and results

| # | Command (from the repository root unless noted) | Result |
|---|---|---|
| 1 | `uv run python -m pytest -q -p no:cacheprovider packages/sdk-python apps/cli mcp/server -rs` | 364 passed, 0 failed, 7 skipped (172.80 s). The Docker-marked `apps/cli/tests/test_cli_local.py::test_doctor_against_real_docker` ran (Docker was reachable). |
| 2 | `uv run python packages/sdk-python/tools/generate_sync.py --check` | exit 0: the sync client has no drift |
| 3 | `uv run ruff check` and `uv run ruff format --check` on `packages/sdk-python packages/sdk-typescript apps/cli mcp/server` | all checks passed; 83 files already formatted |
| 4 | `MYPYPATH=<every src dir> uv run python -m mypy packages/sdk-python/src apps/cli/src mcp/server/src` | Success: no issues found in 43 source files (the wave-3 record listed 11 findings in `errors.py`, `runtime.py`, `core.py` and `system.py`; they are fixed on this branch) |
| 5 | `pnpm --filter @bugclone/sdk lint` (`tsc --noEmit`, `prettier --check`, type drift check) | exit 0; "All matched files use Prettier code style!"; "api-types.ts is up to date" |
| 6 | `pnpm --filter @bugclone/sdk typecheck` and `pnpm --filter @bugclone/sdk build` | exit 0 for both |
| 7 | `pnpm --filter @bugclone/sdk test` | 8 files, 263 passed, 0 failed, 3 skipped (266). The real-API file ran: 12 passed, 3 skipped. |
| 8 | `uv run python packages/sdk-typescript/tests/fixtures/make_signed_capsule.py`, then `bugclone_sdk.signing.verify_capsule_signature` on the written `.bcz` and on the manifest text | the Python verifier reported `verified` for both; the same fixture is what the TypeScript verifier is tested against |
| 9 | `uv run python -m pytest -q -p no:cacheprovider -m "not docker and not e2e and not slow and not integration" -rs` | 2878 passed, 0 failed, 10 skipped, 147 deselected (553.59 s); the task baseline was 2789 passed, 3 skipped |

## Skips and their reasons

Every skip names its reason; none is reported as a pass.

- **Wave-4 API routes not served by this API build** (the API builder's work is not merged into this
  worktree). The tests ask the app under test whether it serves the route (its OpenAPI paths) and skip
  with the route named:
  - `GET /api/v1/capsules/signing-key`: `packages/sdk-python/tests/test_real_api.py`,
    `apps/cli/tests/test_cli_real_api.py`, `packages/sdk-typescript/tests/real-api.test.ts`.
  - `GET /api/v1/cases/{case_id}/visual-timeline`: the same three files.
  - `POST /api/v1/cases/{case_id}/conflicts/{conflict_id}/resolution`: the same three files.
- **Typed fault profiles**: `mcp/server/tests/test_tools_wave4.py` skips the typed `ExperimentCreate.fault`
  case because the experiment service of this API build validates only the legacy `fault_profile`.
- **Host privilege** (run 9 only, packages this branch does not own): three skips because this Windows
  host does not grant the privilege to create symbolic links (`packages/capsule/tests/test_inspect.py`,
  `adapters/apps/tests/test_detection.py`, `adapters/apps/tests/test_inspect.py`).

## What the wave-4 tests exercise

- **Python SDK**: contracts 0.11 DTOs re-exported from `bugclone_domain`; `download_capsule` deciding on
  the export approval's status (pending, approved, consumed against the real API; the other states with
  respx); `list_case_approvals` with `status` and `approval_type` against the real API; `resume_run`
  against the real API including the `run.resume` outbox count (one per pause); masked artifact view and
  retention dry run against the real API; offline signature verification (`test_signing.py`) with
  capsules signed by the real `bugclone_capsule` signer; the shared `bugclone_sdk.paging` helpers.
- **CLI**: `doctor` checks CPU threads and memory against the NFR-01 profiles (warn below 4 threads /
  16 GiB, report the reference profile); `capsule signing-key` and `capsule verify-signature`;
  `replay --source DIR --allow-dependency-egress` with an orchestrator double; export waiting for the
  human decision; visual timeline, conflicts, run resume, typed faults and data-access commands.
- **MCP server**: approval filters, run resume, masked artifact view (restricted artifacts never served),
  visual timeline (read-only), signing key and experiment tools against the real API in-process; the Host
  header allow-list honours ports (loopback any-port is the documented rule) and refuses malformed hosts.
- **TypeScript SDK**: the same client surface as the Python SDK; canonical JSON checked against vectors
  produced by `bugclone_domain.canonical` and signature checks against the Python-signed fixture (`.bcz`
  stored and deflated, capsule folder, manifest text, envelope; tampering, unsigned, other key, bad
  signature, hash mismatch).

## What this record does not show

- No measurement on the NFR-01 reference host (Linux, 8 CPU threads, 32 GiB RAM, 100 GB free disk): the
  `doctor` resource rows are asserted only with monkeypatched readings; on this Windows host they ran
  inside the Docker-marked doctor test, which does not assert them.
- No run against an API build that serves the wave-4 routes listed above.
