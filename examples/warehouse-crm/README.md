# Warehouse CRM (fictional discovery reference app)

The fictional warehouse CRM from the Autonomous Discovery scenario (Master spec §21.2). It is built
for exploration "without a known bug report": BugClone gets the source, the OpenAPI document,
synthetic role accounts, approved invariants and a reference dataset, and has to find the
defects itself. All accounts, products, orders and carrier events are synthetic.

| Part | Technology |
|---|---|
| API | FastAPI (`app/main.py`), bearer-token auth, JSON error envelope `{"error": {"code", "message"}}` |
| Database | PostgreSQL 17 (`schema.sql`) |
| Roles | `buyer`, `warehouse_operator`, `test_admin` (`app/auth.py::ROLE_PERMISSIONS`) |
| Test tokens | `python -m app.issue_tokens [account ...]` (needs `APP_TEST_MODE=1`), only SHA-256 digests stored |
| Image | `Dockerfile` (pinned `python:3.12.12-slim-bookworm`, hash-locked `requirements.txt`, uid 10001) |

## Workflow

`create order (buyer)` -> `reserve stock (operator, step 1)` -> `confirm reservation (operator, step 2)`
-> `dispatch shipment (operator)` -> `carrier shipment_confirmed event (mock delivery)` -> order fulfilled.

| Operation | Method & path | Roles |
|---|---|---|
| `health` | `GET /healthz` | anonymous |
| `get_me` | `GET /me` | any |
| `list_orders` / `get_order` | `GET /orders`, `GET /orders/{order_id}` | buyer (own orders), operator, admin |
| `create_order` | `POST /orders` `{product_id, quantity, buyer_id?}` | buyer (self), admin (`buyer_id` required) |
| `cancel_order` | `POST /orders/{order_id}/cancel` | buyer (own), admin |
| `reserve_allocation` | `POST /orders/{order_id}/allocations` `{warehouse_id, quantity}` | operator, admin |
| `confirm_allocation` / `release_allocation` | `POST /allocations/{id}/confirm`, `/release` | operator, admin |
| `dispatch_shipment` | `POST /orders/{order_id}/shipments` `{warehouse_id, quantity}` | operator, admin |
| `shipment_confirmed_event` | `POST /events/shipment-confirmed` `{event_id, shipment_id}` | operator, admin |
| `get_warehouse_stock` | `GET /warehouses/{id}/stock` | operator, admin |
| `list_accounts` | `GET /accounts` | admin |

Missing or unknown tokens get `401 UNAUTHENTICATED`; a role without the permission gets
`403 FORBIDDEN` (expected behaviour, e.g. a buyer reserving stock: DT-03); other buyers' orders are
`404 ORDER_NOT_FOUND`.

## Planted defects (bugged revision)

**(a) Allocation over-commit.** A reservation only checks the quantity that is already *confirmed*.
Two reservations made before either is confirmed each fit, but confirming both
(`app/service.py::confirm_allocation` does not re-check) makes `allocated_quantity > order_quantity`.
Reference trigger: order **3015** (15 units) has 10 confirmed and reservation **30152** of 8 pending;
confirming it yields `allocated_quantity = 18`. Fix: `patches/fix-allocation-overcommit.patch`
(re-check under the order lock, `409 ALLOCATION_EXCEEDS_ORDER`).

**(b) Non-idempotent carrier event.** Carriers re-send `shipment_confirmed` with the same event id;
`record_shipment_confirmed` applies it again. Reference trigger: shipment **30202** (8 units of order
3020, 12 of 20 already delivered); sending `evt-30202` twice yields `shipped_quantity = 28`.
Fix: `patches/fix-idempotent-shipment-event.patch` (acknowledges duplicates with
`{"processed": false, "duplicate": true}`).

Both patches are code-only, touch different functions and apply independently or together in any
order.

## Files

| File | Purpose |
|---|---|
| `bugclone.app.yaml` | Manifest: services, roles, synthetic accounts, bearer auth with seed-time `issue_command`, reference data, oracles, invariants, patches |
| `schema.sql` | Database DDL (business invariants are application-enforced, not constraints) |
| `openapi.json` | Committed copy of the served `/openapi.json` (security scheme `testToken`) |
| `oracle.yaml` | Approved oracle for (a), actor `operator-01` |
| `oracles/duplicate-shipment-event.yaml` | Approved oracle for (b): the same event sent twice |
| `invariants.yaml` | InvariantSpec list: `allocation-lte-order-v1`, `shipped-lte-order-v1`, `shipment-idempotency-v1`, `buyer-cannot-allocate-v1` |
| `reference/generate.py` | Deterministic generator (seed 20260420), 942 rows, one trigger per defect |
| `reference/dataset-schema.json`, `reference/fixture.json`, `reference/seed.sql`, `reference/trigger.json` | Reference dataset IR, SQL, trigger predicates and the allocation consistency rule (keeps negative controls consistent) |
| `compose.yaml` | Manual local run only |

## Run it manually

```sh
export DEMO_DB_PASSWORD="$(python -c 'import secrets; print(secrets.token_hex(16))')"
docker compose up --build -d
docker compose exec api python -m app.issue_tokens operator-01   # {"operator-01": "wct_..."}
TOKEN=...   # paste the printed test token
curl -s -X POST -H "Authorization: Bearer $TOKEN" http://127.0.0.1:18082/allocations/30152/confirm
docker compose down -v
```

## Decisions

* API only (no HTML UI): discovery here exercises REST contracts, roles, store observations and
  event retries; the UI scenario is covered by `examples/demo-order-system`.
* Tokens are random, short-lived (24 h) test tokens minted after the fixture load and printed once
  for the trusted launcher; the database stores only SHA-256 digests and the reference dataset
  contains no tokens. `issue_tokens` refuses to run without `APP_TEST_MODE=1`.
* Allocation and shipment ids are `order_id * 10 + n` in the reference data so oracles can name the
  trigger rows; identity sequences are advanced past them by `seed.sql`.
* The mock carrier is the `shipment_confirmed_event` operation, callable by operators/admins, so no
  external delivery service exists or is contacted.
