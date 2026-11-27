# Test suite report: Moss Inference QA harness

Date: 2026-11-27 · Python 3.12.6 · stdlib only

## TL;DR

| | Before this pass | Now |
|---|---|---|
| Offline tests (`python test_inference.py --selftest`) | 8 | **66, all passing** (~22 s, no network) |
| Live cases with an offline proof that they can PASS | 0 of 29 | **29 of 29** |
| Live cases with an offline proof that they catch their target defect | 0 of 29 | **29 of 29** |
| Tasks runner (`test_tasks.py`) tests | 0 | 5 |
| Bugs fixed in the harness | | 4 offline + 6 found by the live runs |
| Live runs of the Python harness against the real gateway | 0 | **Done 2026-11-27 on 4 models** (Fastlane, MiniMax M3.1 Flash, GPT-6 Luna, Gemini 3.8 Flash), see [LIVE_RESULTS.md](LIVE_RESULTS.md). Legacy 7/7 on every model, including grounding; contract 0 FAIL |

**Overall rating: 7.1 / 10** (6.8 before the live run). Within the scope that's been built, the harness is strong, verified offline, and has now run against the real gateway. The live runs also exposed harness flaws (prompt design, a confounded case, a 64-token cap too small for reasoning models), all fixed. The rating is held back mainly because steps 4–8 of the README plan don't exist yet. The rubric is at the end.

---

## 1. What the test suite contains

The repo has two separate kinds of tests.

### A. Live QA suites (send billable requests to Moss)

Run them with `python test_inference.py --suite {probe|contract|legacy|all}`. There are 29 cases in total.

| Suite | Cases | What each one asserts |
|---|---|---|
| **probe** (9) | p00–p08 | p00: the control plane lists indexes. p01: two identical requests with `X-Moss-Cache: off` are accepted and have nonzero input tokens. p02–p05: `temperature`, `json_object` and `json_schema` are accepted or rejected with a field-specific error, and `previous_response_id` must be rejected. p06: SSE event types, terminal usage fields and rate-limit headers. p07: `status=incomplete` with reason `max_output_tokens`. p08: two indexes in one comma-separated header. Results go to `results/capabilities.json` with three states: supported, unsupported and undetermined/untested. |
| **contract** (13) | c01–c13 | c01: exact `PONG`, response id, model echo, usage arithmetic and a unique `X-Moss-Request-Id`. c02: five distinct response ids. c03: metered input tokens grow with input length. c04: a 16-token cap gives `incomplete`. c05: SSE ordering (created → delta → exactly one terminal, increasing sequence numbers). c06: stream and non-stream text and token totals match. c07: 17 malformed or invalid requests, checking documented status/type/code, a consistent error shape, no 5xx and no credential echo. c08: authentication failures. c09: stateful fields are rejected, and only replayed history recalls `KIWI-5521`. c10: two parallel calls stay isolated, or one is cleanly throttled. c11: unknown, null, invalid and ignored fields, plus the alias model echo. c12: a truncated stream ends in `response.incomplete`. c13: reply-cache observation only. |
| **legacy** (7) | basic, stream, missing_input, invalid_input_type, unknown_model, grounded, grounded_unknown | These are the seven original PowerShell cases, now with executable pass/fail criteria. The grounding cases first check the index contents against the seeded fixture (`getDocs`), then require the exact warranty code or `NOT_FOUND`. |

Every live case produces a verdict: PASS, WARN, FAIL, FLAKY, SKIP or ERROR. A worst-case cost guard runs before each request, every attempt is recorded in a crash-safe ledger, credentials are redacted from all evidence, and the exit code is 0 (clean), 1 (a core case failed) or 2 (error or aborted).

### B. Offline self-tests (no network, no cost)

Run them with `python test_inference.py --selftest`. That command blocks `socket.connect` and `getaddrinfo`, so any accidental network call fails the run.

| Class | Tests | What it covers |
|---|---:|---|
| `HarnessTests` (original) | 8 | normalize/percentile, fixture determinism, cost and ledger budgeting, redaction, the SSE parser, transport cleanup, pacing, retry and credit-exhaustion paths |
| `ConformingGatewayTests` | 3 | Runs **every** probe, contract and legacy case through the real `Session.dispatch` → `run_case` path against `FakeGateway`, a scripted server that follows the documented contract. Every case must PASS, except c07 and c13, which are designed to always WARN. Also checks the capability map, the headers sent, and that no secret appears in any written file. |
| `ContractMutationTests` | 14 | For each of c01–c13, injects the defect the case exists to catch and asserts the expected verdict. Examples: wrong model echo, inconsistent usage sum, missing request id, duplicate ids, flat metering, a missing `incomplete` status, five kinds of broken SSE stream, a stream/non-stream text mismatch, cache-only usage drift (WARN), an invalid request accepted, a 5xx, a changed error key set, an echoed credential, 403 instead of 401, trailing whitespace accepted (WARN, not FAIL), stateful fields accepted, mixed parallel answers, a throttle without `Retry-After`, a dropped parallel call, an unknown field accepted, and a wrong alias echo. Also proves FLAKY scoring (2 of 3 repeats passing). |
| `ProbeAndLegacyMutationTests` | 7 | Probe states: unsupported, undetermined, inconsistent across identical calls, 402 leading to ERROR, 500 leading to FAIL with state undetermined, missing indexes leading to SKIP/untested, and an empty probe run marking every feature untested. Legacy: wrong grounded code, a non-`NOT_FOUND` answer, an absent index (SKIP), fixture drift (SKIP), and `getDocs` returning 500 (ERROR). |
| `SessionTests` | 8 | Header construction for every auth, cache and grounding mode; temperature injected only when the probe confirmed it; costing for 4xx, reply-cache hits and unknown 5xx (where the reservation is kept); guards for rejected credentials, missing inventory, overlapping requests and insufficient credit; a missing `Retry-After` deferring 60 s on a virtual clock; result aggregation; credential echo causing FAIL; abort on credit exhaustion; summary and cost report rendering, including escaped `\|` in notes. |
| `CoreAndAccountTests` | 7 | `Call.bounds` limits; admission rates including the vendor floor and cache-write margin; strict `usage_ok` (rejects bools and negatives); invalid cached-token values; `output_text` and `check_error`; redaction of URL-encoded, plus-encoded and `Bearer` forms; ledger crash safety, cancel, settle and version check; guard boundaries; the run lock. |
| `TransportTests` | 5 | **The archived real gateway stream from Nov 25 parses and passes `stream_check`.** Also: parser error lines, every `Retry-After` form (seconds, negative, HTTP-date, inf, garbage), `wire_body` variants, and `exchange` for SSE, non-JSON 502, connection refused, and a BrokenPipe that is tolerated only for the 6 MiB case. |
| `CliTests` | 6 | Every argument-validation error; `--list-cases` lists exactly 29; `--dry-run --fixtures-out` reproduces `data/fixtures.json` byte-for-byte and writes no ledger; admission refusals; an end-to-end `execute()` exiting 0, 1 and 2; the probe writing `capabilities.json`; `main()` redacting secrets from error messages. |
| `TasksRunnerTests` | 5 | `test_tasks.py` against a scripted Tasks API: the three invalid-input probes, cancellation of an invalid task the API wrongly accepted, stopping on 401 or a missing id, the full `--live` lifecycle (schema task and cancelled task), unexpected 200 instead of 202, and redaction of echoed credentials. |

**Checking the tests themselves.** I temporarily reintroduced seven harness regressions, including each of the four bugs fixed below, a disabled model-echo check, disabled fixture verification and a disabled throttle-shape check. The new tests caught **7 out of 7**. The source was restored afterwards and diffed clean.

---

## 2. Bugs fixed in the harness during this pass

| File | Problem | Fix |
|---|---|---|
| [moss_qa/core.py](moss_qa/core.py) `stream_check` | Only checked that `sequence_number` values were unique, so an out-of-order stream passed. The README requires sequence validation. | Now requires strictly increasing values. |
| [moss_qa/probe.py](moss_qa/probe.py) p07 | `incomplete_details: null` raised `AttributeError`, so the gateway defect was reported as a harness ERROR. | Now uses `or {}`, so it is a clean FAIL. |
| [moss_qa/contract.py](moss_qa/contract.py) c06 | Compared whole usage objects, so a cache-accounting difference counted as a parity failure. The README says to distinguish cache accounting from input/output totals. | Totals must match. A difference only in cache details is a WARN, and both objects are kept. |
| [moss_qa/contract.py](moss_qa/contract.py) c08 | A 200 for a trailing-whitespace credential was a core FAIL. The README says that alone "cannot establish an authentication defect". | Recorded as a WARN with a note. 401/403 still pass. |

## 3. Findings that are not fixed (your decision)

1. **The default command is refused by its own budget guard.** `python test_inference.py` runs the contract suite with a worst case of $1.22, above the default `--max-cost-usd 1.0`. $0.92 of that is c11 `null_cap`: it reserves the full 262,144-token Fastlane context as output, times two attempts. `CliTests.test_admission` pins this behaviour. Options: raise the default cap to $1.25, or move `null_cap` behind an opt-in flag.
2. **c02 can be confounded by the reply cache.** All five calls send the same payload. If the probe can't confirm cache bypass, the gateway may serve cached replies with repeated ids. A FAIL there would reflect cache behaviour, not id generation.
3. **Documentation drift.** The README plan says "c01–c10", but the code has c01–c13. `--skip-premium` is accepted but never read.
4. **The network block only applies under `--selftest`.** `python -m unittest moss_qa.selftest_suites` also works, but without the socket guard.
5. **`test_tasks.py` has no spending guard**, unlike the inference harness, and the PowerShell runners have no tests.

## 4. What is not there yet

- **Steps 4–8 of the README plan aren't implemented:** i00–i05 instruction following, s01–s02 structured output, r01–r11 retrieval and freshness, the 19-model routing sweep with BYOK and billing reconciliation, latency percentiles, the scale swap, and the limits phase. There's nothing to test for these yet. The `qa-scale` fixture (1,001 docs), `percentile()` and `guard_index_name()` are already in place for them.
- **No live evidence from the Python harness.** The only real results are the Nov 25 PowerShell runs. The offline suite proves the checkers are correct against the documented contract. It can't prove the real gateway matches those docs.

## 5. Rating: 7.1 / 10 (updated after the 2026-11-27 multi-model live runs)

Each dimension is scored 0–10 and weighted by how much it matters for a QA work sample whose job is to make defensible claims about a vendor API.

| Dimension | Weight | Score | Basis |
|---|---:|---:|---|
| **Coverage of the planned scope** | 25% | 4 | Steps 2–3 of 8 are done (29 cases). Instructions, structured output, retrieval, routing, billing, latency and limits are missing. Those are the areas most likely to find real product issues. |
| **Oracle strength** (do assertions decide, or just log?) | 20% | 8 | Exact answers from a seeded fixture with unique codes, index contents verified before grounding is judged, usage arithmetic, error status/type/code/shape checks, and request-id uniqueness. Observations (c07 extras, c13) are kept separate from verdicts. Down from 9: the live run showed that c04 and c12 used a prompt that didn't reliably reach the cap, and that the c07 33-index check was confounded by ownership validation. The fixed 64-token cap also didn't account for reasoning models. All are fixed, but none were caught before going live. |
| **Trustworthiness of the checkers** (offline verification) | 20% | 8.5 | Every case is proven to PASS on conforming input and to FAIL/WARN/SKIP on its target defect. 7/7 injected regressions were caught. A real captured stream is used as a fixture. Not higher because `FakeGateway` is my reading of the docs: if the docs and the gateway disagree, both the fake and the harness share the blind spot. |
| **Safety** (cost, credentials, cleanup) | 15% | 9 | Worst-case admission before any request, a crash-safe ledger that keeps reservations for unknown costs, credit-exhaustion abort, an exclusive run lock, multi-form redaction now verified on every written file, and fixture-index deletion limited to `qa-` names. Points off for the refused default command and no guard in `test_tasks.py`. |
| **Live evidence** | 10% | 7.5 | All suites ran live on 4 models, and grounding was verified against the seeded `qa-main`. Multi-index (no `qa-alt`, by choice) and true concurrency (c10 calls never overlapped) are still unproven. |
| **Maintainability** | 10% | 7 | Stdlib only, deterministic, 63 tests in about 20 s with no network. Against that: dense closure-heavy case definitions, tests coupled to call names, and fsync on every ledger write slowing the mutation tests. |
| **Weighted total** | | **7.1** | 1.0 + 1.6 + 1.7 + 1.35 + 0.75 + 0.7 = 7.1 |

Before this pass, the same rubric gives about **5.5**. The checkers had never been run against any input (trustworthiness about 3), and the four bugs above were live.

**What would move the score:** Implementing retrieval r01–r11 and instructions i00–i05 with the same fake-gateway mutation pattern (+1.0 to +1.5). Fixing findings 1–3 (+0.2).

## How to run

```bash
python test_inference.py --selftest                       # 66 offline tests, network blocked
python test_inference.py --suite all --list-cases         # 29 live cases
python test_inference.py --suite all --dry-run            # per-call cost plan, no requests
MOSS_PROJECT_ID=… MOSS_PROJECT_KEY=… python test_inference.py --suite probe
```
