# BugClone developer commands (§15.3, §20.6). Each recipe line is a plain command that works in
# both PowerShell (Windows) and sh (Linux/macOS); multi-step logic lives in scripts/dev/*.py.

set windows-shell := ["powershell.exe", "-NoLogo", "-NoProfile", "-Command"]

default:
    @just --list

# Install all Python workspace packages and JS workspace dependencies.
setup:
    uv sync --all-packages
    pnpm install

# Lint, format check, type check, schema drift and spec checks.
check: lint typecheck spec-check spec-contract-check

lint:
    uv run ruff check .
    uv run ruff format --check .

typecheck:
    uv run mypy packages/domain/src packages/oracle/src

fmt:
    uv run ruff format .
    uv run ruff check --fix .

# Fast tests without Docker, PostgreSQL or browsers.
test-unit:
    uv run pytest -q -m "not integration and not docker and not e2e and not slow"
    uv run python scripts/dev/run_rust_tests.py
    uv run python scripts/dev/run_js_tests.py

test-contract:
    uv run pytest -q tests/contract
    uv run bugclone-export-schemas --out schemas --check

test-integration:
    uv run pytest -q -m "integration or docker"

test-e2e:
    uv run pytest -q -m e2e

test-security:
    uv run pytest -q -m security

test-reliability:
    uv run pytest -q -m reliability

test-all:
    uv run pytest -q

coverage:
    uv run pytest -q --cov --cov-report=term-missing -m "not docker and not e2e"

build-engine:
    uv run python scripts/dev/build_engine.py

build-images:
    uv run python scripts/dev/build_images.py

benchmark *ARGS:
    uv run bugclone-bench run {{ARGS}}

docs-check:
    uv run python scripts/dev/docs_check.py

spec-check:
    uv run python scripts/spec/validate.py

spec-trace:
    uv run python scripts/spec/check_traceability.py

spec-contract-check:
    uv run python scripts/spec/check_contract_drift.py

spec-release-check:
    uv run python scripts/spec/check_traceability.py --release

release-dry-run:
    uv run python scripts/dev/release_dry_run.py

# Local single-user stack.
up *ARGS:
    uv run bugclone up {{ARGS}}

down:
    uv run bugclone down

demo:
    uv run python scripts/demo/run_demo.py
