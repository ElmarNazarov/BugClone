# Contributing to BugClone

Thank you for helping! BugClone is developed spec-first: every change starts from a requirement with a
stable ID in [`specs/requirements.yaml`](specs/requirements.yaml) and is traced from requirement to feature
spec, code and tests. The full product specification (the Master) is maintained internally and is not
published; the requirement index, the feature specs in [`specs/`](specs/) and the
[ADRs](docs/adr/README.md) are the public sources. Please read this page before opening a pull request.

By participating you agree to follow the [Code of Conduct](CODE_OF_CONDUCT.md). Security issues go
to the private process in [SECURITY.md](SECURITY.md), never to public issues.

## Development setup

Requirements: Docker, uv 0.11+, Git, Node.js 24+ with pnpm 10, a Rust toolchain for the engine, and
optionally `just`.

```sh
uv sync --all-packages
pnpm install
just check            # ruff, mypy, spec check, schema drift
just test-unit        # Python unit tests, cargo test, JavaScript tests
just test-contract    # contract tests and schema export check
```

Docker-based suites (`just test-integration`, `just test-e2e`, `just test-security`,
`just test-reliability`) need a running Docker daemon; tests that need Docker skip cleanly
without it. On Windows hosts with Application Control, run pytest as `uv run python -m pytest`
(see [Troubleshooting](docs/troubleshooting.md#windows-application-control)).

## Spec-driven workflow

1. **Find the requirement.** Every requirement has a stable ID (`FR-25`, `NFR-02`, `TH-05`, `BD-12`,
   …) in [`specs/requirements.yaml`](specs/requirements.yaml). Changes that alter scope, thresholds,
   privacy rules, licences or public contracts need a change request first (open an issue with the
   change-request template); the maintainers decide them.
2. **Update the feature spec** in `specs/NNN-<feature>/` (`spec.md`, `plan.md`, `tasks.md`), following the
   structure of the existing feature folders (front matter, required sections, tasks with
   `Requirements`, `Depends on`, `Files`, `Verify` and `Status` lines).
3. **Write the tests first** and mark them with the requirement and test IDs they verify:

   ```python
   @pytest.mark.req("FR-25", "T-13")
   def test_verified_requires_negative_control() -> None: ...
   ```

   Rust tests use a `// req: FR-25` comment, TypeScript tests put the ID in the test name
   (`"[FR-25] …"`).
4. **Implement** within the package that owns the code. Shared types live in `packages/domain`;
   never redefine them. Export schemas after contract changes:
   `uv run bugclone-export-schemas --out schemas`.
5. **Run the checks**: `just check`, the relevant test suites, and `just spec-trace`.
6. **Record decisions**: architecture decisions as ADRs in [`docs/adr/`](docs/adr/README.md),
   requirement interpretations in the decision register.

## Pull requests

* Keep pull requests focused; use [Conventional Commits](https://www.conventionalcommits.org/)
  (`feat(api): …`, `fix(runner): …`, `docs: …`).
* Fill in the pull request template: requirement IDs, spec links, tests, security and privacy
  impact.
* CI must be green: lint, type check, unit and contract tests, Rust and TypeScript tests, schema
  drift and the spec guard.
* At least one review from a code owner is required; changes to security boundaries need a review
  from the security owners.

## Rules for every change (contributors and coding agents)

* **Never change requirements silently.** Scope, thresholds, privacy rules, licences and public
  contracts change only through a change request approved by the maintainers.
* **Never fabricate tests, results, benchmarks, approvals or evidence.** A skipped, blocked or
  unsupported test is reported as such, with the reason. Only maintainers approve a specification
  revision, accept evidence or confirm decisions; contributors and agents never write
  `approved: true`, `accepted: true` or a `maintainer:<name>` attribution, and never run
  `scripts/spec/maintainer.py`.
* **Verdicts come from the deterministic oracle and the verification gate only**, never from model output.
* **Tests first** for behavioural changes. Every behavioural test carries its requirement IDs:
  `@pytest.mark.req("FR-..", "T-..")` in Python, `// req: ID` in Rust, `[ID]` in TypeScript test titles.
* **Contracts first**: change `packages/domain`, regenerate `schemas/`
  (`uv run python -m bugclone_domain.schemas --out schemas`) and keep `just spec-contract-check` green.
* **No secrets and synthetic data only**: no secrets, tokens, raw uploads or raw dataset values in code,
  logs, exceptions, fixtures, prompts or commits; tests, demos and benchmarks use synthetic data.
* **Conventional Commits**, small atomic commits, no AI attribution trailers.
* Before a pull request run `just check`, `just test-unit`, `just test-contract` and `just spec-trace`
  (plus `just test-integration` when runtime code changes). Without the internal specification some spec
  checks print `SKIPPED` lines with the reason (see [`scripts/spec/README.md`](scripts/spec/README.md));
  that is expected, everything else must pass.

## Engineering rules

* Python 3.12 with type hints; `ruff check` and `ruff format` clean; mypy for typed packages.
* No `shell=True`, no `eval`/`exec` of untrusted input, parameterized SQL only, argument-list
  subprocesses.
* Never log or embed secrets, tokens, raw uploads or dataset values — not in logs, exceptions,
  metrics, traces or test snapshots. Use synthetic data and seeded canaries in tests.
* Missing host tools must produce an honest `BLOCKED` or `unsupported` result with remediation,
  never a fake success.
* Docker images use pinned tags, never `latest`. Docker test resources are named `bctest-*` and
  always cleaned up; tests use ephemeral ports, never 7460–7462.
* Files are UTF-8 without BOM with LF line endings.
* Never commit secrets, `.env` files, build outputs, `node_modules`, `.venv` or `target/`.

## Licensing

BugClone is licensed under the [Apache License 2.0](LICENSE). By submitting a contribution you
agree that it is licensed under the same terms (Apache-2.0, section 5). New dependencies must use a
licence compatible with Apache-2.0 distribution; the dependency review blocks GPL and AGPL
dependencies.
