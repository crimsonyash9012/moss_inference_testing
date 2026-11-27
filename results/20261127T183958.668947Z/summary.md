# Moss Inference QA

Developer plan

## contract

{'PASS': 6, 'FLAKY': 3, 'FAIL': 1, 'WARN': 3} · 72.51 s · known cost USD 0.002330

| Case | Status | Pass rate | Notes |
|---|---|---:|---|
| c01 | PASS | 100% |  |
| c02 | PASS | 100% |  |
| c03 | PASS | 100% |  |
| c04 | PASS | 100% |  |
| c05 | FLAKY | 67% | Invalid terminal event or events after termination |
| c06 | FAIL | 0% | Input/output token totals differ between stream and non-stream / Input/output token totals differ between stream and non-stream / Input/output token totals differ between stream and non-stream |
| c07 | WARN | 0% | Undocumented outcomes: wrong_case HTTP 400, no_prefix HTTP 400, empty_model HTTP 200, get_method HTTP 404 without request id, wrong_media HTTP 200, six_mib no HTTP response (SSLError: [SYS] unknown error (_ssl.c:2406)), 33_distinct_indexes HTTP 403 permission_error (ownership checked before count; limit untested without 33 real indexes), nonexistent_index HTTP 403 |
| c08 | WARN | 0% | Trailing-whitespace credential accepted (HTTP 200); recorded, not attributed. |
| c09 | FLAKY | 67% | Fresh request failed or contained the planted word |
| c10 | FLAKY | 67% | The two paced initial calls completed without measured overlap. / Parallel response mixed or omitted its code |
| c11 | PASS | 100% |  |
| c12 | PASS | 100% |  |
| c13 | WARN | 0% | Reply cache observation only; input tokens 211 and 0. |

## plan_limits

- One project and three index slots. Sequential requests except c10's pair.
- Premium models excluded. Each logical call allows at most two attempts.
