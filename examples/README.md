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
