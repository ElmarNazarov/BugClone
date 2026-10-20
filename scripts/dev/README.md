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
| `just build-images` | `build_images.py` | builds `bugclone/{runner,browser-runner,api,worker,web,mcp}:dev` from the repository root context; `--only`, `--tag`, `--dry-run`; skips Dockerfiles that are not present; never pushes |
| `just docs-check` | `docs_check.py` | required documents, relative links and anchors, UTF-8 without BOM, LF |
| `just release-dry-run` | `release_dry_run.py` | version consistency, CHANGELOG entry, contract drift, image pins, CycloneDX dependency inventory in `build/release/`; never publishes |

All scripts accept `--root PATH` so they can be exercised against fixture trees in tests
(`tests/contract/test_dev_scripts.py`).
