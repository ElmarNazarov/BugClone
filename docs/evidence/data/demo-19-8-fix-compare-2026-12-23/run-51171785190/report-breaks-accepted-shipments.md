# BugClone report for run 01a29fa1-5b1b-7162-a8fa-7ed35a7cc807

- Case: `01a29f9f-b32c-72f0-9867-12a23353644b`
- Kind: verify_fix; status: COMPLETED
- Verdict: **NOT_EVALUATED**
- Root cause: UNKNOWN; fix: REGRESSION_FOUND
- Verification: 0/3 matched replays; negative control FAIL
- Export gate: NOT_RUN

## Summary

Fix verdict REGRESSION_FOUND: negative control fails on the patch (DIFFERENT_FAILURE)

## Observations

- Reported title: Shipping an open order ships more than was ordered
- Reported description: Order 1042 was ordered 15 units and 12 were already shipped. POST /orders/1042/ship with quantity: 6 succeeded and GET /orders/1042 now shows Shipped 18 / Ordered 15. Shipped must never exceed ordered.
- Reported expected behaviour: shipped <= ordered
- Reported observed behaviour: Shipped 18 / Ordered 15
- log with 3 records: INFO 2, WARN 1
- Hypothesis hyp-1 confidence: UNCERTAIN

## Hypotheses

- POST /orders/{order_id}/ship can leave 'shipped > ordered' although 'shipped <= ordered' is expected.
