# BugClone developer commands (§15.3, §20.6). Each recipe line is a plain command that works in
# both PowerShell (Windows) and sh (Linux/macOS); multi-step logic lives in scripts/dev/*.py.

set windows-shell := ["powershell.exe", "-NoLogo", "-NoProfile", "-Command"]

default:
    @just --list

# Install all Python workspace packages and JS workspace dependencies.
setup:
    uv sync --all-packages
    pnpm install

# Console-script launchers (.exe) can be blocked by Windows Application Control, so recipes call
# `python -m <module>` instead (ADR 0010).

# Lint, format check, type check, schema drift and spec checks.
check: lint typecheck spec-check spec-contract-check

lint:
    uv run ruff check .
    uv run ruff format --check .

typecheck:
    uv run python -m mypy packages/domain/src packages/oracle/src packages/engine-bridge/src

fmt:
    uv run ruff format .
    uv run ruff check --fix .

# Fast tests without Docker, PostgreSQL or browsers.
test-unit:
    uv run python -m pytest -q -m "not integration and not docker and not e2e and not slow"
    uv run python scripts/dev/run_rust_tests.py
    uv run python scripts/dev/run_js_tests.py

test-contract:
    uv run python -m pytest -q tests/contract
    uv run python -m bugclone_domain.schemas --out schemas --check

test-integration:
    uv run python -m pytest -q -m "integration or docker"

test-e2e:
    uv run python -m pytest -q -m e2e

test-security:
    uv run python -m pytest -q -m security

test-reliability:
    uv run python -m pytest -q -m reliability

test-all:
    uv run python -m pytest -q

coverage:
    uv run python -m pytest -q --cov --cov-report=term-missing -m "not docker and not e2e"

build-engine:
    uv run python -m bugclone_engine.build

build-images:
    uv run python scripts/dev/build_images.py

benchmark *ARGS:
    uv run python -m bugclone_bench run {{ARGS}}

docs-check:
    uv run python scripts/dev/docs_check.py

spec-check:
    uv run python scripts/spec/validate.py

spec-trace:
    uv run python scripts/spec/check_traceability.py

spec-contract-check:
    uv run python scripts/spec/check_contract_drift.py
    uv run python scripts/spec/check_contract_freeze.py

spec-release-check:
    uv run python scripts/spec/check_traceability.py --release

# Workflow guard of the current branch against a base (SDD-03, SDD-05, SDD-12).
spec-workflow base="origin/main":
    uv run python scripts/spec/workflow_guard.py --base {{base}}

release-dry-run:
    uv run python scripts/dev/release_dry_run.py

# Local single-user Docker stack (compose.local.yaml); `--observability` adds Prometheus and Grafana,
# `--small` the NFR-01 small host profile (4 CPU threads, memory limits).
# A personal operator token is written to {BUGCLONE_HOME}/token. BUGCLONE_STACK_PROJECT picks the
# compose project (default bugclone).
# Start the Docker stack healthy and mint the CLI token (scripts/dev/stack.py).
up *ARGS:
    uv run python scripts/dev/stack.py up {{ARGS}}

# Stop the Docker stack; --volumes also deletes its data.
down *ARGS:
    uv run python scripts/dev/stack.py down {{ARGS}}

stack-status:
    uv run python scripts/dev/stack.py status

stack-token *ARGS:
    uv run python scripts/dev/stack.py token {{ARGS}}

# Lite mode: API and worker as local processes instead of containers.
up-lite *ARGS:
    uv run python -m bugclone_cli up {{ARGS}}

down-lite:
    uv run python -m bugclone_cli down

# --yes approves the printed approval scopes as the operator; without it each one is asked.
# A demo app from report to verified fix against the running stack; --case picks it
# (demo-order-system by default, demo-api, demo-data-only, warehouse-crm, demo-source-included, demo-events,
# demo-screenshot, demo-webkit-only; --list-cases).
demo *ARGS:
    uv run python scripts/demo/run_demo.py --stack-project {{env("BUGCLONE_STACK_PROJECT", "bugclone")}} {{ARGS}}

# Master §19.8: a discovery campaign finds the unannounced warehouse-crm defect, the verification gate
# makes it VERIFIED_DEFECT, the signed capsule is exported and replayed offline (in-process API, Docker).
demo-discovery *ARGS:
    uv run python scripts/demo/discovery_demo.py all {{ARGS}}

# Patch comparison demo (Master §19.8): one capsule, several candidate fixes, one VERIFY_FIX run each.
demo-fix-compare *ARGS:
    uv run python scripts/demo/fix_compare.py --stack-project {{env("BUGCLONE_STACK_PROJECT", "bugclone")}} {{ARGS}}

# Master §19.8: a screenshot of the broken order page turned into a UI + API + DB reproduction.
demo-screenshot *ARGS:
    uv run python scripts/demo/run_demo.py --case demo-screenshot --stack-project {{env("BUGCLONE_STACK_PROJECT", "bugclone")}} {{ARGS}}

# Master §19.8: a defect of the WebKit engine only, verified in WebKit and checked by the cross-browser lab.
demo-webkit-only *ARGS:
    uv run python scripts/demo/run_demo.py --case demo-webkit-only --stack-project {{env("BUGCLONE_STACK_PROJECT", "bugclone")}} {{ARGS}}

# A §19.8 native demo case (android, electron, ios) through the product on this device host: case, approved
# plan with pinned builds, device runs, signed device capsule, capsule verify and offline replay, plus the fixed
# build as the case (NO_REPRODUCTION). Pass --defect/--fixed builds; see examples/native-defect/README.md.
demo-native PLATFORM *ARGS:
    uv run python scripts/demo/run_native_demo.py {{PLATFORM}} {{ARGS}}

# Whole-stack end-to-end tests (demo cases, observability) under throw-away bctest-* projects.
e2e:
    uv run python -m pytest -q tests/e2e -m e2e

# Run the whole-stack e2e test and record host facts, timings and results in build/evidence/.
evidence:
    uv run python scripts/dev/stack_evidence.py

# NFR-01: the demo on the small host profile (4 CPU threads, memory limits) with resource samples.
small-profile *ARGS:
    uv run python scripts/dev/small_profile.py {{ARGS}}

# T-30: follow docs/getting-started.md in a fresh clone of the current commit, then clean up.
install-smoke *ARGS:
    uv run python scripts/dev/install_smoke.py {{ARGS}}
