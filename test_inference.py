"""Run the Moss Inference platform QA suites or inspect their cost offline."""
import argparse
import json
import math
import sys
import time
from contextlib import nullcontext
from datetime import datetime, timezone
from pathlib import Path

from moss_qa.account import Ledger, exclusive_run, guard
from moss_qa.core import FAST, PREMIUM, PRICES, ROOT, Redactor, RunError, save_json
from moss_qa.fixtures import fixtures
from moss_qa.legacy import legacy
from moss_qa.contract import contract
from moss_qa.probe import finalize_probe, probe
from moss_qa.run import Session, report

SUITES = {"probe": probe, "contract": contract, "legacy": legacy}


def parser():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--suite", choices=[*SUITES, "all"], default="contract")
    p.add_argument("--model", choices=list(PRICES["models"]), default=FAST)
    p.add_argument("--repeat", type=int, default=3)
    p.add_argument("--seed", type=int, default=1337)
    p.add_argument("--index-main", "--index", default="qa-main")
    p.add_argument("--index-alt", default="qa-alt")
    p.add_argument("--index-empty", default="qa-empty")
    p.add_argument("--requests-per-second", type=float, default=1.5)
    p.add_argument("--max-cost-usd", type=float, default=1.0)
    p.add_argument("--spent-so-far-usd", type=float)
    p.add_argument("--results-dir", type=Path, default=ROOT / "results")
    p.add_argument("--fixtures-out", type=Path, help="Write seeded fixture data with --dry-run")
    for flag in ("i-know-the-credit-limit", "dry-run", "selftest", "list-cases", "yes", "yes-all", "skip-premium"):
        p.add_argument("--" + flag, action="store_true")
    return p


def show_plan(suites, args):
    total = 0
    redact = Redactor()
    for suite, cases in suites.items():
        amount = 0
        for case in cases:
            repeats = args.repeat if case.repeated else 1
            for call in case.calls:
                inp, out = call.bounds()
                in_price, out_price = call.admission_rates()
                usd = repeats * 2 * call.estimate()
                amount += usd
                print(f"{suite}/{case.id}/{call.name}  {call.billing_model}  "
                      f"{repeats} x up to 2 attempts, ({inp} in x {in_price:g} + {out} out x {out_price:g})/1M, "
                      f"{int(call.grounded)} retrieval x {PRICES['retrieval_usd']:.4f} per attempt, USD {usd:.6f}")
                if args.dry_run:
                    print(" ", json.dumps(redact({"method": call.method, "body": call.payload,
                          "headers": call.headers, "auth_variant": call.auth, "cache_mode": call.cache,
                          "wire": call.wire, "endpoint": "/v1/manage" if call.control else "/v1/responses"}),
                          ensure_ascii=False))
        print(f"{suite} worst-case USD {amount:.6f}")
        total += amount
    return total


def execute(args):
    if args.repeat < 1 or not math.isfinite(args.requests_per_second) or args.requests_per_second <= 0:
        raise RunError("Repeat and rate must be positive and finite")
    if args.spent_so_far_usd is not None and not 0 <= args.spent_so_far_usd <= 10:
        raise RunError("Spent so far must be between 0 and 10 USD")
    if args.model in PREMIUM:
        raise RunError("Premium models are reserved for the future m01 sweep")
    if len({args.index_main, args.index_alt, args.index_empty}) != 3 or any(
        not s or "," in s or not s.isascii() or not s.isprintable()
        for s in (args.index_main, args.index_alt, args.index_empty)
    ):
        raise RunError("Use three distinct printable index names without commas")
    if args.fixtures_out and not args.dry_run:
        raise RunError("--fixtures-out requires --dry-run")
    selected = SUITES if args.suite == "all" else {args.suite: SUITES[args.suite]}
    suites = {name: build(args) for name, build in selected.items()}
    offline = args.selftest or args.list_cases or args.dry_run
    with nullcontext() if offline else exclusive_run(args.results_dir):
        ledger = Ledger(args.results_dir, args.spent_so_far_usd)
        def balance():
            print(f"spent so far / $10.00: USD {ledger.spent:.6f} (includes unresolved reservations)", flush=True)
        balance()
        try:
            if args.selftest:
                from moss_qa.selftest import run
                return run()
            if args.list_cases:
                for suite, cases in suites.items():
                    for case in cases:
                        print(suite, case.id, case.criterion)
                return 0
            estimate = show_plan(suites, args)
            print(f"Invocation worst-case USD {estimate:.6f}")
            if args.dry_run:
                if args.fixtures_out:
                    save_json(args.fixtures_out, fixtures(args.seed))
                try:
                    guard(estimate, ledger.spent, args.max_cost_usd, args.i_know_the_credit_limit)
                except RunError as ex:
                    print("Live admission would refuse:", ex)
                return 0
            guard(estimate, ledger.spent, args.max_cost_usd, args.i_know_the_credit_limit)
            if estimate > 0.25 and not args.yes:
                raise RunError("Estimate exceeds USD 0.25; supply --yes")
            run_id = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%S.%fZ")
            session = Session(args, run_id, ledger)
            if not session.key or not session.project:
                raise RunError("Set MOSS_PROJECT_ID and MOSS_PROJECT_KEY in the environment")
            save_json(ledger.path, ledger.data)
            started = time.perf_counter()
            summaries = {}
            limits = ["One project and three index slots. Sequential requests except c10's pair.",
                      "Premium models excluded. Each logical call allows at most two attempts."]
            try:
                for name, cases in suites.items():
                    if name == "probe":
                        session.caps = {"model": FAST, "run_id": run_id, "features": {}}
                    elif not session.supports("cache_off"):
                        limits.append(f"{name}: cache bypass unconfirmed; header omitted, reply-cache hits recorded.")
                    session.suite = name
                    summaries[name] = []
                    for case in cases:
                        summaries[name].append(session.run_case(case))
                        if session.abort.is_set():
                            print("Credit exhausted; aborted the entire run.")
                            break
                    if name == "probe":
                        finalize_probe(session, summaries[name])
                        session.caps["complete"] = not session.abort.is_set() and all(
                            r["status"] not in ("ERROR", "FAIL") for r in summaries[name])
                        save_json(args.results_dir / "capabilities.json", session.redact(session.caps))
                        save_json(session.folder / "capabilities.json", session.redact(session.caps))
                    if session.abort.is_set():
                        break
                    if args.suite == "all" and name != list(suites)[-1] and not args.yes_all:
                        if not sys.stdin.isatty() or input("Continue to next suite? [y/N] ").lower() != "y":
                            limits.append("Operator stopped before the next suite.")
                            break
            finally:
                report(session, summaries, limits, started)
            cases = [r for records in summaries.values() for r in records]
            if any(r["tier"] == "core" and r["status"] == "FAIL" for r in cases):
                return 1
            return 2 if any(r["status"] == "ERROR" for r in cases) or session.abort.is_set() else 0
        finally:
            balance()


def main():
    try:
        return execute(parser().parse_args())
    except (RunError, ValueError, OSError, KeyError) as ex:
        from moss_qa.core import Redactor
        import os
        safe = Redactor(*(os.getenv(k) for k in ("MOSS_PROJECT_KEY", "MOSS_PROJECT_ID", "MOSS_TEST_PROVIDER_KEY")))
        print("Harness error:", safe(str(ex)), file=sys.stderr)
        return 2


if __name__ == "__main__":
    sys.exit(main())

