# Demo events (order and inventory microservices)

Fictional event-driven system for the Master `19.8 demo "an event bug in microservices packaged as a capsule".
All data is synthetic.

| Service | Role | What it does |
|---|---|---|
| ``orders`` | backend (producer) | orders and a transactional outbox; ``POST /relay/run`` publishes the pending outbox to RabbitMQ with publisher confirms |
| ``broker`` | broker | RabbitMQ ``rabbitmq:4.4.2-alpine``: exchange ``orders``, queue ``inventory.order-placed`` |
| ``dispatcher`` | worker (consumer) | ``POST /consumer/drain`` takes the queued events and posts each to the inventory service; it acknowledges a message after a 2xx answer and returns it to the queue otherwise |
| ``inventory`` | backend | ``POST /events/{event_id}/apply`` reserves stock for an ``order_placed`` event; ``GET /stock/{product_id}`` |
| ``db`` | target database | PostgreSQL 17 shared by the services (``schema.sql``) |

## Planted defect

The event contract says ``order_placed`` events are delivered at least once and carry a stable ``event_id``. When
the inventory service's answer to a delivery is lost after it applied the event, the dispatcher returns the
message and RabbitMQ delivers it again. The inventory service (``app/reservations.py``) is not idempotent: it
applies the second delivery too, so the stock is reserved twice.

## The fault is injected by BugClone, not by the application

The application has no fault switch. The lost answer is part of the approved oracle (``oracle.yaml``,
``fault_proxies``, FP-14): BugClone's runner places its fault proxy (``bugclone/fault-proxy``) in front of the
``inventory`` service inside the sandbox network, and the proxy applies one deterministic scenario:

```yaml
fault_proxies:
  - target_service: inventory
    direction: outbound          # on the answer, after the service processed the request
    seed: 20261223
    scenarios:
      - kind: retry
        fail_first_n: 1          # the first matching request of each attempt
        mode: http_503
        methods: [POST]
        path_prefix: /events/evt-4071/
```

The fault profile is part of the plan that the operator approves, and of the launch manifest of every sandbox.
Before each evaluation the workflow starts a new proxy attempt, so every evaluation sees the same fault: the
first delivery of ``evt-4071`` is applied by the inventory service and then answered with HTTP 503 by the proxy;
the dispatcher returns the message and RabbitMQ delivers it again. Every proxy decision is recorded
(``bugclone.fault-events.v1``): the run stores the log as an artifact and summarizes it in its report
(``fault_proxies``), and the capsule carries it as ``evidence/fault-events-inventory.json``. The capsule's oracle
and launch template carry the profile, so an offline replay and a fix verification place the same proxy again.
A backend without fault proxies (the Kubernetes runner, the hardened profile) fails the run as unsupported; it
never evaluates the oracle without its fault.

The reference dataset (``reference/generate.py``, seed 20261223, 974 rows) has one pending event that the fault
targets: ``evt-4071`` of order 4071 (5 units of product 17, which has 10 on hand and 4 reserved). Five other pending
events are delivered once. After the relay and the dispatcher ran, under the fault:

* bugged revision: two reservations for ``evt-4071``, product 17 shows ``reserved 14 > on_hand 10``;
* data in which ``evt-4071`` is not pending (the dataset negative control, same fault proxy): every event applied
  once, the stock stays consistent;
* fixed revision (``patches/fix-idempotent-consumer.patch``): the second delivery is answered without being
  applied, ``reserved 9``.

## Oracle

``oracle.yaml`` (``order-event-applied-once``): setup purges the queue; the actions run the relay and drain the
queue through the dispatcher; the expected checks require that no event id has two reservations
(``reservation-applied-once``) and that reserved stock never exceeds stock on hand, both through the inventory API
(``api-reserved-within-on-hand``) and in the database (``db-reserved-within-on-hand``). The negative control is
``generated:negative``: the dataset engine builds a near copy of the minimal dataset in which the trigger
``lost-acknowledgement-trigger`` (``reference/trigger.json``: ``evt-4071`` is pending) does not hold, and it runs behind
the same fault proxy.

## Run it

Through the product, from report to verified fix (local Docker stack, one command; ``just build-images`` also
builds the fault-proxy image):

```sh
just build-images && just up
just demo --yes --case demo-events
```

The run must end ``VERIFIED_REPRODUCTION`` with a passing negative control, the signed capsule must verify and
carry the fault-event log, the offline replay must match it and the fixed revision must end
``VERIFIED_ON_PATCH``. The workflow ``.github/workflows/demo-events.yml`` does this on a GitHub runner, checks the
fault evidence of the capsule (``scripts/demo/check_fault_evidence.py``) and replays the capsule offline on a
second, fresh runner. A manual run without BugClone (``compose.yaml``) has no fault proxy, so every event is
delivered once there.
