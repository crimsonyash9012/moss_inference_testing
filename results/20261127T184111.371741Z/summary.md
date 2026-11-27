# Moss Inference QA

Developer plan

## legacy

{'FLAKY': 2, 'PASS': 5} · 33.37 s · known cost USD 0.003856

| Case | Status | Pass rate | Notes |
|---|---|---:|---|
| basic | FLAKY | 67% | Expected PONG |
| stream | PASS | 100% |  |
| missing_input | PASS | 100% |  |
| invalid_input_type | PASS | 100% |  |
| unknown_model | PASS | 100% |  |
| grounded | PASS | 100% |  |
| grounded_unknown | FLAKY | 33% | Expected exact fixture answer / Expected exact fixture answer |

## plan_limits

- One project and three index slots. Sequential requests except c10's pair.
- Premium models excluded. Each logical call allows at most two attempts.
