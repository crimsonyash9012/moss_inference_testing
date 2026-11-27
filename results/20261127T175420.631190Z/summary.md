# Moss Inference QA

Developer plan

## legacy

{'PASS': 5, 'SKIP': 2} · 20.47 s · known cost USD 0.000202

| Case | Status | Pass rate | Notes |
|---|---|---:|---|
| basic | PASS | 100% |  |
| stream | PASS | 100% |  |
| missing_input | PASS | 100% |  |
| invalid_input_type | PASS | 100% |  |
| unknown_model | PASS | 100% |  |
| grounded | SKIP | 0% | QA index is absent |
| grounded_unknown | SKIP | 0% | QA index is absent |

## plan_limits

- One project and three index slots. Sequential requests except c10's pair.
- Premium models excluded. Each logical call allows at most two attempts.
