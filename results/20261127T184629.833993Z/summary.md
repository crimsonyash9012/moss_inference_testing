# Moss Inference QA

Developer plan

## legacy

{'FAIL': 2, 'FLAKY': 2, 'PASS': 3} · 48.74 s · known cost USD 0.006959

| Case | Status | Pass rate | Notes |
|---|---|---:|---|
| basic | FAIL | 0% | Expected PONG / Expected PONG / Expected PONG |
| stream | FLAKY | 33% | Invalid terminal event or events after termination / Invalid terminal event or events after termination |
| missing_input | PASS | 100% |  |
| invalid_input_type | PASS | 100% |  |
| unknown_model | PASS | 100% |  |
| grounded | FAIL | 0% | Expected exact fixture answer / Expected exact fixture answer / Expected exact fixture answer |
| grounded_unknown | FLAKY | 67% | Expected exact fixture answer |

## plan_limits

- One project and three index slots. Sequential requests except c10's pair.
- Premium models excluded. Each logical call allows at most two attempts.
