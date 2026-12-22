# Demo events (order and inventory microservices)

Fictional event-driven system for the Master §19.8 demo "an event bug in microservices packaged as a capsule".
All data is synthetic.

| Service | Role | What it does |
|---|---|---|
| `orders` | backend (producer) | orders and a transactional outbox; `POST /relay/run` publishes the pending outbox to RabbitMQ with publisher confirms (at least once) |
| `broker` | broker | RabbitMQ `rabbitmq:4.4.2-alpine`: exchange `orders`, queue `inventory.order-placed` |
| `inventory` | worker (consumer) | `POST /consumer/drain` consumes the queue and reserves stock; `GET /stock/{product_id}` |
| `db` | target database | PostgreSQL 17 shared by both services (`schema.sql`) |

## Planted defect

The event contract says `order_placed` events are delivered at least once and carry a stable `event_id`.
When the broker confirm of a publish is lost, the relay publishes the same event again. The inventory consumer
(`app/reservations.py`) is not idempotent: it applies the second delivery too, so the stock is reserved twice.

## Deterministic fault injection

The fault is declared by the data, not by timing: an outbox row with `relay_fault = 'confirm_lost'` behaves as if
the confirm of its first publish was lost (honoured only with `APP_FAULT_INJECTION=1`, set in
`bugclone.app.yaml`), so the relay delivers it exactly twice. The reference dataset (`reference/generate.py`,
seed 20261223, 974 rows) has exactly one such row: the pending event of order 4071 (5 units of product 17, which has
10 on hand and 4 reserved). Five other pending events have no fault. After the relay and the consumer ran:

* bugged revision: two reservations for `evt-4071`, product 17 shows `reserved 14 > on_hand 10`;
* the same data without the faulty row (the dataset negative control): every event applied once, `reserved 9`;
* fixed revision (`patches/fix-idempotent-consumer.patch`): the second delivery is acknowledged without being
  applied, `reserved 9`.

## Oracle

`oracle.yaml` (`order-event-applied-once`): setup purges the queue; the actions run the relay and drain the
consumer; the expected checks require that no event id has two reservations
(`reservation-applied-once`) and that reserved stock never exceeds stock on hand, both through the inventory API
(`api-reserved-within-on-hand`) and in the database (`db-reserved-within-on-hand`). The negative control is
`generated:negative`: the dataset engine builds a near copy of the minimal dataset in which the trigger
`lost-publish-confirm-trigger` (`reference/trigger.json`) does not hold.

## Run it

Through the product, from report to verified fix (local Docker stack, one command):

```sh
just build-images && just up
just demo --yes --case demo-events
```

The run must end `VERIFIED_REPRODUCTION` with a passing negative control, the signed capsule must verify, the
offline replay must match it and the fixed revision must end `VERIFIED_ON_PATCH`. The workflow
`.github/workflows/demo-events.yml` does this on a GitHub runner and replays the capsule offline on a second,
fresh runner. Manual run without BugClone: see the comments in `compose.yaml`.
