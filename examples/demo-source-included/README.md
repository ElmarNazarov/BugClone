# Demo source-included (fictional sales reporting, exportable source)

The [data-only demo](../demo-data-only/README.md) with a source tree that holds **no secret-like
literals**, so a verified run can be exported as a `SOURCE_INCLUDED` capsule and replayed from the
capsule's own source (Master §17, T-32). Data, defect, fix and oracle are the same as in the
data-only demo; all customers, orders and payments are fictional (`reference/generate.py`, seed
20260419, the generator label still reads `demo-data-only/1`).

Why a separate example: the export leak gate scans the embedded source archive, and the other bundled
demos assign the database credential from the environment to a variable named after it, and their
Compose files use required-variable interpolations; the gate's `PASSWORD` and `HIGH_ENTROPY` detectors
report those lines, and a `PASSWORD` finding is a hard block. Narrowing those detectors is a privacy-rule change for the maintainer (Master §20.7); this
example instead avoids the patterns:

* the report tool connects with the libpq URL in `DATABASE_URL`, which the sandbox launcher derives
  for the sandbox database at provision time (`env_keys: [DATABASE_URL]` in the manifest), so no
  password variable is read in code;
* there is no `compose.yaml`: the manifest describes both services and they run only in the BugClone
  sandbox.

| Part | Technology |
|---|---|
| Database | PostgreSQL 17 (`schema.sql`: customers, orders, payments) |
| Report tool | Python package `revenue_report` (psycopg 3) with CLI `python -m revenue_report {report,check,ping,wait} [--json]` |
| Oracle | `tests/test_revenue_report.py` (pytest) and `python -m revenue_report check --json` |
| Image | `Dockerfile` (pinned `python:3.12.12-slim-bookworm`, hash-locked `requirements.txt`, uid 10001) |

## Planted defect (bugged revision)

The revenue-per-customer report (`revenue_report/report.py::REVENUE_BY_CUSTOMER_SQL`) joins
`payments` to restrict revenue to paid orders, so an order settled by more than one payment is counted
once per payment. The independent check reports `REVENUE_MISMATCH` and exits 1; the pytest oracle
fails. Exactly one row triggers it in the reference dataset: paid order **5123** (card + voucher).

Known-good revision: `patches/fix-split-payment-double-count.patch` replaces the join with an
`EXISTS` subquery.

## Run it

```sh
just demo --yes --case demo-source-included
```

The [capsule-replay workflow](../../.github/workflows/capsule-replay.yml) runs this case, exports the
`SOURCE_INCLUDED` capsule with `scripts/dev/export_capsule_variant.py` and replays it on a fresh runner.

## Files

| File | Purpose |
|---|---|
| `bugclone.app.yaml` | BugClone app manifest (services `db` and `report`, no OpenAPI, no Compose file) |
| `schema.sql` | Database DDL |
| `oracle.yaml` | Approved command oracle (`command_json $.mismatch_count == 0`, exit codes, pytest) |
| `reference/` | Generator, dataset IR, SQL seed and trigger predicate (same as the data-only demo) |
| `patches/fix-split-payment-double-count.patch` | Fix for the planted defect |
