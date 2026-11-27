# Moss Inference QA

Stdlib-only Python harness that tests the Moss Inference gateway (`POST https://inference.moss.dev/v1/responses`) and the Tasks API validation, within the $10 Developer credit.

## What it checks
- **29 live cases:** probe (p00–p08), contract (c01–c13: usage arithmetic, SSE order, error shapes, auth, caps, isolation), legacy (7 original cases, including grounded retrieval against a seeded index).
- **66 offline tests** replay every case against a scripted gateway and inject the defect each case targets. No network, no cost.
- A pre-request budget guard and a ledger track spend; credentials are redacted from all saved evidence.

## Results (2026-11-27)
Run on `moss/fastlane-1`, `minimax-m3.1-flash`, `gpt-6-luna` and `gemini-3.8-flash`: legacy 7/7 on every model, no contract failures. Findings (MiniMax metering varies for identical input, empty model string accepted, 6 MiB body gets a reset, bare 404 on GET) are in [LIVE_RESULTS.md](LIVE_RESULTS.md). Suite assessment: [TEST_SUITE_REPORT.md](TEST_SUITE_REPORT.md).

## Run
```bash
cp .env.example .env                       # add MOSS_PROJECT_ID and MOSS_PROJECT_KEY
python3 test_inference.py --selftest       # offline, free
python3 test_inference.py --suite all --dry-run   # cost plan, no requests
set -a; source .env; set +a
python3 test_inference.py --suite probe
python3 test_inference.py --suite contract --max-cost-usd 1.25 --yes
python3 test_inference.py --suite legacy --yes
python3 test_tasks.py                      # Tasks validation; --live adds billable tasks
```
Grounding cases need indexes `qa-main` (and `qa-alt` for p08) built from [data/upload/](data/upload/) or `setup_indexes.py` (needs the `moss` SDK). Without them those cases SKIP.

## Notes
- Pass `--spent-so-far-usd` (10 minus portal balance) so the ledger starts correctly.
- Costs are computed from `prices.json`; platform, retrieval-build and browser charges must be reconciled in the portal.
- Not covered yet: concurrency, rate limits, multi-index retrieval, full model sweep, BYOK, latency percentiles, Tasks lifecycle. Original plan: [docs/ORIGINAL_PLAN.md](docs/ORIGINAL_PLAN.md).
