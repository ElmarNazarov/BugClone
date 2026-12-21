# AGENTS.md — rules for AI coding agents and contributors

## Sources of truth

1. `docs/specifications/technical-specification.md` (Master, Russian) — requirements with stable IDs.
2. `.specify/memory/constitution.md` — engineering principles.
3. `specs/NNN-slug/spec.md`, `plan.md`, `tasks.md` — the feature you are working on.
4. `docs/architecture/implementation-guide.md` — repository map, toolchain, ports, conventions.
5. `docs/adr/` — architectural decisions; `docs/specifications/decisions.md` — decisions and gaps.

Code is never a source of requirements. If the sources conflict, stop and record a blocker.

## Hard rules

- **Never change requirements silently.** Scope, thresholds, privacy rules, licences and public
  contracts change only through the change-control process (Master §20.7) with maintainer approval.
- **Never fabricate tests, results, benchmarks, approvals or evidence.** A test that is skipped,
  blocked or unsupported is reported as such, with the reason.
- **Never record a maintainer decision.** Approving the Master revision, accepting evidence and
  confirming decisions belong to the maintainer: agents do not run `scripts/spec/maintainer.py` and
  never write `approved: true`, `accepted: true` or `by: maintainer:<name>`.
- **Never assign a verdict from model output.** Only the deterministic oracle and verification gate
  decide (Constitution I).
- **Never simulate success** when a host tool is missing (tesseract, ffmpeg, Java, .NET, Android SDK,
  Xcode, MSVC, runsc, Kubernetes): return a typed `BLOCKED`/unsupported result with remediation.
- **Never weaken security boundaries**: no `shell=True`, no `eval`/`exec` of untrusted input,
  parameterized SQL only, argv-list subprocesses, no secrets, tokens, raw uploads or raw dataset
  values in logs, exceptions, fixtures, prompts or commits. The Docker socket is mounted only into the
  trusted local worker.
- **Synthetic data only** in tests, demos and benchmarks.
- **Contracts first**: change `packages/domain`, regenerate `schemas/` (`uv run python -m bugclone_domain.schemas --out schemas`), keep
  `just spec-contract-check` green.
- **Test first** for behavioural changes; every behavioural test carries
  `@pytest.mark.req("FR-..", "T-..")` (Rust: `// req: ID`; TypeScript: `[ID]` in the test title).

## Workflow

1. Find the IDs and the feature spec for your change (`specs/traceability.yaml`).
2. Update spec/plan/tasks first if the change is not yet specified; run `just spec-check`.
3. Write failing tests, implement, refactor.
4. Run `just check`, `just test-unit`, `just test-contract`, `just spec-trace` (and the Docker suites
   `just test-integration` when your change touches runtime code).
5. Open a PR using the template: IDs, spec links, tests, contract diff, security notes, evidence.

## Conventions

- Python 3.12, uv workspace, hatchling src layout, ruff (line length 120), mypy strict for packages.
- Files are UTF-8 without BOM with LF line endings.
- Conventional Commits; small atomic commits; no AI attribution trailers.
- Ports: API 7460, Web 7461, MCP 7462 — tests use ephemeral ports. Docker test resources are prefixed
  `bctest-` and always cleaned up.
- On Windows hosts with Application Control, run `uv run python -m pytest` instead of `uv run pytest`.
