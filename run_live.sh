#!/usr/bin/env bash
# Live Moss QA run: probe -> contract -> legacy -> Tasks validation.
# Usage: ./run_live.sh <spent_so_far_usd>
#   e.g. portal shows $9.94 remaining of $10  ->  ./run_live.sh 0.06
# Credentials are read from .env and never printed. Output is logged under results/.
set -uo pipefail
cd "$(dirname "$0")"

SPENT="${1:-}"
if ! [[ "$SPENT" =~ ^[0-9]+(\.[0-9]+)?$ ]]; then
  echo "Usage: ./run_live.sh <spent_so_far_usd>   (10 minus the portal balance)" >&2
  exit 2
fi
[[ -f .env ]] || { echo ".env not found" >&2; exit 2; }

set -a; source .env; set +a
if [[ -z "${MOSS_PROJECT_ID:-}" || -z "${MOSS_PROJECT_KEY:-}" || "$MOSS_PROJECT_ID" == REPLACE_* || "$MOSS_PROJECT_KEY" == REPLACE_* ]]; then
  echo "Fill in MOSS_PROJECT_ID and MOSS_PROJECT_KEY in .env first" >&2
  exit 2
fi

LOG="results/live-run-$(date -u +%Y%m%dT%H%M%SZ).log"
mkdir -p results
exec > >(tee "$LOG") 2>&1
echo "Live run started $(date -u) · spent so far USD $SPENT · log $LOG"

COMMON=(--spent-so-far-usd "$SPENT")
step() {
  echo; echo "=== $1 ==="; shift
  "$@"; code=$?
  echo "--- exit $code (0 clean, 1 core FAIL found, 2 error/aborted)"
  # A core FAIL is a finding, not a reason to stop. An error (auth, credit, transport) is.
  if [[ $code -ge 2 ]]; then echo "Stopping: resolve the error above before continuing."; exit $code; fi
}

step "Offline selftest" python3 test_inference.py --selftest
step "Probe"    python3 test_inference.py --suite probe "${COMMON[@]}"
step "Contract" python3 test_inference.py --suite contract --max-cost-usd 1.25 --yes "${COMMON[@]}"
step "Legacy"   python3 test_inference.py --suite legacy --yes "${COMMON[@]}"
echo; echo "=== Tasks validation (3 invalid requests, no live tasks) ==="
python3 test_tasks.py; echo "--- exit $?"
echo; echo "Done. Evidence: results/<run_id>/summary.md, results/capabilities.json, results/ledger.json, results/tasks-*/"
