# Demo apps (fictional)

Five small, fully fictional applications with planted defects, used for BugClone demos, tests and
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
| [`demo-events`](demo-events/README.md) | order service + RabbitMQ + inventory dispatcher + inventory service + PostgreSQL | an `order_placed` event delivered twice (answer lost by the oracle's FP-14 fault proxy, at-least-once delivery) is applied twice | relay + drain, API + SQL (`oracle.yaml`) |

Create local git repositories with a bugged and a fixed commit for each demo:

```sh
uv run python scripts/demo/setup_demo_repos.py            # -> $BUGCLONE_HOME/demo-repos/<name>
```

All names, e-mail addresses (`@example.invalid`), accounts and tokens are synthetic. Database
passwords and API test tokens are generated at run time and never committed.

Run any of them on the local Docker stack from report to verified fix with
`just demo --yes --case <name>` (`just demo --list-cases`).

[`sample-capsules`](sample-capsules/README.md) holds signed capsules of two demos (one
`SOURCE_REFERENCE`, one `SOURCE_INCLUDED`) exported by the product, ready to verify and replay.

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
3. **`warehouse-crm` ships a consistency rule next to its trigger.** The trigger
   (`sum(allocations.quantity) > order_quantity` on an open order) cannot name the stored
   `sales_orders.allocated_quantity` that the API's confirm step adds to: the predicate language has no
   status-filtered aggregate. The engine's negative control therefore dropped the confirmed allocation
   30151, which made the trigger false but kept the stored 10 units, and confirming reservation 30152
   still over-allocated (`MATCHED_FAILURE`, run `CANDIDATE`). The rule `allocation-consistency-rule`
   (`forall`: `allocated_quantity = 0` or `allocated_quantity <= sum(allocations.quantity)`, true for
   every order of the reference data) forbids that near copy; the engine now repairs the stored total
   (`allocated_quantity = 0` with reservation 30152 of 8 units), so confirming the reservation stays
   within the order and the control passes. The gate is unchanged: a control that matches still
   blocks `VERIFIED_REPRODUCTION`.
