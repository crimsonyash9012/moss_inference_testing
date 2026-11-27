# Live QA results: Moss Inference and Tasks API

Runs: 2026-11-27 (UTC) · Developer plan · Python harness from this repo
Models: `moss/fastlane-1` plus three mid-tier vendor models served on the Moss key: `minimax/minimax-m3.1-flash`, `openai/gpt-6-luna`, `google/gemini-3.8-flash`. Premium models were excluded on purpose.

## Bottom line

Through the Moss gateway, all four models pass every legacy check, including **grounded retrieval against the seeded `qa-main` index**, and every deterministic contract check. That covers exact answers, usage arithmetic, unique ids, SSE ordering, output caps, rejection of stateful fields, parallel isolation and authentication errors. The remaining issues are at the edges: unusual request handling, consistency of the error format, and **inconsistent token metering on MiniMax**.

### Final results per model

| Suite | fastlane-1 | minimax-m3.1-flash | gpt-6-luna | gemini-3.8-flash |
|---|---|---|---|---|
| Probe (Fastlane only) | 8 PASS · 1 SKIP¹ | — | — | — |
| Contract (13) | 10 PASS · 3 WARN | 10 PASS · 2 WARN · **1 FLAKY** (c06) | 10 PASS · 3 WARN | 10 PASS · 3 WARN |
| Legacy (7) | **7/7 PASS** | **7/7 PASS** | **7/7 PASS** | **7/7 PASS** |
| Tasks validation | 3 × HTTP 400, as documented (model-independent) | | | |

¹ p08 needs a second index (`qa-alt`). It was left out on purpose to stay within the 3-index Developer limit (`faq`, `product-search-context`, `qa-main`), and nothing else depends on it.

The WARNs are recorded observations, not failures: c07 (unusual requests), c08 (trailing-space key) and c13 (reply cache). On the vendor models, c06 also warns because hidden reasoning-token counts vary from call to call.

| | fastlane-1 | minimax-m3.1-flash | gpt-6-luna | gemini-3.8-flash |
|---|---:|---:|---:|---:|
| Median latency, short exact answer (n) | **716 ms** (6) | 1,520 ms (12) | 1,015 ms (12) | 2,808 ms (12) |
| Input tokens for the identical `PONG` prompt | 118 (always) | **202 or 216** | 31 (always) | 28 (always) |
| Hidden reasoning tokens per short answer | 0 | ~11–64 | ~10–13 | ~35–61 |
| Harness-computed cost, both passes (attempts) | $0.0069 (157) | $0.0122 (170) | $0.0078 (170) | $0.0446 (171) |

**Total cost:** the harness computed **$0.072** in token and retrieval charges across both passes. 58 control-plane or no-response attempts have unknown platform cost, and the `qa-main` index build isn't priced in the docs. Check the portal for the actual figure. Latency figures are small-sample smoke measurements, not benchmarks.

---

## 1. Findings about Moss

| # | Finding | Evidence | Impact | Confidence |
|---|---|---|---|---|
| 1 | **MiniMax input metering varies for identical requests.** The same `PONG` prompt was metered at 202 input tokens 35 times and 216 tokens 11 times, across separate calls and runs. The other three models are perfectly stable. | Every `PONG` call across both passes | About a quarter of MiniMax calls are billed 14 extra input tokens for no visible reason. That could be the upstream provider (for example, a different prompt template per backend) or gateway framing; the evidence can't tell which. | High that it happens; unknown where it comes from |
| 2 | **An empty model string is silently accepted** and runs `moss/fastlane-1`, even when the client meant a vendor model. | c07 `empty_model`: 200 with echo `moss/fastlane-1` in all 6 contract runs. It metered 118 tokens, Fastlane's count. | A client with an unset config variable is billed for a model it never chose, instead of getting an error. | High |
| 3 | **A 6 MiB request body gets a connection reset, not an HTTP 413.** | c07 `six_mib`: `SSLError`, no status, in every run | Large uploads fail with nothing actionable. It may be the edge proxy, but the client experience is the same. | Medium |
| 4 | **`GET /v1/responses` returns a bare 404** with no JSON error and no `X-Moss-Request-Id`. Every other error has both. | c07 `get_method` | Harder to debug and to report. A 405 with the standard error body would be consistent. | High |
| 5 | **`Content-Type` is ignored.** A JSON body sent as `text/plain` returns 200. | c07 `wrong_media` | Lenient and undocumented. | High |
| 6 | **A missing index returns the same 403 as another project's index** ("names an index outside this project"). | c07 `nonexistent_index` | Probably deliberate, since it stops enumeration, but a typo reads like a permissions problem. A hint would help. | High |
| 7 | **Most error `code` values just repeat the `type`.** Missing `input` and numeric `input` get the same message. | c07, legacy | Clients can only branch on `model_not_found` and `missing_provider_key`, which are good. | High |
| 8 | **A bare vendor model name and its prefixed form behave differently.** `gpt-6-luna` gets 400 `missing_provider_key` ("runs on your own openai key"), while `openai/gpt-6-luna` runs on the Moss key. | c07 `vendor_without_key` vs the preflight and all Luna runs | Clear once you know it, but the docs and the error message could say that the prefixed id works without a provider key. | High |
| 9 | **Reply-cache hits always report `input 0 / output 1`**, whatever the original output was (3, 16 or 21 tokens). Hits get a new response id and survive across runs minutes apart. **Incomplete responses are not cached**: Gemini's truncated replies were recomputed, and its completed ones hit the cache. | c13 on all 4 models, both passes | The caching policy itself is sensible. What's charged for a hit needs checking against the portal: the harness assumes $0, while the usage implies 1 output token. | Medium (observation) |
| 10 | A key with a trailing space is accepted (200). | c08, all runs | The space is probably stripped in transit. **Not a defect by itself.** | — |
| 11 | MiniMax's split between visible and reasoning tokens is noisy: identical visible text "PONG" was counted as 5 visible tokens in one call and 3 in another. | c06 MiniMax, run 2 | Minor accounting noise, almost certainly model-side. The cause of the one FLAKY. | Medium |

### What works well (worth saying in the review)

- **Grounding is exact on every model.** With the seeded 37-document `qa-main` index (verified through `getDocs` before every grounded question), all four models returned the exact warranty code, and `NOT_FOUND` for an absent product, in 3 of 3 repeats each. The index builds through the SDK and reads back byte-for-byte; the 4,251-character documents weren't chunked.
- **Multi-model routing is solid.** All three vendor models run on the Moss key with correct model echo, consistent usage arithmetic, standard SSE events and correct `incomplete`/`max_output_tokens` signalling.
- **The gateway reports truncation honestly.** In the first pass, reasoning models used up the 64-token cap on hidden reasoning, and every one of those responses was correctly labelled `incomplete` with the right reason.
- **Model and Tasks error messages are excellent and actionable**, for example "limits.max_runtime_seconds must be a number from 60 to 7200".
- **Parallel isolation held:** answers were never swapped, even when truncated.

---

## 2. Harness problems the live runs exposed (all fixed, then re-run)

| Run | Symptom | Real cause | Fix |
|---|---|---|---|
| 1 | c04/c12 FAIL | The input `hello` made Fastlane greet instead of count, so the cap was never reached. | Input is now "Start now."; finishing below the cap is reported as inconclusive. |
| 1 | c07 ERROR | The 6 MiB reset aborted the case. | Recorded as an observation; the case continues. |
| 2 | c07 FAIL (403) | Made-up index names fail the ownership check before the count limit. | Recorded as "limit untested". |
| 3 | 15 FAIL/FLAKY on MiniMax and Gemini | **A 64-token cap is too small for reasoning models.** Gemini spends about 60 hidden tokens before writing anything, so answers came back empty or cut off ("KIWI-", "ZX-"). | Vendor models now use a 256-token cap; Fastlane keeps 64. After the re-run: 0 FAIL. |
| 3 | c06 FAIL on every reasoning model | Output totals differed only by the hidden reasoning count. | c06 now requires equal input tokens and equal visible output; reasoning variance is noted. MiniMax's input-metering issue still fails it when it occurs. |

All of these are replayed offline. The selftest is now **66 tests, all passing**.

---

## 3. What these results do *not* show

- **Probe p08 and multi-index retrieval** were deliberately not run (no `qa-alt`, by your choice). The probe suite only runs on Fastlane by design, so `temperature`/JSON-format support was not probed per vendor model.
- **Concurrency:** the c10 calls are paced at 1.5 requests per second and didn't truly overlap.
- **The 32-index header limit, the live Tasks lifecycle, and README plan steps 4–8** (instruction following, structured-output content, the full 19-model sweep, BYOK, latency percentiles, limits).
- **Billing:** costs are harness-computed from the Nov 26 price list. Platform and index-build charges are unknown until reconciled with the portal.

## 4. Reproduce

```bash
(set -a; source .env; set +a; .venv/bin/python setup_indexes.py qa-main)    # once; verifies the fixture
./run_live.sh <spent_so_far_usd>                                            # Fastlane: probe, contract, legacy, tasks
python3 test_inference.py --suite contract --model google/gemini-3.8-flash --max-cost-usd 1.7 --yes   # per vendor model
```

Logs: `results/live-multimodel-20261127T183824Z.log` (pass 1) and `results/live-multimodel-rerun-*.log` (pass 2). Per-case evidence is under `results/<run_id>/`.
