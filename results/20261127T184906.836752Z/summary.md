# Moss Inference QA

Developer plan

## contract

{'PASS': 9, 'FLAKY': 1, 'WARN': 3} · 72.95 s · known cost USD 0.002555

| Case | Status | Pass rate | Notes |
|---|---|---:|---|
| c01 | PASS | 100% |  |
| c02 | PASS | 100% |  |
| c03 | PASS | 100% |  |
| c04 | PASS | 100% |  |
| c05 | PASS | 100% |  |
| c06 | FLAKY | 0% | Usage matches except hidden reasoning tokens, which vary per call. / Visible output tokens differ between stream and non-stream / Usage matches except hidden reasoning tokens, which vary per call. |
| c07 | WARN | 0% | Undocumented outcomes: wrong_case HTTP 400, no_prefix HTTP 400, empty_model HTTP 200, get_method HTTP 404 without request id, wrong_media HTTP 200, six_mib no HTTP response (SSLError: [SYS] unknown error (_ssl.c:2406)), 33_distinct_indexes HTTP 403 permission_error (ownership checked before count; limit untested without 33 real indexes), nonexistent_index HTTP 403 |
| c08 | WARN | 0% | Trailing-whitespace credential accepted (HTTP 200); recorded, not attributed. |
| c09 | PASS | 100% |  |
| c10 | PASS | 100% |  |
| c11 | PASS | 100% |  |
| c12 | PASS | 100% |  |
| c13 | WARN | 0% | Reply cache observation only; input tokens 225 and 0. |

## plan_limits

- One project and three index slots. Sequential requests except c10's pair.
- Premium models excluded. Each logical call allows at most two attempts.
