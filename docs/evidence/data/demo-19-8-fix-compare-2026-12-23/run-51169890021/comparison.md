# Fix comparison: demo-order-system (synthetic data)

- Capsule: `01a29f99-0bcb-71e9-92ac-c0f4138336d7` (sha256:88a8787743d35960634c64e66800ec40d24b5d6f0be449e53c345d2786570ffa)
- Reproduction run: `01a29f98-5af4-73fe-9508-59b6fc122519` (VERIFIED_REPRODUCTION; plan: approved-oracle)
- Bugged commit: `eaf569c129ff30dc17fa7a8fe054d2a98eea1db1`
- API: http://127.0.0.1:7460
- Verdicts and reasons: the product's VERIFY_FIX run reports (`bugclone report <run>`); "expected" is the demo's recorded expectation.

| Candidate | Commit | Fix verdict | Expected | Runs on patch | Negative control on patch | Run | OK |
|---|---|---|---|---|---|---|---|
| remaining-check: Reject shipments larger than the remaining quantity | `6347c6ec845b` | **VERIFIED_ON_PATCH** | VERIFIED_ON_PATCH | PASS, PASS, PASS | PASS | `01a29f99-179f-71cc-a1a0-d8461455a52f` | yes |
| symptom-only: Clamp the shipped quantity shown by the API | `10f9026e47f5` | **REGRESSION_FOUND** | REGRESSION_FOUND | DIFFERENT_FAILURE, DIFFERENT_FAILURE, DIFFERENT_FAILURE | PASS | `01a29f99-adaa-72dd-8a44-57b7416926d1` | yes |
| breaks-accepted-shipments: Remaining-quantity check plus a broken order-closing query | `045f436d1329` | **REGRESSION_FOUND** | REGRESSION_FOUND | PASS, PASS, PASS | FAIL | `01a29f9a-4346-710f-826f-36271d01e0e3` | yes |
| irrelevant: Reword the ORDER_NOT_OPEN message | `7a8a7968e40d` | **REGRESSION_FOUND** | REGRESSION_FOUND | MATCHED_FAILURE, MATCHED_FAILURE, MATCHED_FAILURE | PASS | `01a29f9a-d920-7124-ad1b-a3979e98efac` | yes |

## Reasons reported by the product

- **remaining-check** (VERIFIED_ON_PATCH):
  - 3 run(s) pass on the patch, the negative control passes and the baseline still fails
- **symptom-only** (REGRESSION_FOUND):
  - 3 run(s) on the patch still fail (DIFFERENT_FAILURE, DIFFERENT_FAILURE, DIFFERENT_FAILURE)
- **breaks-accepted-shipments** (REGRESSION_FOUND):
  - negative control fails on the patch (DIFFERENT_FAILURE)
- **irrelevant** (REGRESSION_FOUND):
  - 3 run(s) on the patch still fail (MATCHED_FAILURE, MATCHED_FAILURE, MATCHED_FAILURE)

All candidates as expected: **yes**
