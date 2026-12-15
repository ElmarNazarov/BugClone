# Demo apps (fictional)

Four small, fully fictional applications with planted defects, used for BugClone demos, tests and
benchmarks. Each folder contains `bugclone.app.yaml`, a pinned non-root `Dockerfile`, a
`compose.yaml` for manual runs, `schema.sql`, approved oracle(s), a deterministic reference dataset
generator under `reference/` (exactly one triggering row per defect) and known-good fixes in
`patches/`.

| Demo | Stack | Planted defect | Oracle |
|---|---|---|---|
| [`demo-order-system`](demo-order-system/README.md) | FastAPI + PostgreSQL + server-rendered UI | over-shipment: "Shipped 18 / Ordered 15" | API + SQL (`oracle.yaml`), UI (`oracles/overshipment-ui.yaml`) |
| [`demo-api`](demo-api/README.md) | Node.js Express + PostgreSQL (API only) | `GET /invoices/{id}/total` -> 500 `TOTAL_OVERFLOW` on a NULL discount | HTTP status + SQL comparison |
| [`demo-data-only`](demo-data-only/README.md) | PostgreSQL + Python report tool | revenue report double-counts orders with several payments | pytest / command oracle |
| [`warehouse-crm`](warehouse-crm/README.md) | FastAPI + PostgreSQL, roles and test tokens | (a) two-step allocation over-commits; (b) re-sent carrier event applied twice | invariants + two oracles |

Create local git repositories with a bugged and a fixed commit for each demo:

```sh
uv run python scripts/demo/setup_demo_repos.py            # -> $BUGCLONE_HOME/demo-repos/<name>
```

All names, e-mail addresses (`@example.invalid`), accounts and tokens are synthetic. Database
passwords and API test tokens are generated at run time and never committed.

Run any of them on the local Docker stack from report to verified fix with
`just demo --yes --case <name>` (`just demo --list-cases`).

## Decisions

1. **`demo-data-only`'s precondition is "orders exist", not the trigger.** The oracle used to
   require a split-payment order as precondition, which restated the trigger: the dataset negative
   control (the minimal fixture without the triggering rows) then failed its precondition and ended
   `INCONCLUSIVE`, so no run could reach `VERIFIED_REPRODUCTION`. The precondition now checks that the
   fixture loaded orders at all (`orders_present`); the split-payment count stays an observation.
2. **`demo-api` fails an offline build in seconds.** The Dockerfile runs `npm ping` with no retries
   before `npm ci`. Without dependency egress (the first, offline image build of every run) `npm ci`
   retried for about seven minutes before failing; `npm ping` fails within seconds, so the
   `ENABLE_DEPENDENCY_EGRESS` approval is asked right away. With egress the extra request costs
   well under a second.
3. **`warehouse-crm` does not verify yet.** Its reproduction ends `CANDIDATE`: the dataset negative
   control keeps the stored `orders.allocated_quantity`, so the defect still reproduces without the
   triggering allocation (`MATCHED_FAILURE`). See `tests/e2e/README.md` for the details and the
   requests to the orchestrator and the predicate language.
