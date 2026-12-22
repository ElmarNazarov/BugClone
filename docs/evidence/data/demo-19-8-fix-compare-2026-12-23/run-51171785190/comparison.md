# Fix comparison: demo-order-system (synthetic data)

- Capsule: `01a29fa0-56e1-7100-b452-91f067daef99` (sha256:3022bbd4885fcc688ed8aaa9dbbf3c51f10cc1d8a742888b81d1730e060936ee)
- Reproduction run: `01a29f9f-bd8f-7023-8c3a-ece4fd931e68` (VERIFIED_REPRODUCTION; plan: approved-oracle)
- Bugged commit: `eaf569c129ff30dc17fa7a8fe054d2a98eea1db1`
- API: http://127.0.0.1:7460
- Verdicts and reasons: the product's VERIFY_FIX run reports (`bugclone report <run>`); "expected" is the demo's recorded expectation.

| Candidate | Commit | Fix verdict | Expected | Runs on patch | Negative control on patch | Run | OK |
|---|---|---|---|---|---|---|---|
| remaining-check: Reject shipments larger than the remaining quantity | `6347c6ec845b` | **VERIFIED_ON_PATCH** | VERIFIED_ON_PATCH | PASS, PASS, PASS | PASS | `01a29fa0-6242-739b-853f-60827d46d5ea` | yes |
| symptom-only: Clamp the shipped quantity shown by the API | `10f9026e47f5` | **REGRESSION_FOUND** | REGRESSION_FOUND | DIFFERENT_FAILURE, DIFFERENT_FAILURE, DIFFERENT_FAILURE | PASS | `01a29fa0-debc-70fa-b4ca-03a0b35da2ba` | yes |
| breaks-accepted-shipments: Remaining-quantity check plus a broken order-closing query | `045f436d1329` | **REGRESSION_FOUND** | REGRESSION_FOUND | PASS, PASS, PASS | FAIL | `01a29fa1-5b1b-7162-a8fa-7ed35a7cc807` | yes |
| irrelevant: Reword the ORDER_NOT_OPEN message | `7a8a7968e40d` | **REGRESSION_FOUND** | REGRESSION_FOUND | MATCHED_FAILURE, MATCHED_FAILURE, MATCHED_FAILURE | PASS | `01a29fa1-d744-71e0-8022-efbf5f9359d5` | yes |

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
