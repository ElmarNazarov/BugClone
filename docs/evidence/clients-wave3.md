# Evidence: client packages, wave 3 (SDKs, CLI, MCP server)

What was run, where, by whom and with which raw result. This file records test runs only. It is
not a review or an approval: an automated agent ran the commands, and no maintainer has reviewed the
result.

| Field | Value |
|---|---|
| Run by | An automated coding agent (wave 3 "clients" implementer). This is not a maintainer approval. |
| Report date | 2026-11-22; full suite from 00:51:37Z to 00:58:38Z |
| Branch | `wave3/clients`, worktree `.claude/worktrees/wf_fd941f5f-ff7-3`, based on `071ddf8` |
| Host | Windows 11 Pro 10.0.26300 (x86_64). No Docker suites were run. |
| Toolchain | uv 0.11.32, Python 3.12.9, Node.js v26.13.0, pnpm 10.34.10, TypeScript 7 (`tsc`), vitest 5.1.2 |
| Data | Synthetic only: generated PNGs, `synthetic log line` text, the `examples/warehouse-crm` replica, and `ghp_SyntheticTestToken…` placeholder tokens. |

## Commands and results

| # | Command (from the repository root unless noted) | Result |
|---|---|---|
| 1 | `uv run python -m pytest packages/sdk-python apps/cli mcp/server -q -p no:cacheprovider` | 310 passed, 0 failed, 0 skipped (136.08 s) |
| 2 | `uv run python tools/generate_sync.py --check` (in `packages/sdk-python`) | exit 0: the sync client has no drift |
| 3 | `pnpm install --frozen-lockfile` | lockfile up to date; `pnpm-lock.yaml` unchanged |
| 4 | `pnpm --filter @bugclone/sdk lint` (`tsc --noEmit`, `prettier --check`, type drift check) | exit 0; "api-types.ts is up to date" |
| 5 | `pnpm --filter @bugclone/sdk typecheck` and `pnpm --filter @bugclone/sdk build` | exit 0 for both |
| 6 | `npx vitest run` (in `packages/sdk-typescript`) | 6 files, 212 passed, 0 failed, 0 skipped. This includes the 10 real-API tests in `tests/real-api.test.ts`, which ran (they were not skipped). |
| 7 | `uv run ruff check` and `uv run ruff format --check` on `packages/sdk-python apps/cli mcp/server packages/sdk-typescript` | all checks passed; 76 files already formatted |
| 8 | `uv run python -m mypy packages/domain/src packages/sdk-python/src mcp/server/src apps/cli/src` | 11 findings, none in `mcp/server`. All 11 are in lines this branch did not change: 1 in `bugclone_sdk/errors.py:92` and 10 in `bugclone_cli/runtime.py`, `core.py` and `commands/system.py` (POSIX-only `os` attributes on Windows, unused ignores, dict typing). |
| 9 | `uv run python -m pytest -q -p no:cacheprovider -m "not docker and not e2e and not slow and not integration"` | 2552 passed, 1 failed, 17 skipped, 130 deselected (415.32 s) |

### Run 9: the failure and the skips

- **Failure.** `benchmarks/runner/tests/test_stack_backend.py::test_contract_missing_discovery_routes_block_with_remediation`
  failed. The test expects the blocked reason "discovery API not available"; the result is blocked
  instead with "invariant allocation-lte-order-v1 is PROPOSED, not APPROVED". This failure was
  already in the wave-3 baseline. It is not in a package this branch owns, and this branch did not
  change it.
- **MCP discovery tests.** The two MCP discovery tests that failed in the baseline now pass. They
  were rewritten against the real API routes, with no fake router:
  - `mcp/server/tests/test_discovery.py::test_discovery_tools_report_unsupported_when_the_api_lacks_the_module`
  - `mcp/server/tests/test_discovery.py::test_discovery_flow_against_the_real_api`
- **Skips.** Each of the 17 skips gives its reason:
  - 15 skips: `bugclone-engine` binary not found (remediation: `just build-engine`).
  - 2 skips: this host does not grant the privilege to create symbolic links.

## What the real-API suites exercise

- **Python SDK** (`packages/sdk-python/tests/test_real_api.py`). Runs over the in-process ASGI
  transport.
- **CLI** (`apps/cli/tests/test_cli_real_api.py`). Runs uvicorn on an ephemeral 127.0.0.1 port.
- **MCP server** (`mcp/server/tests/`). Runs in-memory sessions against `create_app`.
  - `test_discovery.py` builds an app variant without the discovery routers, for the `unsupported`
    case.
  - `test_discovery.py` also runs the full flow: a service principal's campaign waits for a
    START_DISCOVERY approval that the human owner decides over REST; the in-process discovery worker
    runs; then status, coverage and findings; triage that only a human may do; and a reproduction
    hand-off that waits for LAUNCH_PLAN.
  - `test_tools_platform.py` covers visual comparison, experiments and `compare_fix`.
- **TypeScript SDK** (`packages/sdk-typescript/tests/real-api.test.ts`). `tests/real-api/harness.py`
  serves `bugclone_api` with uvicorn on an ephemeral 127.0.0.1 port. Worker progress (run
  transitions, capsule builds, fix proposal results, adapter trust policy and the discovery worker) is
  simulated through the API's own services over a stdin/stdout control channel.

Every one of these suites uses a temp home and a migrated SQLite database. None uses `~/.bugclone`
or ports 7460-7462. A verdict comes only from the API's run outcome; no client assigns one.
