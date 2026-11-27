# Moss Inference QA

Developer plan

## contract

{'FLAKY': 2, 'PASS': 5, 'FAIL': 3, 'WARN': 3} · 144.72 s · known cost USD 0.009968

| Case | Status | Pass rate | Notes |
|---|---|---:|---|
| c01 | FLAKY | 33% | Expected PONG / Expected PONG |
| c02 | PASS | 100% |  |
| c03 | PASS | 100% |  |
| c04 | PASS | 100% |  |
| c05 | FLAKY | 33% | Invalid terminal event or events after termination / Invalid terminal event or events after termination |
| c06 | FAIL | 0% | Streamed and non-streamed text differ / Invalid terminal event or events after termination / Invalid terminal event or events after termination |
| c07 | WARN | 0% | Undocumented outcomes: wrong_case HTTP 400, no_prefix HTTP 400, empty_model HTTP 200, get_method HTTP 404 without request id, wrong_media HTTP 200, six_mib no HTTP response (SSLError: [SYS] unknown error (_ssl.c:2406)), 33_distinct_indexes HTTP 403 permission_error (ownership checked before count; limit untested without 33 real indexes), nonexistent_index HTTP 403 |
| c08 | WARN | 0% | Trailing-whitespace credential accepted (HTTP 200); recorded, not attributed. |
| c09 | FAIL | 0% | Code not recalled from supplied conversation items / Code not recalled from supplied conversation items / Code not recalled from supplied conversation items |
| c10 | FAIL | 0% | Parallel response mixed or omitted its code / Parallel response mixed or omitted its code / Parallel response mixed or omitted its code |
| c11 | PASS | 100% |  |
| c12 | PASS | 100% |  |
| c13 | WARN | 0% | Reply cache observation only; input tokens 37 and 37. |

## plan_limits

- One project and three index slots. Sequential requests except c10's pair.
- Premium models excluded. Each logical call allows at most two attempts.
