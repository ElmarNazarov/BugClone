# Fix comparison: demo-order-system (synthetic data)

- Capsule: `01a29f8e-898a-721e-bbc1-4cd0e0cdf721` (sha256:b7706fdaf71140fc6e03985464df9cb3c0d50958fff1ff927a80e6a2f08935e2)
- Reproduction run: `01a29f8d-f042-7114-a61d-ce66e301b317` (VERIFIED_REPRODUCTION)
- Bugged commit: `eaf569c129ff30dc17fa7a8fe054d2a98eea1db1`
- API: http://127.0.0.1:7460
- Verdicts and reasons: the product's VERIFY_FIX run reports (`bugclone report <run>`); "expected" is the demo's recorded expectation.

| Candidate | Commit | Fix verdict | Expected | Runs on patch | Negative control on patch | Run | OK |
|---|---|---|---|---|---|---|---|
| remaining-check: Reject shipments larger than the remaining quantity | `6347c6ec845b` | **VERIFIED_ON_PATCH** | VERIFIED_ON_PATCH | PASS, PASS, PASS | PASS | `01a29f8e-94ef-7334-9255-fbec24f5e487` | NO |
| symptom-only: Clamp the shipped quantity shown by the API | `10f9026e47f5` | **VERIFIED_ON_PATCH** | REGRESSION_FOUND | PASS, PASS, PASS | PASS | `01a29f8f-1306-701f-bd75-0e1d60b7fe8c` | NO |
| breaks-accepted-shipments: Remaining-quantity check plus a broken order-closing query | `045f436d1329` | **INCONCLUSIVE** | REGRESSION_FOUND | PASS, PASS, PASS | NOT_RUN | `01a29f8f-908b-7036-9f9b-e4bf39d27cd2` | NO |
| irrelevant: Reword the ORDER_NOT_OPEN message | `7a8a7968e40d` | **REGRESSION_FOUND** | REGRESSION_FOUND | MATCHED_FAILURE, MATCHED_FAILURE, MATCHED_FAILURE | PASS | `01a29f90-0e37-7021-8d42-80cd64bc5070` | NO |

## Reasons reported by the product

- **remaining-check** (VERIFIED_ON_PATCH):
  - 3 run(s) pass on the patch, the negative control passes and the baseline still fails
  - MISMATCH: run kind verify_fix, expected VERIFY_FIX
- **symptom-only** (VERIFIED_ON_PATCH):
  - 3 run(s) pass on the patch, the negative control passes and the baseline still fails
  - MISMATCH: run kind verify_fix, expected VERIFY_FIX
  - MISMATCH: fix verdict VERIFIED_ON_PATCH, expected REGRESSION_FOUND
  - MISMATCH: no reason contains 'run(s) on the patch still fail'
- **breaks-accepted-shipments** (INCONCLUSIVE):
  - negative control did not pass on the patch
  - MISMATCH: run kind verify_fix, expected VERIFY_FIX
  - MISMATCH: fix verdict INCONCLUSIVE, expected REGRESSION_FOUND
  - MISMATCH: no reason contains 'negative control fails on the patch'
- **irrelevant** (REGRESSION_FOUND):
  - 3 run(s) on the patch still fail (MATCHED_FAILURE, MATCHED_FAILURE, MATCHED_FAILURE)
  - MISMATCH: run kind verify_fix, expected VERIFY_FIX

All candidates as expected: **no**
