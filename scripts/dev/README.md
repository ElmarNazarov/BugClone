# scripts/dev — cross-platform developer commands

Python helpers called by the root `justfile` (`uv run python scripts/dev/<script>.py`). They run
external tools with argv lists (no shell), work identically on Windows, macOS and Linux, and report
one of three outcomes:

* `OK` — the step ran and succeeded (exit 0);
* `SKIP` — nothing to do yet, with the reason (exit 0), e.g. the Rust engine is not in the checkout;
* `BLOCKED` — a required tool is missing, with remediation (exit 2). Failures exit 1 (or the tool's
  own exit status).

| Recipe | Script | Behaviour |
|---|---|---|
| `just test-unit` (Rust part) | `run_rust_tests.py` | `cargo test --manifest-path packages/engine-rs/Cargo.toml`; finds Cargo in `~/.cargo/bin` when it is not on `PATH` |
| `just test-unit` (JS part) | `run_js_tests.py` | `pnpm -r --if-present run test` when pnpm workspace packages exist and dependencies are installed |
| `just build-engine` | `build_engine.py` | `cargo build --release`, then prints the binary path from `cargo metadata` (use it as `BUGCLONE_ENGINE_BIN`) |
| `just build-images` | `build_images.py` | builds `bugclone/{engine,runner,browser-runner,api,worker,web,mcp}:dev` (plus `bugclone/media-tools:dev` and `bugclone/fault-proxy:dev` when their Dockerfiles exist); `--only`, `--tag`, `--dry-run`; skips Dockerfiles that are not present; never pushes |
| `just up` / `just down` / `just stack-token` | `stack.py` | `docker compose up -d --wait` of `infrastructure/compose/compose.local.yaml` (`--observability`, `--small`, `--project-name`, `--ephemeral-ports`), then a personal operator token in `{BUGCLONE_HOME}/token`; `down` also removes sandboxes left by the stack's worker (`--volumes` deletes the data); `--observability` also creates the metrics scrape token |
| `just evidence` | `stack_evidence.py` | runs `tests/e2e/test_stack_e2e.py` once (front doors and the four demo apps) and writes `build/evidence/stack-<UTC>.{md,record.json,junit.xml}`: host facts (OS, CPUs, Docker and Compose versions, image ids and sizes, git revision), test counts, per-case verdicts, minimal datasets, capsules and timings; reports `BLOCKED` when the tests were skipped; `--case NAME` (repeatable) limits the run to those demo apps |
| `just small-profile` | `small_profile.py` | NFR-01: starts the stack with `compose.small.yaml` (four CPU threads, memory limits) under `bctest-small-<random>`, runs demo cases (`--case`, repeatable), pins the sandboxes to the same threads, samples `docker stats` and writes a JSON report (`--out`); exit 1 when a demo fails or the peak memory exceeds `--memory-budget-gib` (16) |
| `just install-smoke` | `install_smoke.py` | T-30: clones the current commit into a short temporary directory and runs the `sh` blocks of `docs/getting-started.md` marked `<!-- install-smoke: install/up/demo/down -->` exactly as written, with an isolated home, project and ephemeral ports; always runs the `down` block and checks for leftovers; `--image-tag` keeps the shared `:dev` tags, `--app-control-workaround` for Windows Application Control; JSON report (`--out`) |
| `just docs-check` | `docs_check.py` | required documents, relative links and anchors, UTF-8 without BOM, LF |
| (security-audit workflow) | `pip_audit_gate.py` | gate over a pip-audit JSON report: every advisory fails unless `security/pip-audit-exceptions.toml` accepts it for that exact package version, the entry has not expired and no fixed version is listed; stale entries are warnings; exit 2 on an unreadable report |
| (after a release is published) | `pin_release_compose.py` | rewrites the image pins of `infrastructure/compose/compose.release.yaml` and the default version of `scripts/install/install.sh` from the release's `release-manifest.json` (`--manifest`); `--check` only reports; every manifest image must be pinned and every pin must be in the manifest |
| `just release-dry-run` | `release_dry_run.py` | version consistency, CHANGELOG entry, contract drift, image pins, CycloneDX dependency inventory in `build/release/`; never publishes |

All scripts accept `--root PATH` so they can be exercised against fixture trees in tests
(`tests/contract/test_dev_scripts.py`).

## Decisions

1. **The CLI token for the Docker stack is a personal operator token, not the bootstrap token.**
   The API accepts the bootstrap token only from loopback clients, and published container ports
   are not loopback from the API's point of view. `stack.py token` runs
   `infrastructure/docker/operator_token.py` inside the API container (`docker compose exec`), so
   the bootstrap token never leaves the container. The script mints a `kind=user` token with the
   owner's scopes and a 30-day lifetime (revocable with `DELETE /api/v1/tokens/{id}`). The token is
   written with mode 0600 and never printed. A token file that already authenticates against the
   stack is kept.
2. **`stack.py up` checks images and does not build them.** A missing image is `BLOCKED` with
   "run `just build-images`", so an outdated or partial build never starts silently.
3. **Ephemeral ports.** `--ephemeral-ports` sets `BUGCLONE_{API,WEB,MCP}_PORT` to empty values.
   The compose file then publishes `127.0.0.1::<port>`, and `stack.py` reads the real port with
   `docker compose port`. The end-to-end tests use this to run next to a developer stack.
4. **The browser-runner image is built with `--target runtime`**, so the test stage of its
   Dockerfile never ends up in `bugclone/browser-runner:dev`.
5. **`engine` and `media-tools` are optional images.** When their Dockerfile is missing they are
   reported with `NOTE` rather than `SKIP`. The `SKIP` count stays the number of stack images whose
   owner has not delivered a Dockerfile.
6. **Evidence files restate one run and nothing else.** `stack_evidence.py` writes only what that
   run measured, names the tool that produced it and says that it is not a review or an approval.
   It writes to `build/` (ignored by Git). Copying a file to `docs/evidence/` is a deliberate,
   reviewed step.
7. **The install smoke test reads its commands from the guide.** Marked blocks in
   `docs/getting-started.md` are the single source; the script refuses pipes, redirections and
   command chaining in them, so what it runs is exactly what a reader types. Deviations (a separate
   image tag, the Application Control workaround) are explicit flags and are listed in the report.
8. **The small-profile measurement samples the whole workload.** `docker stats` covers the stack
   containers and every sandbox labelled with the stack's worker id; memory is the sum of their
   usage, CPU the sum of their shares in threads. The Docker Desktop VM and BuildKit are outside the
   sample, which the report states.
