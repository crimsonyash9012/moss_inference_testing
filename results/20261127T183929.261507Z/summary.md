# Moss Inference QA

Developer plan

## legacy

{'PASS': 7} · 29.28 s · known cost USD 0.003973

| Case | Status | Pass rate | Notes |
|---|---|---:|---|
| basic | PASS | 100% |  |
| stream | PASS | 100% |  |
| missing_input | PASS | 100% |  |
| invalid_input_type | PASS | 100% |  |
| unknown_model | PASS | 100% |  |
| grounded | PASS | 100% |  |
| grounded_unknown | PASS | 100% |  |

## plan_limits

- One project and three index slots. Sequential requests except c10's pair.
- Premium models excluded. Each logical call allows at most two attempts.
