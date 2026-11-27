# Moss Inference QA

Developer plan

## contract

{'PASS': 10, 'FAIL': 1, 'WARN': 2} · 57.64 s · known cost USD 0.001965

| Case | Status | Pass rate | Notes |
|---|---|---:|---|
| c01 | PASS | 100% |  |
| c02 | PASS | 100% |  |
| c03 | PASS | 100% |  |
| c04 | PASS | 100% |  |
| c05 | PASS | 100% |  |
| c06 | PASS | 100% |  |
| c07 | FAIL | 0% | 33_distinct_indexes expected HTTP 400, got 403 |
| c08 | WARN | 0% | Trailing-whitespace credential accepted (HTTP 200); recorded, not attributed. |
| c09 | PASS | 100% |  |
| c10 | PASS | 100% | The two paced initial calls completed without measured overlap. / The two paced initial calls completed without measured overlap. |
| c11 | PASS | 100% |  |
| c12 | PASS | 100% |  |
| c13 | WARN | 0% | Reply cache observation only; input tokens 0 and 0. |

## plan_limits

- One project and three index slots. Sequential requests except c10's pair.
- Premium models excluded. Each logical call allows at most two attempts.
