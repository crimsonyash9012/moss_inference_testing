# Moss Inference QA

Developer plan

## probe

{'PASS': 8, 'SKIP': 1} · 9.31 s · known cost USD 0.000287

| Case | Status | Pass rate | Notes |
|---|---|---:|---|
| p00 | PASS | 100% |  |
| p01 | PASS | 100% |  |
| p02 | PASS | 100% |  |
| p03 | PASS | 100% |  |
| p04 | PASS | 100% |  |
| p05 | PASS | 100% |  |
| p06 | PASS | 100% |  |
| p07 | PASS | 100% |  |
| p08 | SKIP | 0% | Missing probe indexes: qa-alt, qa-main |

## plan_limits

- One project and three index slots. Sequential requests except c10's pair.
- Premium models excluded. Each logical call allows at most two attempts.
