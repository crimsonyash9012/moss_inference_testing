# Moss work sample

The workspace includes a Python inference runner, Windows PowerShell runners, and saved results from November 25, 2026. The PowerShell instructions below describe the original work sample.

## Python QA expansion — step 1 of 8, November 26, 2026

### Legacy audit

`test_inference.py` defines five unconditional cases and two grounding cases enabled by `--index`. Grounding lives in the same file. The Python CLI currently accepts only `--index`. Its nested redactor replaces literal project credentials in strings, and each case writes a JSON record with a `review_criterion`. None of the seven cases assigns a verdict. An interrupted run can exit successfully with cases missing.

| Existing case | Gap in the recorded evidence | Planned legacy acceptance check |
|---|---|---|
| `basic` | A plausible shipping answer can pass visual inspection without exercising a known answer or correct accounting. | Require HTTP 200, exact normalized `PONG`, a nonempty ID, the requested model, and integer token counts that add up. |
| `stream` | The reader silently skips malformed JSON and accepts EOF after any event. | Parse every data line, require created → text delta(s) → completed, validate sequence numbers when present, and reconstruct `hello`. Record first-delta time. |
| `missing_input` | The status is logged even when the gateway accepts the request. | Send the original payload without input. Require a 4xx validation response with a JSON error object and no credential echo. |
| `invalid_input_type` | An error due solely to auth or quota could be mistaken for input validation. | Preserve numeric input `42`. Require a client validation error consistent with the missing-input case. |
| `unknown_model` | A successful fallback or an unrelated server failure has no effect on the exit code. | Keep the deliberately unknown ID. Require HTTP 400 and the documented model lookup error. |
| `grounded` | The review text assumes a particular FAQ. The historical run used a different portal sample. | Use a product whose code is verified in the selected QA fixture. Require the exact code and check for other fixture codes. |
| `grounded_unknown` | A human must decide whether a prose answer admits uncertainty. | Ask for an absent product against the verified fixture. Require the normalized literal `NOT_FOUND`. |

In the saved run `results/20261125T191452Z/`, the basic response reports 126 input and 43 output tokens, totaling 169. The nine saved stream events reconstruct `hello` and end in completion. All three validation requests returned 400, but their saved bodies are empty. The archive supports the status observations only. Neither those missing bodies nor the mismatched FAQ establishes a Moss defect.

### Documented contracts and decisions for the probe

- Preserve `POST https://inference.moss.dev/v1/responses`, JSON, and bearer auth using the existing `MOSS_PROJECT_ID` and `MOSS_PROJECT_KEY` environment variables. The BYOK header is `X-Moss-Provider-Key`. A single index uses its name and multiple names are comma-separated. Explicitly disable retrieval on ungrounded controls because project defaults can select indexes. [Compatibility](https://docs.moss.dev/docs/inference/openai-compatibility) · [Retrieval](https://docs.moss.dev/docs/inference/retrieval) · [BYOK](https://docs.moss.dev/docs/inference/bring-your-own-key)
- Responses usage includes `input_tokens`, `output_tokens`, `total_tokens`, and cached reads at `input_tokens_details.cached_tokens`. A capped response has `status=incomplete` and a reason at `incomplete_details.reason`. Text streams use `response.created`, `response.output_text.delta`, and a terminal `response.completed`, `response.incomplete`, or `response.failed`. Terminal usage is under `response.usage`. Record the actual events and fields during the human probe. [Responses](https://docs.moss.dev/docs/api-reference/v1/inference/responses) · [Streaming](https://docs.moss.dev/docs/inference/streaming) · [Pricing](https://docs.moss.dev/docs/inference/pricing)
- The reference accepts `temperature` and both JSON formats on the Responses route. Vendor restrictions apply. For example, Anthropic on the Moss key refuses temperature zero and JSON-object mode. Scope probe evidence to its model and route. The documented result for `previous_response_id` is rejection. A specific unsupported-feature response can justify skipping the dependent chain while retaining its redacted body. A timeout, auth error, 5xx, or malformed response cannot establish unsupported status. [Responses](https://docs.moss.dev/docs/api-reference/v1/inference/responses) · [Model restrictions](https://docs.moss.dev/docs/inference/models)
- Capture request-limit, remaining and reset headers, the corresponding token headers on Fastlane, and `Retry-After` when present. A 429 can mean exhausted credit. Inspect its error code before attributing it to concurrency. Trailing whitespace on an Authorization field can be stripped in transit, so a 200 for that variant cannot by itself establish an authentication defect. [Errors and limits](https://docs.moss.dev/docs/inference/errors-and-limits)
- Index management has a REST control plane. `POST https://service.usemoss.dev/v1/manage` takes `projectId`, `x-project-key`, and `x-service-version: v1`. Actions include `listIndexes`, `deleteIndex`, `getDocs`, `addDocs`, and `deleteDocs`. Document mutations return jobs. Creation uses `initUpload`, a signed PUT of precomputed index data, `startBuild`, then `getJobStatus`. The reference gives no plain-text fixture encoder for that PUT. Use the documented SDK create operation for optional setup or use pre-created portal indexes. Use REST for subsequent document mutations. Record empty-index creation support and multi-index acceptance only when the human has the necessary indexes. [Control-plane auth](https://docs.moss.dev/docs/api-reference/v1/getting-started/authentication) · [Upload](https://docs.moss.dev/docs/api-reference/v1/index-management/initUpload) · [Build](https://docs.moss.dev/docs/api-reference/v1/index-management/startBuild) · [Add documents](https://docs.moss.dev/docs/api-reference/v1/document-operations/addDocs) · [Delete documents](https://docs.moss.dev/docs/api-reference/v1/document-operations/deleteDocs) · [SDK creation](https://docs.moss.dev/docs/reference/python/classes/MossClient)

### Implementation plan

| Step | Files and outcome |
|---|---|
| 2. Harness and legacy | Keep `test_inference.py` as the CLI. Add shared stdlib transport, assertions, redaction, call planning, cost ledger, reports and offline tests under `moss_qa/`. Add the supplied dated catalog to `prices.json`. Route all seven legacy cases through the same checks and budget guard. |
| 3. Probe and contract | Implement the Fastlane capability probe and c01–c10. Keep observed, unsupported and untested capabilities distinct in `results/capabilities.json`. |
| 4. Instructions and structured output | Add i00–i05 and s01–s02 with raw-text checks, feature evidence and per-repeat outcomes. |
| 5. Retrieval | Generate `data/fixtures.json`, preflight the three slots, support existing indexes, and add r01–r11 with cleanup for freshness mutations. |
| 6. Routing and billing | Add the 19-model sweep, cheap-provider parity, conditional BYOK, token cost report and portal reconciliation guide. |
| 7. Latency and scale | Add round-robin streaming measurements, separate connection timing, and the opt-in temporary index swap with restoration. Write raw samples and percentile reports. |
| 8. Limits and runbook | Add the bounded limits phase. Finish the README with human commands and costs from the same offline planner that enforces the budget. |

Use the supplied November 26 portal prices for the requested report. Some November 5 documentation rates differ, and some models charge for cache writes. The admission estimate should cover the higher applicable rates, grounded context, retrieval charges, possible retries and in-flight requests. Log actual platform-operation charges as unknown pending reconciliation. Interpret `--spent-so-far-usd` as cumulative dollars consumed. A remaining balance of $8.50 on the original $10 means $1.50 spent. [Model prices](https://docs.moss.dev/docs/inference/models) · [Inference billing](https://docs.moss.dev/docs/inference/pricing)

Use `X-Moss-Cache: off` for measurements of prefix caching, token scaling, freshness and model latency. The reply cache can serve an identical request with zero input tokens. In stream parity, preserve both usage objects and distinguish changes in cache accounting from changes in input/output totals. A deterministic answer mismatch records the observed behavior. Attribution to the gateway requires independent evidence, such as a wrong model echo or inconsistent usage arithmetic. [Cache controls](https://docs.moss.dev/docs/inference/openai-compatibility) · [Cache accounting](https://docs.moss.dev/docs/inference/pricing)

Reserve one attempt per premium model, including transport failures, to honor the one-call ceiling. Use the 128-token reasoning retry only on eligible nonpremium m01 calls. Keep scale and limits explicit opt-ins. The three-index quota requires temporarily exchanging `qa-empty` for `qa-scale` after successful retrieval coverage. Most requests run sequentially. The concurrency cases characterize the Developer account, and the documented session quota alone does not establish an inference HTTP concurrency limit. [Plan limits](https://docs.moss.dev/docs/pricing) · [Inference limits](https://docs.moss.dev/docs/inference/errors-and-limits)

## Inference tests

Open PowerShell in this folder and run:

```powershell
Set-ExecutionPolicy -Scope Process Bypass
.\test_inference.ps1
```

Enter your project ID and key when prompted. Key input is hidden and the scripts do not save credentials. The default run sends five sequential requests: basic response, streaming response, missing input, numeric input, and unknown model. It stops on authentication, billing, permission, throttling, or connectivity problems. Review the saved JSON under `results`.

The streaming probe records the full SSE response, but PowerShell buffers it; elapsed time is not time to first token. Create the FAQ index from the provided quickstart first, then run `.\test_inference.ps1 -Index faq` for the grounding checks. The script does not create or delete indexes.

## Tasks tests

See [TASKS.md](TASKS.md). The default run checks invalid task inputs. `-Live` adds two billable browser tasks, including cancellation.

The $10 signup credit lets us proceed, though there is no hard total-spend cap in these scripts. Moss docs say `max_cost_usd` only caps model calls; browser and traffic charges can be additional, and failed or cancelled tasks can still incur charges. Check the balance before and after live tasks.

## Before publishing

Inspect all result files. The scripts redact the entered project key and ID, but responses may contain other private information. Use only synthetic prompts. Never publish credentials, `.env` files, or private dashboard screenshots. Record the actual credit change and your OS/PowerShell version.

## Portal notes to capture

Record your actual experience locating the credit balance, creating a key, finding models, using the playground, and inspecting logs. For each friction point, note what you clicked, what happened, and one concrete improvement. The supplied screenshot only shows the Configure page with no key created at that time; it does not establish a product defect.

The recruiting email promises $10 signup credits, and you confirmed they are present. The quickstart says to add credits first. This may be a recruiting promotion; report the observed balance without calling it a billing defect.

## Still needed for the submission

- Run the inference checks and FAQ grounding check.
- Run Tasks validation checks and decide whether the limited live tasks fit the remaining balance.
- Record your portal impressions.
- Write the one-page review from observed results, in your own words.
- Publish this folder as a GitHub repository and add its link to the one-pager.
