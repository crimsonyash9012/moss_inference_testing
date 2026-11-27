"""Execute the admitted call plan and write per-case evidence."""
import json
import os
import threading
import time
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace

from .core import (FAST, PRICES, CheckFailed, CreditExhausted, Redactor, RunError, Skip,
                   body, check_error, cost, err, output_text, read_json, save_json, usage_ok)
from .fixtures import fixtures
from .transport import Pacer, exchange, retry_after

BAD_KEY = "invalid-key-qa-contract"


class Session:
    def __init__(self, args, run_id, ledger, send=exchange):
        self.args, self.run_id, self.ledger, self.send = args, run_id, ledger, send
        self.project = os.environ.get("MOSS_PROJECT_ID", "")
        self.key = os.environ.get("MOSS_PROJECT_KEY", "")
        self.redact = Redactor(self.key, self.project, BAD_KEY, os.environ.get("MOSS_TEST_PROVIDER_KEY"))
        self.pacer = Pacer(args.requests_per_second)
        self.abort = threading.Event()
        self.lock = threading.Lock()
        self.request_ids = set()
        self.last_end = 0
        self.caps = read_json(args.results_dir / "capabilities.json", {})
        self.starting_spend = ledger.spent
        self.inventory = None
        self.error_keys = None
        self.rows = fixtures(args.seed)["indexes"]["qa-main"]
        self.folder = args.results_dir / run_id
        self.suite = ""

    def supports(self, name):
        return self.caps.get("model") == FAST and self.caps.get("features", {}).get(name, {}).get("state") == "supported"

    def headers(self, call):
        if call.control:
            return {"Content-Type": "application/json", "x-project-key": self.key, "x-service-version": "v1"}
        h = {"Content-Type": "application/json", "X-Moss-System-Prompt": "off", **call.headers}
        if not call.grounded:
            h["X-Moss-Retrieve"] = "off"
        if call.cache == "off" or (call.cache == "default" and self.supports("cache_off")):
            h["X-Moss-Cache"] = "off"
        if call.auth != "missing":
            key = BAD_KEY if call.auth == "wrong" else self.key
            h["Authorization"] = f"Bearer {self.project}:{key}" + (" " if call.auth == "space" else "")
        return h

    def dispatch(self, case, call, attempts):
        if call.name == "multiple_indexes":
            if self.inventory is None:
                raise RunError("Index inventory unavailable")
            missing = {self.args.index_main, self.args.index_alt} - self.inventory
            if missing:
                raise Skip("Missing probe indexes: " + ", ".join(sorted(missing)))
        if (not call.control and self.suite != "probe" and self.supports("temperature")
                and call.payload.get("model", FAST) in (FAST, "moss")):
            call = replace(call, payload={**call.payload, "temperature": 0})
        h = self.headers(call)
        reason = "initial"
        for _ in range(2):
            if self.abort.is_set():
                raise CreditExhausted("Credit exhausted; run aborted")
            ceiling = min(10, self.starting_spend + self.args.max_cost_usd)
            entry = self.ledger.reserve(self.run_id, self.suite, case.id, call, reason, ceiling)
            try:
                self.pacer.wait(self.abort.is_set)
            except RunError:
                self.ledger.cancel(entry)
                raise
            r = self.send(call, h, self.project)
            r.update(name=call.name, attempt_reason=reason, model=call.billing_model,
                     request={"method": call.method, "headers": h, "body": call.payload, "wire": call.wire,
                              "path": "/v1/manage" if call.control else "/v1/responses"})
            status, error = r["http_status"], err(r)
            exhausted = status == 429 and error.get("code") == "usage_limit_exceeded"
            if exhausted:
                self.abort.set()
            wire_result = json.dumps([r["headers"], r.get("response"), r.get("response_sse")], ensure_ascii=False)
            r["credential_echo"] = any(k and k in wire_result for k in
                                       (self.key, BAD_KEY, os.environ.get("MOSS_TEST_PROVIDER_KEY")))
            r["usage"] = body(r).get("usage")
            r["raw_text"] = output_text(r)
            hit = (not call.control and status == 200 and usage_ok(r["usage"]) and
                   r["usage"]["input_tokens"] == 0)
            r["reply_cache_hit"] = hit
            unknown = bool(r.get("transport_error")) or status is None or status >= 500
            r["retrievals"] = None if call.grounded and unknown else int(call.grounded and status == 200 and not hit)
            r["retrieval_cost_usd"] = None if r["retrievals"] is None else r["retrievals"] * PRICES["retrieval_usd"]
            if call.control or unknown:
                amount = None
            elif 400 <= status < 500:
                amount = 0.0
            else:
                amount = cost(call.billing_model, r["usage"], r["retrievals"] or 0, hit)
            r["computed_cost_usd"] = amount
            rid = r["headers"].get("x-moss-request-id", "").strip()
            with self.lock:
                r["request_id_ok"] = bool(rid) and rid not in self.request_ids
                if rid:
                    self.request_ids.add(rid)
                r["overlap_error"] = not case.parallel and r["start"] < self.last_end
                self.last_end = max(self.last_end, r["end"])
                attempts.append(r)
            self.ledger.settle(entry, {**r, "usage": self.redact(r["usage"])})
            if exhausted:
                raise CreditExhausted("Credit exhausted (usage_limit_exceeded); run aborted")
            if r["overlap_error"]:
                raise RunError("Sequential requests overlapped")
            if reason != "initial":
                break
            if r.get("no_response_connection_error"):
                reason = "connection_retry"
                continue
            if (self.suite != "limits" and status == 429 and error.get("type") in ("requests", "tokens")
                    and error.get("code") == "rate_limit_exceeded"):
                seconds = retry_after(r["headers"])
                if seconds is None:
                    # Per-minute project window when the server omits a usable delay.
                    seconds = 60
                    r["pacing_note"] = "Missing or invalid Retry-After; used one minute"
                r["pacing_wait_seconds"] = seconds
                self.pacer.defer(seconds)
                reason = "pacing_retry"
                continue
            break
        if r.get("transport_error"):
            if call.wire == "oversize":
                return r   # c07 records an oversize connection reset as an observation
            if case.id == "c10":
                raise CheckFailed("Parallel request dropped or timed out")
            raise RunError("Transport error: " + r["transport_error"])
        if call.auth == "valid" and status == 401 and err(r).get("type") == "authentication_error":
            raise RunError("Project credentials rejected; check the environment")
        if case.id != "c10" and status == 429 and error.get("code") == "rate_limit_exceeded":
            raise RunError("Request still throttled after retry; the case could not be evaluated")
        if call.name == "verify_fixture":
            if status == 404:
                raise Skip("QA index is absent")
            docs = r["response"]
            if status != 200 or not isinstance(docs, list) or not all(isinstance(d, dict) for d in docs):
                raise RunError("Could not verify QA fixture via getDocs")
            actual = {d.get("id"): d.get("text") for d in docs}
            if actual != {d["id"]: d["text"] for d in self.rows}:
                raise Skip("Index contents differ from this seed's qa-main fixture")
        return r

    def run_case(self, case):
        began = time.perf_counter()
        runs = []
        for _ in range(self.args.repeat if case.repeated else 1):
            attempts = []
            notes = []
            try:
                if case.parallel:
                    with ThreadPoolExecutor(max_workers=2) as pool:
                        jobs = [pool.submit(self.dispatch, case, c, attempts) for c in case.calls]
                        results = [f.result() for f in jobs]
                else:
                    results = [self.dispatch(case, c, attempts) for c in case.calls]
                if self.abort.is_set():
                    raise CreditExhausted("Credit exhausted; run aborted")
                if any(r["credential_echo"] for r in attempts):
                    raise CheckFailed("Credential echoed in response or headers")
                if case.id in {"c01", "c08"} and any(not r["request_id_ok"] for r in attempts):
                    raise CheckFailed("Missing or repeated X-Moss-Request-Id")
                if case.id == "c10":
                    if any(r.get("transport_error") or r["elapsed_ms"] > 60000 for r in attempts):
                        raise CheckFailed("Parallel exchange dropped or exceeded 60 seconds")
                    for r in attempts:
                        if r["http_status"] == 429:
                            check_error(r, 429, code="rate_limit_exceeded")
                            if (set(body(r)) != (self.error_keys or {"error"})
                                    or err(r).get("type") not in ("requests", "tokens")
                                    or retry_after(r["headers"]) is None):
                                raise CheckFailed("Unexpected throttle shape or missing Retry-After")
                    initial = [r for r in attempts if r["attempt_reason"] == "initial"]
                    if len(initial) == 2 and max(r["start"] for r in initial) >= min(r["end"] for r in initial):
                        notes.append("The two paced initial calls completed without measured overlap.")
                note = case.evaluate(results, self)
                status = "WARN" if note else "PASS"
                if note:
                    notes.append(note)
            except (RunError, CheckFailed, Skip) as ex:
                status = "ERROR" if isinstance(ex, RunError) else "FAIL" if isinstance(ex, CheckFailed) else "SKIP"
                notes.append(str(ex))
            except Exception as ex:
                status = "ERROR"
                notes.append(f"Harness error: {type(ex).__name__}: {ex}")
            runs.append({"status": status, "notes": notes, "attempts": attempts})
            if self.abort.is_set() or status in ("ERROR", "SKIP"):
                break
        statuses = [r["status"] for r in runs]
        if "ERROR" in statuses or self.abort.is_set():
            status = "ERROR"
        elif "FAIL" in statuses:
            status = "FLAKY" if "PASS" in statuses or "WARN" in statuses else "FAIL"
        elif "SKIP" in statuses:
            status = "SKIP"
        else:
            status = "WARN" if "WARN" in statuses else "PASS"
        calls = [a for r in runs for a in r["attempts"]]
        record = {"id": case.id, "tier": case.tier, "review_criterion": case.criterion,
                  "status": status, "pass_rate": statuses.count("PASS") / len(runs),
                  "duration_s": time.perf_counter() - began, "runs": runs,
                  "notes": [n for r in runs for n in r["notes"]],
                  "known_cost_usd": sum(a["computed_cost_usd"] or 0 for a in calls),
                  "unknown_cost_attempts": sum(a["computed_cost_usd"] is None for a in calls)}
        path = self.folder / self.suite / (case.id + ".json")
        safe = self.redact(record)
        save_json(path, safe)
        print(self.suite, case.id, status, *safe["notes"], flush=True)
        return {k: v for k, v in safe.items() if k != "runs"}


def report(session, summaries, limits, started):
    suites = {}
    lines = ["# Moss Inference QA", "", "Developer plan", ""]
    for name, cases in summaries.items():
        counts = dict(Counter(r["status"] for r in cases))
        flaky = [r["id"] for r in cases if r["status"] == "FLAKY"]
        total = sum(r["known_cost_usd"] for r in cases)
        duration = sum(r["duration_s"] for r in cases)
        suites[name] = {"counts": counts, "flaky": flaky, "known_cost_usd": total,
                        "duration_s": duration, "cases": cases}
        lines.extend([f"## {name}", "", f"{counts} · {duration:.2f} s · known cost USD {total:.6f}", "",
                      "| Case | Status | Pass rate | Notes |", "|---|---|---:|---|"])
        for r in cases:
            note = " / ".join(r["notes"]).replace("\n", " ").replace("|", "\\|")
            lines.append(f"| {r['id']} | {r['status']} | {r['pass_rate']:.0%} | {note} |")
        lines.append("")
    lines.extend(["## plan_limits", ""] + ["- " + s for s in limits] + [""])
    data = {"run_id": session.run_id, "plan": "Developer", "suites": suites, "plan_limits": limits,
            "duration_s": time.perf_counter() - started, "credit_exhausted": session.abort.is_set()}
    save_json(session.folder / "summary.json", session.redact(data))
    (session.folder / "summary.md").write_text(session.redact("\n".join(lines)), encoding="utf-8")
    entries = [a for a in session.ledger.data["attempts"] if a["run_id"] == session.run_id]
    models = {}
    for a in entries:
        row = models.setdefault(a["model"], {"attempts": 0, "known_cost_usd": 0, "retrievals": 0,
                                             "retrieval_cost_usd": 0, "unknown_cost_attempts": 0})
        row["attempts"] += 1
        row["known_cost_usd"] += a["computed_cost_usd"] or 0
        row["unknown_cost_attempts"] += a["computed_cost_usd"] is None
        row["retrievals"] += a.get("retrievals") or 0
        row["retrieval_cost_usd"] += a.get("retrieval_cost_usd") or 0
    totals = {k: sum(m[k] for m in models.values()) for k in next(iter(models.values()), {})}
    save_json(session.folder / "cost_report.json", {"models": models, "total": totals})

