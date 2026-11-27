# Moss Inference QA

Developer plan

## contract

{'PASS': 8, 'FAIL': 2, 'ERROR': 1, 'WARN': 2} · 56.70 s · known cost USD 0.001924

| Case | Status | Pass rate | Notes |
|---|---|---:|---|
| c01 | PASS | 100% |  |
| c02 | PASS | 100% |  |
| c03 | PASS | 100% |  |
| c04 | FAIL | 0% | Expected status=incomplete and incomplete_details.reason=max_output_tokens / Expected status=incomplete and incomplete_details.reason=max_output_tokens / Expected status=incomplete and incomplete_details.reason=max_output_tokens |
| c05 | PASS | 100% |  |
| c06 | PASS | 100% |  |
| c07 | ERROR | 0% | Transport error: SSLError: [SYS] unknown error (_ssl.c:2406) |
| c08 | WARN | 0% | Trailing-whitespace credential accepted (HTTP 200); recorded, not attributed. |
| c09 | PASS | 100% |  |
| c10 | PASS | 100% | The two paced initial calls completed without measured overlap. / The two paced initial calls completed without measured overlap. |
| c11 | PASS | 100% |  |
| c12 | FAIL | 0% | Invalid terminal event or events after termination / Invalid terminal event or events after termination / Invalid terminal event or events after termination |
| c13 | WARN | 0% | Reply cache observation only; input tokens 127 and 0. |

## plan_limits

- One project and three index slots. Sequential requests except c10's pair.
- Premium models excluded. Each logical call allows at most two attempts.
