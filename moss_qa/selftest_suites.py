"""Offline suite, CLI and Tasks-runner tests against a scripted, documented-contract gateway.

Every case evaluator (probe p00-p08, contract c01-c13, legacy x7) is driven through the real
Session.dispatch/run_case path. A conforming fake proves each case can PASS; targeted
mutations prove each case FAILs, WARNs, SKIPs or ERRORs on the defect it exists to catch.
"""
import contextlib
import io
import itertools
import json
import os
import re
import sys
import tempfile
import time
import unittest
from pathlib import Path
from unittest.mock import MagicMock, Mock, patch

from .account import Ledger, exclusive_run, guard
from .contract import contract
from .core import (FAST, PRICES, ROOT, Call, Case, CheckFailed, Redactor, RunError, Skip,
                   check_error, cost, output_text, usage_ok)
from .fixtures import fixtures
from .legacy import legacy, prompt
from .probe import finalize_probe, probe
from .run import BAD_KEY, Session, report
from .transport import Pacer, exchange, parse_sse, retry_after, wire_body

PROJECT, KEY = "proj_fake_77", "fake-project-key-9f3c"
ROWS = fixtures()["indexes"]["qa-main"]
ARCHIVED_STREAM = ROOT / "results" / "20261125T191452Z" / "stream.json"


def error_body(kind, message, code=None):
    return {"error": {"type": kind, "code": code, "message": message}}


def sse_result(events):
    lines = [("data: " + json.dumps(e)).encode() for e in events]
    return parse_sse([b"event: x", *lines, b""], time.perf_counter())


class FakeGateway:
    """Implements the documented Responses and control-plane behaviour the suites assert."""

    def __init__(self, indexes=("qa-main", "qa-alt", "qa-empty"), rows=ROWS, overrides=None):
        self.indexes, self.rows = set(indexes), rows
        self.overrides = overrides or {}
        self.counter = itertools.count(1)
        self.calls = []

    def __call__(self, call, headers, project):
        self.calls.append((call, dict(headers)))
        n = next(self.counter)
        r = self.respond(call, headers, n)
        r["headers"] = {"x-moss-request-id": f"req_{n}", "x-ratelimit-limit-requests": "120",
                        "x-ratelimit-remaining-requests": "119", **r.get("headers", {})}
        fn = self.overrides.get(call.name)
        if fn:
            replaced = fn(call, headers, r)
            if replaced is not None and replaced is not r:
                replaced.setdefault("headers", r["headers"])
                r = replaced
        now = time.perf_counter()
        r.setdefault("start", now)
        r.setdefault("end", now)
        r.setdefault("elapsed_ms", 0.0)
        return r

    @staticmethod
    def json(status, value):
        return {"http_status": status, "response": value, "ttft_ms": None}

    def error(self, status, kind, message, code=None):
        return self.json(status, error_body(kind, message, code))

    def respond(self, call, h, n):
        p = call.payload
        if call.control:
            if h.get("x-project-key") != KEY:
                return self.error(401, "authentication_error", "Invalid project key")
            if p.get("action") == "listIndexes":
                return self.json(200, [{"name": i} for i in sorted(self.indexes)])
            if p.get("action") == "getDocs":
                if p.get("indexName") not in self.indexes:
                    return self.error(404, "invalid_request_error", "Index not found", "index_not_found")
                return self.json(200, [{"id": d["id"], "text": d["text"]} for d in self.rows])
            return self.error(400, "invalid_request_error", "Unknown action")
        if h.get("Authorization") != f"Bearer {PROJECT}:{KEY}":
            return self.error(401, "authentication_error", "Invalid API key", "invalid_api_key")
        if call.wire == "malformed":
            return self.error(400, "invalid_request_error", "Malformed JSON body")
        if call.wire == "oversize":
            return self.error(413, "invalid_request_error", "Request body too large")
        if call.method == "GET":
            return self.error(405, "invalid_request_error", "Method not allowed")
        if h.get("Content-Type") != "application/json":
            return self.error(415, "invalid_request_error", "Unsupported media type")
        for field in ("previous_response_id", "conversation", "max_tool_calls"):
            if field in p:
                return self.error(400, "invalid_request_error", f"Unsupported parameter: {field}",
                                  "unsupported_parameter")
        if "input" not in p:
            return self.error(400, "invalid_request_error", "Missing required parameter: input")
        if not isinstance(p["input"], (str, list)):
            return self.error(400, "invalid_request_error", "Invalid type for input")
        if p.get("instructions") is not None and not isinstance(p["instructions"], str):
            return self.error(400, "invalid_request_error", "Invalid type for instructions")
        if "verbosity" in (p.get("text") or {}):
            return self.error(400, "invalid_request_error", "Invalid parameter: text.verbosity")
        model = p.get("model", FAST)
        model = FAST if model == "moss" else model
        if model == "":
            return self.error(400, "invalid_request_error", "Model must not be empty")
        if model.startswith("gpt-"):
            return self.error(400, "invalid_request_error", "Provider key required", "missing_provider_key")
        if model not in PRICES["models"]:
            return self.error(400, "invalid_request_error", f"Model {model} not found", "model_not_found")
        names = [x for x in h.get("X-Moss-Indexes", "").split(",") if x]
        if len(names) > 32:
            return self.error(400, "invalid_request_error", "At most 32 indexes")
        if any(x not in self.indexes for x in names):
            return self.error(404, "invalid_request_error", "Index not found", "index_not_found")
        instructions = p.get("instructions") or ""
        text = self.answer(p, instructions, names)
        cap = p.get("max_output_tokens")
        incomplete = cap is not None and cap <= 16 and instructions.startswith("Count")
        if incomplete:
            text, out = "1 2 3 4 5 6 7 8", cap
        else:
            out = max(1, len(text) // 4)
        metered = {k: v for k, v in p.items() if k not in ("stream", "stream_options")}
        inp = len(json.dumps(metered)) // 4
        usage = {"input_tokens": inp, "output_tokens": out, "total_tokens": inp + out,
                 "input_tokens_details": {"cached_tokens": 0}, "output_tokens_details": {"reasoning_tokens": 0}}
        resp = {"id": f"resp_{n}", "object": "response", "model": model,
                "status": "incomplete" if incomplete else "completed",
                "incomplete_details": {"reason": "max_output_tokens"} if incomplete else None,
                "output": [{"type": "message", "role": "assistant",
                            "content": [{"type": "output_text", "text": text}]}],
                "usage": usage}
        if p.get("stream"):
            half = len(text) // 2
            events = [{"type": "response.created", "response": {"id": resp["id"], "status": "in_progress"}},
                      {"type": "response.in_progress"},
                      {"type": "response.output_text.delta", "delta": text[:half]},
                      {"type": "response.output_text.delta", "delta": text[half:]},
                      {"type": "response.incomplete" if incomplete else "response.completed", "response": resp}]
            for i, e in enumerate(events):
                e["sequence_number"] = i
            return {"http_status": 200, **sse_result(events)}
        return self.json(200, resp)

    def answer(self, p, instructions, names):
        given = p["input"]
        if names and isinstance(given, str):
            m = re.search(r"warranty code for (.+)\?", given)
            if m:
                found = [d["answer"] for d in self.rows if d["product"] == m.group(1)]
                return found[0] if found else "NOT_FOUND"
        if (p.get("text") or {}).get("format"):
            return '{"code":"A"}'
        if m := re.match(r"Reply with exactly: (\w+)$", instructions):
            return m.group(1)
        if m := re.match(r"Reply with only (\S+)\.$", instructions):
            return m.group(1)
        if instructions == "Answer from this conversation.":
            if isinstance(given, list) and any("KIWI-5521" in str(x.get("content")) for x in given):
                return "KIWI-5521"
            return "NOT_FOUND"
        if instructions.startswith("Count"):
            return " ".join(map(str, range(1, 201)))
        return "PONG"


def text_response(r, text):
    r["response"]["output"][0]["content"][0]["text"] = text


def make_args(tmp, *argv):
    from test_inference import parser
    return parser().parse_args(["--results-dir", str(tmp), "--requests-per-second", "1000000", *argv])


def make_session(tmp, gateway, suite, *argv):
    s = Session(make_args(tmp, *argv), "fake-run", Ledger(tmp, 0), send=gateway)
    s.key, s.project = KEY, PROJECT
    s.redact = Redactor(KEY, PROJECT, BAD_KEY)
    s.suite = suite
    now = [0.0]   # virtual clock: a missing Retry-After defers 60 s without real sleeping
    s.pacer = Pacer(1e6, lambda: now[0], lambda sec: now.__setitem__(0, now[0] + sec))
    if suite == "probe":
        s.caps = {"model": FAST, "run_id": "fake-run", "features": {}}
    return s


class TempDirTest(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.tmp = Path(directory.name)
        quiet = contextlib.redirect_stdout(io.StringIO())
        quiet.__enter__()
        self.addCleanup(quiet.__exit__, None, None, None)

    def suite(self, build, suite, overrides=None, gateway=None, *argv):
        gateway = gateway or FakeGateway(overrides=overrides)
        s = make_session(self.tmp, gateway, suite, *argv)
        results = {c.id: s.run_case(c) for c in build(s.args)}
        return s, results

    def assertStatus(self, results, expected):
        self.assertEqual({k: results[k]["status"] for k in expected}, expected,
                         {k: results[k]["notes"] for k in expected})

    def assertNoSecrets(self):
        for path in self.tmp.rglob("*.json"):
            raw = path.read_text(encoding="utf-8")
            for secret in (KEY, PROJECT, BAD_KEY):
                self.assertNotIn(secret, raw, path)


class ConformingGatewayTests(TempDirTest):
    """A gateway that follows the documented contract must not trip any case."""

    def test_contract_suite_passes(self):
        s, results = self.suite(contract, "contract")
        expected = {f"c{i:02d}": "PASS" for i in range(1, 14)}
        expected.update(c07="WARN", c13="WARN")   # both always record observations
        self.assertStatus(results, expected)
        self.assertIn("get_method HTTP 405", " ".join(results["c07"]["notes"]))
        self.assertEqual(s.error_keys, {"error"})
        self.assertTrue(all(r["pass_rate"] == 1.0 for k, r in results.items() if k not in ("c07", "c13")))
        self.assertEqual(len(list((self.tmp / "fake-run" / "contract").glob("c*.json"))), 13)
        self.assertNoSecrets()

    def test_probe_suite_passes_and_records_capabilities(self):
        s, results = self.suite(probe, "probe")
        self.assertStatus(results, {f"p{i:02d}": "PASS" for i in range(9)})
        finalize_probe(s, list(results.values()))
        f = s.caps["features"]
        self.assertEqual({k: v["state"] for k, v in f.items()}, {
            "index_management": "supported", "cache_off": "supported", "temperature": "supported",
            "json_object": "supported", "json_schema": "supported", "previous_response_id": "unsupported",
            "sse": "supported", "usage": "supported", "rate_limit_headers": "observed",
            "incomplete": "supported", "multiple_indexes": "supported"})
        self.assertIn("usage.input_tokens_details.cached_tokens", f["usage"]["fields"])
        self.assertEqual(f["rate_limit_headers"]["headers"]["x-ratelimit-limit-requests"], "120")
        cache_calls = [h for c, h in s.send.calls if c.name == "cache_off"]
        self.assertEqual([h.get("X-Moss-Cache") for h in cache_calls], ["off", "off"])

    def test_legacy_suite_passes(self):
        s, results = self.suite(legacy, "legacy")
        self.assertStatus(results, {k: "PASS" for k in ("basic", "stream", "missing_input", "invalid_input_type",
                                                         "unknown_model", "grounded", "grounded_unknown")})
        grounded = [h for c, h in s.send.calls if c.name == "grounded"]
        self.assertTrue(grounded and all(h["X-Moss-Indexes"] == "qa-main" and "X-Moss-Retrieve" not in h
                                         for h in grounded))
        self.assertNoSecrets()


class ContractMutationTests(TempDirTest):
    """Each contract case must catch the defect named in its criterion."""

    def check(self, overrides, expected):
        _, results = self.suite(contract, "contract", overrides)
        self.assertStatus(results, expected)
        return results

    def test_c01_basic_defects(self):
        def wrong_model(c, h, r):
            r["response"]["model"] = "moss/other"
        def bad_sum(c, h, r):
            r["response"]["usage"]["total_tokens"] += 1
        def chatty(c, h, r):
            text_response(r, "PONG! Happy to help.")
        def no_rid(c, h, r):
            r["headers"].pop("x-moss-request-id")
        for fn in (wrong_model, bad_sum, chatty, no_rid):
            self.check({"basic_schema": fn}, {"c01": "FAIL"})

    def test_c01_flaky_when_one_repeat_fails(self):
        seen = itertools.count()
        def second_bad(c, h, r):
            if next(seen) == 1:
                text_response(r, "pong pong")
        results = self.check({"basic_schema": second_bad}, {"c01": "FLAKY"})
        self.assertAlmostEqual(results["c01"]["pass_rate"], 2 / 3)

    def test_c02_duplicate_ids(self):
        self.check({"id_3": lambda c, h, r: r["response"].update(id="resp_dup"),
                    "id_4": lambda c, h, r: r["response"].update(id="resp_dup")}, {"c02": "FAIL"})

    def test_c03_flat_metering(self):
        def flat(c, h, r):
            r["response"]["usage"].update(input_tokens=10, total_tokens=10 + r["response"]["usage"]["output_tokens"])
        self.check({"filler_20": flat, "filler_400": flat}, {"c03": "FAIL"})

    def test_c04_cap_not_reported(self):
        def completed(c, h, r):
            r["response"].update(status="completed", incomplete_details=None)
        def overrun(c, h, r):
            u = r["response"]["usage"]
            u.update(output_tokens=17, total_tokens=u["input_tokens"] + 17)
        self.check({"output_cap": completed}, {"c04": "FAIL"})
        self.check({"output_cap": overrun}, {"c04": "FAIL"})

    def test_c05_stream_defects(self):
        def mutate(transform):
            def fn(c, h, r):
                events = transform([dict(e) for e in r["events"]])
                return {**r, **sse_result(events)}
            return fn
        cases = {
            "no_created": lambda ev: ev[1:],
            "after_terminal": lambda ev: [*ev, {"type": "response.output_text.delta", "delta": "x",
                                                "sequence_number": 99}],
            "two_terminals": lambda ev: [*ev, {**ev[-1], "sequence_number": 98}],
            "out_of_order": lambda ev: [ev[0], ev[2], ev[1], *ev[3:]],
            "no_delta": lambda ev: [e for e in ev if e["type"] != "response.output_text.delta"],
        }
        for name, transform in cases.items():
            with self.subTest(name):
                self.check({"stream_events": mutate(transform)}, {"c05": "FAIL"})
        bad_json = lambda c, h, r: {**r, "sse_errors": ["line 3: Expecting value"]}
        self.check({"stream_events": bad_json}, {"c05": "FAIL"})

    def test_c06_parity(self):
        def other_text(c, h, r):
            text_response(r, "PING")
        def cache_only(c, h, r):
            r["response"]["usage"]["input_tokens_details"]["cached_tokens"] = 5
        def totals(c, h, r):
            u = r["response"]["usage"]
            u.update(output_tokens=u["output_tokens"] + 1, total_tokens=u["total_tokens"] + 1)
        self.check({"ordinary": other_text}, {"c06": "FAIL"})
        self.check({"ordinary": totals}, {"c06": "FAIL"})
        results = self.check({"ordinary": cache_only}, {"c06": "WARN"})
        self.assertIn("cache or detail accounting differs", results["c06"]["notes"][0])

    def test_c06_reasoning_models(self):
        """2026-11-27: reasoning-token variance is noted; differing input metering still fails."""
        def more_reasoning(c, h, r):
            u = r["response"]["usage"]
            u["output_tokens_details"]["reasoning_tokens"] = 7
            u.update(output_tokens=u["output_tokens"] + 7, total_tokens=u["total_tokens"] + 7)
        results = self.check({"ordinary": more_reasoning}, {"c06": "WARN"})
        self.assertIn("reasoning tokens", results["c06"]["notes"][0])
        def metered_14_more(c, h, r):   # identical MiniMax prompt metered 202 vs 216
            u = r["response"]["usage"]
            u.update(input_tokens=u["input_tokens"] + 14, total_tokens=u["total_tokens"] + 14)
        results = self.check({"ordinary": metered_14_more}, {"c06": "FAIL"})
        self.assertIn("Input tokens differ", results["c06"]["notes"][0])

    def test_reasoning_model_caps(self):
        self.assertEqual(prompt("x").payload["max_output_tokens"], 64)
        self.assertEqual(prompt("x", "google/gemini-3.8-flash").payload["max_output_tokens"], 256)
        self.assertEqual(prompt("x", "google/gemini-3.8-flash", cap=16).payload["max_output_tokens"], 16)
        self.assertIsNone(prompt("null_cap", cap=None).payload["max_output_tokens"])
        for c in contract(make_args(self.tmp, "--model", "minimax/minimax-m3.1-flash")):
            for call in c.calls:
                call.bounds()   # every planned call stays within the admission ceiling

    def test_c07_validation_defects(self):
        accepted = lambda c, h, r: FakeGateway.json(200, {"id": "resp_x", "object": "response"})
        self.check({"missing_input": accepted}, {"c07": "FAIL"})
        self.check({"wrong_media": lambda c, h, r: FakeGateway.json(502, "Bad gateway")}, {"c07": "FAIL"})
        self.check({"unknown_model": lambda c, h, r: r["response"]["error"].update(code="not_found")},
                   {"c07": "FAIL"})
        self.check({"six_mib": lambda c, h, r: r["response"].update(request_id="r1")}, {"c07": "FAIL"})
        self.check({"near_miss": lambda c, h, r: r["response"]["error"].update(message="  ")}, {"c07": "FAIL"})
        echo = lambda c, h, r: r["response"]["error"].update(message=f"bad {BAD_KEY}")
        results = self.check({"wrong_key": echo}, {"c07": "FAIL"})
        self.assertIn("Credential echoed", " ".join(results["c07"]["notes"]))
        self.assertNoSecrets()
        self.check({"missing_input": lambda c, h, r: r["headers"].update({"x-moss-request-id": "req_1"})},
                   {"c07": "FAIL"})

    def test_live_observations_2026_11_27(self):
        """Replays of the first live run: none of these may be reported as a gateway FAIL or harness ERROR."""
        greet = lambda c, h, r: {**FakeGateway.json(200, {
            "id": "resp_g", "object": "response", "model": FAST, "status": "completed", "incomplete_details": None,
            "output": [{"type": "message", "content": [{"type": "output_text", "text": "Hello! How can I help?"}]}],
            "usage": {"input_tokens": 126, "output_tokens": 10, "total_tokens": 136}})}
        def greet_stream(c, h, r):
            resp = greet(c, h, r)["response"]
            return {"http_status": 200, **sse_result([
                {"type": "response.created", "sequence_number": 0},
                {"type": "response.output_text.delta", "delta": "Hello!", "sequence_number": 1},
                {"type": "response.completed", "sequence_number": 2, "response": resp}])}
        reset = lambda c, h, r: {"http_status": None, "headers": {}, "response": None,
                                 "transport_error": "SSLError: [SYS] unknown error",
                                 "no_response_connection_error": False}
        bare_404 = lambda c, h, r: {"http_status": 404, "headers": {}, "response": "Not Found"}
        foreign = lambda c, h, r: FakeGateway().error(
            403, "permission_error", "X-Moss-Indexes names an index outside this project", "permission_error")
        results = self.check({"output_cap": greet, "stream_incomplete": greet_stream, "six_mib": reset,
                              "get_method": bare_404, "33_distinct_indexes": foreign},
                             {"c04": "WARN", "c12": "WARN", "c07": "WARN"})
        self.assertIn("Inconclusive", results["c04"]["notes"][0])
        notes = " ".join(results["c07"]["notes"])
        self.assertIn("six_mib no HTTP response", notes)
        self.assertIn("get_method HTTP 404 without request id", notes)
        _, results = self.suite(contract, "contract", {"six_mib": reset})
        names = [a["name"] for r in json.loads((self.tmp / "fake-run" / "contract" / "c07.json")
                                               .read_text())["runs"] for a in r["attempts"]]
        self.assertEqual(names[-2:], ["missing_key", "wrong_key"])

    def test_c08_auth(self):
        forbidden = lambda c, h, r: FakeGateway().error(403, "permission_error", "Forbidden")
        self.check({"garbage": forbidden}, {"c08": "FAIL"})
        self.check({"trailing_space": forbidden}, {"c08": "PASS"})
        ok = lambda c, h, r: FakeGateway.json(200, {"id": "resp_x", "object": "response"})
        results = self.check({"trailing_space": ok}, {"c08": "WARN"})
        self.assertIn("not attributed", results["c08"]["notes"][0])
        self.check({"missing": lambda c, h, r: r["response"].update(hint="x")}, {"c08": "FAIL"})

    def test_c09_statefulness(self):
        ok = lambda c, h, r: FakeGateway.json(200, {"id": "resp_x", "object": "response"})
        self.check({"previous_response_id": ok}, {"c09": "FAIL"})
        self.check({"conversation": lambda c, h, r: r["response"]["error"].update(message="Unsupported")},
                   {"c09": "FAIL"})
        self.check({"replayed": lambda c, h, r: text_response(r, "NOT_FOUND")}, {"c09": "FAIL"})
        self.check({"fresh": lambda c, h, r: text_response(r, "KIWI-5521")}, {"c09": "FAIL"})

    def test_c10_isolation(self):
        self.check({"parallel_0": lambda c, h, r: text_response(r, "PEACH-2972")}, {"c10": "FAIL"})
        throttle = lambda c, h, r: {**FakeGateway().error(429, "requests", "Slow down", "rate_limit_exceeded"),
                                    "headers": {**r["headers"], "retry-after": "0"}}
        self.check({"parallel_1": throttle}, {"c10": "PASS"})
        no_retry_after = lambda c, h, r: {**throttle(c, h, r), "headers": dict(r["headers"])}
        self.check({"parallel_1": no_retry_after}, {"c10": "FAIL"})
        both = {"parallel_0": throttle, "parallel_1": throttle}
        self.check(both, {"c10": "FAIL"})
        dropped = lambda c, h, r: {"http_status": None, "headers": {}, "response": None,
                                   "transport_error": "timeout", "no_response_connection_error": False}
        self.check({"parallel_0": dropped}, {"c10": "FAIL"})

    def test_c11_field_handling(self):
        ok = lambda c, h, r: FakeGateway.json(200, {"id": "resp_x", "object": "response", "model": FAST})
        self.check({"unknown_field": ok}, {"c11": "FAIL"})
        self.check({"verbosity": ok}, {"c11": "FAIL"})
        self.check({"alias": lambda c, h, r: r["response"].update(model="moss")}, {"c11": "FAIL"})
        self.check({"store": lambda c, h, r: FakeGateway().error(400, "invalid_request_error", "no")},
                   {"c11": "FAIL"})

    def test_c12_truncated_stream(self):
        def completes(c, h, r):
            events = [dict(e) for e in r["events"]]
            events[-1]["type"] = "response.completed"
            return {**r, **sse_result(events)}
        self.check({"stream_incomplete": completes}, {"c12": "FAIL"})

    def test_c13_records_inconclusive(self):
        results = self.check({"reply_cache_observation": lambda c, h, r: FakeGateway.json(400, {})},
                             {"c13": "WARN"})
        self.assertIn("inconclusive", results["c13"]["notes"][0])


class ProbeAndLegacyMutationTests(TempDirTest):
    def test_probe_unsupported_and_undetermined(self):
        unsupported = lambda c, h, r: FakeGateway().error(400, "invalid_request_error",
                                                          "Unsupported header X-Moss-Cache", "unsupported_parameter")
        s, results = self.suite(probe, "probe", {"cache_off": unsupported})
        self.assertStatus(results, {"p01": "WARN"})
        self.assertEqual(s.caps["features"]["cache_off"]["state"], "unsupported")

        def zero(c, h, r):
            u = r["response"]["usage"]
            u.update(input_tokens=0, total_tokens=u["output_tokens"])
        s, results = self.suite(probe, "probe", {"cache_off": zero})
        self.assertStatus(results, {"p01": "WARN"})
        self.assertEqual(s.caps["features"]["cache_off"]["state"], "undetermined")

        flip = itertools.count()
        s, results = self.suite(probe, "probe", {"cache_off": lambda c, h, r: unsupported(c, h, r)
                                                 if next(flip) else None})
        self.assertStatus(results, {"p01": "FAIL"})

    def test_probe_field_defects(self):
        ok = lambda c, h, r: FakeGateway.json(200, {"id": "x", "object": "response", "usage": {
            "input_tokens": 1, "output_tokens": 1, "total_tokens": 2}})
        _, results = self.suite(probe, "probe", {"previous_response_id": ok})
        self.assertStatus(results, {"p05": "FAIL"})
        unsupported = lambda c, h, r: FakeGateway().error(400, "invalid_request_error",
                                                          "Unsupported parameter: text.format", "unsupported_parameter")
        s, results = self.suite(probe, "probe", {"json_object": unsupported})
        self.assertStatus(results, {"p03": "WARN", "p04": "PASS"})
        self.assertEqual(s.caps["features"]["json_object"]["state"], "unsupported")
        server = lambda c, h, r: FakeGateway.json(500, "oops")
        s, results = self.suite(probe, "probe", {"temperature": server})
        self.assertStatus(results, {"p02": "FAIL"})
        self.assertEqual(s.caps["features"]["temperature"]["state"], "undetermined")
        quota = lambda c, h, r: FakeGateway().error(402, "billing_error", "Payment required")
        _, results = self.suite(probe, "probe", {"json_schema": quota})
        self.assertStatus(results, {"p04": "ERROR"})

    def test_probe_incomplete_details_null_is_fail_not_crash(self):
        _, results = self.suite(probe, "probe", {"incomplete": lambda c, h, r: r["response"].update(
            incomplete_details=None)})
        self.assertStatus(results, {"p07": "FAIL"})

    def test_probe_missing_indexes(self):
        s, results = self.suite(probe, "probe", gateway=FakeGateway(indexes=("qa-main",)))
        self.assertStatus(results, {"p08": "SKIP"})
        finalize_probe(s, list(results.values()))
        self.assertEqual(s.caps["features"]["multiple_indexes"]["state"], "untested")
        bad = lambda c, h, r: FakeGateway.json(200, {"indexes": []})
        s, results = self.suite(probe, "probe", {"inventory": bad})
        self.assertStatus(results, {"p00": "FAIL", "p08": "ERROR"})

    def test_finalize_probe_without_results(self):
        s = make_session(self.tmp, FakeGateway(), "probe")
        finalize_probe(s, [])
        self.assertEqual({v["state"] for v in s.caps["features"].values()}, {"untested"})
        self.assertEqual(len(s.caps["features"]), 11)

    def test_legacy_defects(self):
        _, results = self.suite(legacy, "legacy", {"stream": lambda c, h, r: {**r, **sse_result([
            {**e, "delta": e["delta"].capitalize()} if e.get("delta") else e for e in r["events"]])}})
        self.assertStatus(results, {"stream": "FAIL"})
        _, results = self.suite(legacy, "legacy", {"grounded": lambda c, h, r: text_response(r, ROWS[1]["answer"]),
                                                   "grounded_unknown": lambda c, h, r: text_response(
                                                       r, "I don't know")})
        self.assertStatus(results, {"grounded": "FAIL", "grounded_unknown": "FAIL"})
        _, results = self.suite(legacy, "legacy", {"unknown_model": lambda c, h, r: FakeGateway.json(
            200, {"id": "resp", "object": "response"})})
        self.assertStatus(results, {"unknown_model": "FAIL"})

    def test_legacy_fixture_verification(self):
        _, results = self.suite(legacy, "legacy", gateway=FakeGateway(indexes=("qa-alt",)))
        self.assertStatus(results, {"grounded": "SKIP", "grounded_unknown": "SKIP"})
        self.assertEqual(results["grounded"]["notes"], ["QA index is absent"])
        _, results = self.suite(legacy, "legacy", gateway=FakeGateway(rows=ROWS[:-1]))
        self.assertStatus(results, {"grounded": "SKIP"})
        self.assertIn("differ", results["grounded"]["notes"][0])
        _, results = self.suite(legacy, "legacy", {"verify_fixture": lambda c, h, r: FakeGateway.json(500, "")})
        self.assertStatus(results, {"grounded": "ERROR"})


class SessionTests(TempDirTest):
    def setUp(self):
        super().setUp()
        self.gateway = FakeGateway()
        self.s = make_session(self.tmp, self.gateway, "contract")
        now = [0.0]
        self.clock = now
        self.s.pacer = Pacer(1e6, lambda: now[0], lambda sec: now.__setitem__(0, now[0] + sec))

    def test_headers(self):
        h = self.s.headers(prompt("x"))
        self.assertEqual((h["X-Moss-Retrieve"], h["X-Moss-System-Prompt"], h["Authorization"]),
                         ("off", "off", f"Bearer {PROJECT}:{KEY}"))
        self.assertNotIn("X-Moss-Cache", h)
        grounded = prompt("g")
        grounded.headers["X-Moss-Indexes"] = "qa-main"
        self.assertNotIn("X-Moss-Retrieve", self.s.headers(grounded))
        for auth, expected in (("missing", None), ("wrong", f"Bearer {PROJECT}:{BAD_KEY}"),
                               ("space", f"Bearer {PROJECT}:{KEY} ")):
            c = prompt("a")
            c.auth = auth
            self.assertEqual(self.s.headers(c).get("Authorization"), expected)
        control = self.s.headers(Call("ctl", {"action": "listIndexes"}, control=True))
        self.assertEqual(control, {"Content-Type": "application/json", "x-project-key": KEY,
                                   "x-service-version": "v1"})
        self.s.caps = {"model": FAST, "features": {"cache_off": {"state": "supported"},
                                                   "temperature": {"state": "supported"}}}
        self.assertEqual(self.s.headers(prompt("x"))["X-Moss-Cache"], "off")
        omit = prompt("x")
        omit.cache = "omit"
        self.assertNotIn("X-Moss-Cache", self.s.headers(omit))
        self.s.caps["model"] = "other"
        self.assertNotIn("X-Moss-Cache", self.s.headers(prompt("x")))

    def test_temperature_injection(self):
        self.s.caps = {"model": FAST, "features": {"temperature": {"state": "supported"}}}
        case = Case("t", "t", [], lambda rs, s: None)
        self.s.dispatch(case, prompt("t"), [])
        self.s.dispatch(case, prompt("v", model="z-ai/glm-5.3"), [])
        self.s.suite = "probe"
        self.s.dispatch(case, prompt("p"), [])
        sent = {c.name: c.payload for c, _ in self.gateway.calls}
        self.assertEqual(sent["t"]["temperature"], 0)
        self.assertNotIn("temperature", sent["v"])
        self.assertNotIn("temperature", sent["p"])

    def test_dispatch_costing(self):
        case = Case("x", "x", [], lambda rs, s: None)
        ok = self.s.dispatch(case, prompt("ok"), [])
        self.assertAlmostEqual(ok["computed_cost_usd"], cost(FAST, ok["usage"]))
        self.assertTrue(ok["request_id_ok"])
        self.gateway.overrides["bad"] = lambda c, h, r: FakeGateway().error(400, "invalid_request_error", "no")
        self.assertEqual(self.s.dispatch(case, prompt("bad"), [])["computed_cost_usd"], 0.0)
        def hit(c, h, r):
            u = r["response"]["usage"]
            u.update(input_tokens=0, total_tokens=u["output_tokens"])
        self.gateway.overrides["hit"] = hit
        g = prompt("hit")
        g.headers["X-Moss-Indexes"] = "qa-main"
        r = self.s.dispatch(case, g, [])
        self.assertEqual((r["reply_cache_hit"], r["retrievals"], r["computed_cost_usd"]), (True, 0, 0.0))
        self.gateway.overrides["down"] = lambda c, h, r: FakeGateway.json(503, "")
        g.name = "down"
        r = self.s.dispatch(case, g, [])
        self.assertEqual((r["retrievals"], r["retrieval_cost_usd"], r["computed_cost_usd"]), (None, None, None))
        entry = self.s.ledger.data["attempts"][-1]
        self.assertEqual((entry["state"], entry["platform_operation"]), ("unknown", "retrieval"))
        self.assertGreater(entry["budget_usd"], 0)   # unknown cost keeps its reservation

    def test_dispatch_guards(self):
        case = Case("x", "x", [], lambda rs, s: None)
        self.gateway.overrides["denied"] = lambda c, h, r: FakeGateway().error(401, "authentication_error", "no")
        with self.assertRaisesRegex(RunError, "credentials rejected"):
            self.s.dispatch(case, prompt("denied"), [])
        with self.assertRaisesRegex(RunError, "inventory"):
            self.s.dispatch(case, prompt("multiple_indexes"), [])
        self.s.inventory = {"qa-main"}
        with self.assertRaises(Skip):
            self.s.dispatch(case, prompt("multiple_indexes"), [])
        self.s.last_end = time.perf_counter() + 1000
        with self.assertRaisesRegex(RunError, "overlapped"):
            self.s.dispatch(case, prompt("ok"), [])
        self.s.last_end = 0
        self.s.args.max_cost_usd = 1e-9
        with self.assertRaisesRegex(RunError, "Insufficient reserved credit"):
            self.s.dispatch(case, prompt("ok"), [])

    def test_missing_retry_after_defers_one_minute(self):
        case = Case("x", "x", [], lambda rs, s: None)
        first = itertools.count()
        self.gateway.overrides["slow"] = lambda c, h, r: (
            FakeGateway().error(429, "tokens", "wait", "rate_limit_exceeded") if next(first) == 0 else None)
        attempts = []
        self.s.dispatch(case, prompt("slow"), attempts)
        self.assertEqual([a["attempt_reason"] for a in attempts], ["initial", "pacing_retry"])
        self.assertEqual(attempts[0]["pacing_wait_seconds"], 60)
        self.assertGreaterEqual(self.clock[0], 60)

    def test_run_case_aggregation(self):
        runs = itertools.count()
        def sometimes(rs, s):
            if next(runs) == 1:
                raise CheckFailed("second run differs")
        self.s.args.repeat = 3
        r = self.s.run_case(Case("f", "flaky", [prompt("a")], sometimes, repeated=True))
        self.assertEqual((r["status"], r["pass_rate"]), ("FLAKY", 2 / 3))
        r = self.s.run_case(Case("e", "error", [prompt("a")], lambda rs, s: 1 / 0, repeated=True))
        self.assertEqual(r["status"], "ERROR")
        self.assertIn("ZeroDivisionError", r["notes"][0])
        self.assertEqual(len(json.loads((self.tmp / "fake-run" / "contract" / "e.json").read_text())["runs"]), 1)
        def skip(rs, s):
            raise Skip("absent")
        self.assertEqual(self.s.run_case(Case("s", "s", [prompt("a")], skip, repeated=True))["status"], "SKIP")
        self.assertEqual(self.s.run_case(Case("w", "w", [prompt("a")], lambda rs, s: "note"))["status"], "WARN")
        self.gateway.overrides["echo"] = lambda c, h, r: text_response(r, f"your key is {KEY}")
        r = self.s.run_case(Case("x", "x", [prompt("echo")], lambda rs, s: None))
        self.assertEqual(r["status"], "FAIL")
        self.assertNoSecrets()

    def test_credit_exhaustion_aborts(self):
        self.gateway.overrides["broke"] = lambda c, h, r: FakeGateway().error(
            429, "requests", "Out of credit", "usage_limit_exceeded")
        r = self.s.run_case(Case("b", "b", [prompt("broke"), prompt("next")], lambda rs, s: None))
        self.assertEqual(r["status"], "ERROR")
        self.assertTrue(self.s.abort.is_set())
        self.assertEqual([c.name for c, _ in self.gateway.calls], ["broke"])

    def test_report(self):
        summaries = {"contract": [self.s.run_case(Case("a|b", "c", [prompt("a")], lambda rs, s: "x|y"))]}
        report(self.s, summaries, ["limit one"], time.perf_counter())
        md = (self.tmp / "fake-run" / "summary.md").read_text()
        self.assertIn("| a|b | WARN | 0% | x\\|y |", md)
        self.assertIn("- limit one", md)
        data = json.loads((self.tmp / "fake-run" / "summary.json").read_text())
        self.assertEqual(data["suites"]["contract"]["counts"], {"WARN": 1})
        costs = json.loads((self.tmp / "fake-run" / "cost_report.json").read_text())
        self.assertEqual(costs["total"]["attempts"], 1)
        self.assertGreater(costs["models"][FAST]["known_cost_usd"], 0)


class CoreAndAccountTests(TempDirTest):
    def test_call_bounds(self):
        with self.assertRaisesRegex(ValueError, "4,500"):
            prompt("big", text="x" * 5000).bounds()
        for cap in (None, 0, 257, True, 16.0):
            with self.subTest(cap=cap), self.assertRaises(ValueError):
                prompt("x", cap=cap).bounds()
        prompt("null_cap", cap=None).bounds()
        with self.assertRaises(ValueError):
            prompt("null_cap", "z-ai/glm-5.3", cap=None).bounds()
        g = prompt("g")
        g.headers["X-Moss-Indexes"] = "qa-main"
        self.assertEqual(g.bounds(), (262144, 64))
        self.assertAlmostEqual(g.estimate(), (262144 * .25 + 64 * 1.75) / 1e6 + .0005)
        self.assertEqual(Call("c", {}, control=True).estimate(), 0)
        vendor = prompt("v", "z-ai/glm-5.3")
        rates = PRICES["models"]["z-ai/glm-5.3"]
        self.assertAlmostEqual(vendor.admission_rates()[0], max(rates["input"], .084) * 1.25)

    def test_usage_and_cost_validation(self):
        good = {"input_tokens": 3, "output_tokens": 2, "total_tokens": 5}
        self.assertTrue(usage_ok(good))
        for bad in (None, [], {**good, "total_tokens": 6}, {**good, "input_tokens": True},
                    {**good, "output_tokens": -1, "total_tokens": 2}, {"input_tokens": 3}):
            self.assertFalse(usage_ok(bad), bad)
        self.assertIsNone(cost(FAST, {**good, "input_tokens_details": {"cached_tokens": 4}}))
        self.assertIsNone(cost(FAST, {**good, "input_tokens_details": {"cached_tokens": "1"}}))
        self.assertIsNone(cost(FAST, {**good, "input_tokens_details": "x"}))
        self.assertAlmostEqual(cost(FAST, {**good, "input_tokens_details": None}), (3 * .25 + 2 * 1.75) / 1e6)

    def test_response_helpers(self):
        r = {"name": "x", "http_status": 200, "response": {"output": [
            {"type": "reasoning"}, {"type": "message", "content": [
                {"type": "output_text", "text": "PO"}, {"type": "refusal", "text": "no"},
                {"type": "output_text", "text": "NG"}]}]}}
        self.assertEqual(output_text(r), "PONG")
        self.assertEqual(output_text({"response": "not json"}), "")
        e = {"name": "e", "http_status": 400, "response": error_body("invalid_request_error", "bad input")}
        check_error(e, 400, "invalid_request_error", field="input")
        for args in ((401,), (400, "authentication_error"), (400, None, "code"), (400, None, None, "model")):
            with self.assertRaises(CheckFailed):
                check_error(e, *args)
        with self.assertRaises(CheckFailed):
            check_error({**e, "credential_echo": True}, 400)

    def test_redaction_forms(self):
        redact = Redactor("s3cret value")
        text = redact("a s3cret+value b s3cret%20value Bearer abc.def x-project-key: k123 'password'='pw'")
        for leak in ("s3cret", "abc.def", "k123", "pw'"):
            self.assertNotIn(leak, text)
        self.assertEqual(redact({"nested": [{"Cookie": "c"}, 5, None]}), {"nested": [{"Cookie": "[REDACTED]"}, 5, None]})
        self.assertEqual(redact({"s3cret value": 1}), {"[REDACTED]": 1})
        usage = {"input_tokens": 1, "cached_tokens": 0, "x-ratelimit-remaining-tokens": "9"}
        self.assertEqual(redact(usage), usage)   # token counters are not credentials

    def test_ledger(self):
        ledger = Ledger(self.tmp, 0)
        call = prompt("x")
        with self.assertRaisesRegex(RunError, "Insufficient"):
            ledger.reserve("r", "s", "c", call, "initial", ceiling=1e-9)
        self.assertEqual(ledger.data["attempts"], [])
        entry = ledger.reserve("r", "s", "c", call, "initial")
        self.assertEqual(Ledger(self.tmp, 0).data["attempts"][0]["state"], "pending")   # crash-safe
        ledger.cancel(entry)
        self.assertEqual((entry["state"], ledger.spent), ("not_sent", 0))
        vendor = prompt("v", "z-ai/glm-5.3")
        entry = ledger.reserve("r", "s", "c", vendor, "initial")
        usage = {"input_tokens": 1000, "output_tokens": 0, "total_tokens": 1000}
        ledger.settle(entry, {"computed_cost_usd": 0.001, "http_status": 200, "retrievals": 0,
                              "retrieval_cost_usd": 0, "usage": usage})
        margin = 1000 * PRICES["models"]["z-ai/glm-5.3"]["input"] * .25 / 1e6
        self.assertAlmostEqual(entry["budget_usd"], 0.001 + margin)
        self.assertAlmostEqual(Ledger(self.tmp, 0).spent, 0.001 + margin)
        self.assertAlmostEqual(Ledger(self.tmp, 0.0001).spent, 0.001 + margin)   # floor never lowers spend
        (self.tmp / "ledger.json").write_text(json.dumps({"version": 2, "opening_usd": 0, "attempts": []}))
        with self.assertRaisesRegex(RunError, "version"):
            Ledger(self.tmp, 0)

    def test_guard_edges(self):
        guard(1.0, 0, 1.0, False)           # exactly at the cap is admitted
        guard(1.5, 8.5, 3, True)            # override allows a cap above $2
        for args in ((float("nan"), 0, 1, False), (0.1, -1, 1, False), (0.1, 9.95, 1, False)):
            with self.assertRaises(RunError):
                guard(*args)

    def test_exclusive_run(self):
        with exclusive_run(self.tmp):
            with self.assertRaisesRegex(RunError, "Another run"):
                with exclusive_run(self.tmp):
                    pass
        with exclusive_run(self.tmp):
            pass


class TransportTests(unittest.TestCase):
    def test_archived_gateway_stream(self):
        """The real Nov 25 SSE capture must parse and pass the stream contract."""
        raw = json.loads(ARCHIVED_STREAM.read_text(encoding="utf-8-sig"))["response_sse"]
        r = {"http_status": 200, **parse_sse([l.encode() for l in raw.splitlines()], time.perf_counter())}
        from .core import stream_check
        stream_check(r)
        self.assertEqual((r["delta_text"], r["sse_errors"], len(r["events"])), ("hello", [], 9))
        self.assertTrue(usage_ok(r["response"]["usage"]))
        self.assertIsNotNone(r["ttft_ms"])

    def test_parse_errors(self):
        lines = [b"data: {bad", b'data: {"type": "response.output_text.delta", "delta": 5}',
                 b'data: ["list"]', b'data: {"type": "response.output_text.delta", "delta": ""}', b": ping"]
        r = parse_sse(lines, time.perf_counter())
        self.assertEqual(len(r["sse_errors"]), 3)
        self.assertIsNone(r["ttft_ms"])
        self.assertEqual(r["response_sse"].count("\n"), 4)

    def test_retry_after(self):
        self.assertEqual(retry_after({"retry-after": "5"}), 5)
        self.assertEqual(retry_after({"retry-after": "-3"}), 0)
        self.assertIsNone(retry_after({}))
        self.assertIsNone(retry_after({"retry-after": "soon"}))
        self.assertIsNone(retry_after({"retry-after": "inf"}))
        future = time.strftime("%a, %d %b %Y %H:%M:%S GMT", time.gmtime(time.time() + 120))
        self.assertTrue(100 < retry_after({"retry-after": future}) <= 120)

    def test_wire_body(self):
        call = prompt("x")
        self.assertEqual(json.loads(wire_body(call, "p")), call.payload)
        call.wire = "malformed"
        self.assertEqual(wire_body(call, "p"), b'{"input":')
        call.wire = "oversize"
        data = wire_body(call, "p")
        self.assertGreater(len(data), 6 * 1024 * 1024)
        self.assertEqual(json.loads(data), call.payload)
        get = prompt("g")
        get.method = "GET"
        self.assertIsNone(wire_body(get, "p"))
        self.assertEqual(json.loads(wire_body(Call("c", {"action": "a"}, control=True), "p9"))["projectId"], "p9")

    def conn(self, status=200, lines=None, body=b"", headers=()):
        conn = MagicMock()
        response = conn.getresponse.return_value
        response.status = status
        response.getheaders.return_value = list(headers)
        response.__iter__.return_value = iter(lines or [])
        response.read.return_value = body
        return conn

    def test_exchange_paths(self):
        events = [{"type": "response.created", "sequence_number": 0},
                  {"type": "response.output_text.delta", "delta": "hi", "sequence_number": 1},
                  {"type": "response.completed", "sequence_number": 2, "response": {"usage": {}}}]
        conn = self.conn(lines=[("data: " + json.dumps(e) + "\n").encode() for e in events],
                         headers=[("X-Moss-Request-Id", "r1")])
        r = exchange(prompt("s", stream=True), {}, "", connection=lambda *a, **k: conn)
        self.assertEqual((r["delta_text"], r["headers"]["x-moss-request-id"]), ("hi", "r1"))
        self.assertIn("connection_ms", r)
        r = exchange(prompt("t"), {}, "", connection=lambda *a, **k: self.conn(502, body=b"<html>bad"))
        self.assertEqual((r["http_status"], r["response"]), (502, "<html>bad"))
        failing = self.conn()
        failing.connect.side_effect = ConnectionRefusedError("refused")
        r = exchange(prompt("t"), {}, "", connection=lambda *a, **k: failing)
        self.assertTrue(r["no_response_connection_error"])
        failing.close.assert_called_once()
        pipe = self.conn(413, body=b'{"error": {}}')
        pipe.request.side_effect = BrokenPipeError()
        big = prompt("big")
        big.wire = "oversize"
        self.assertEqual(exchange(big, {}, "", connection=lambda *a, **k: pipe)["http_status"], 413)
        r = exchange(prompt("small"), {}, "", connection=lambda *a, **k: pipe)
        self.assertIn("BrokenPipeError", r["transport_error"])


class CliTests(TempDirTest):
    def execute(self, *argv, env=None, gateway=None):
        import test_inference
        args = test_inference.parser().parse_args(["--results-dir", str(self.tmp),
                                                   "--requests-per-second", "1000000", *argv])
        gateway = gateway or FakeGateway()
        factory = lambda a, run_id, ledger: Session(a, run_id, ledger, send=gateway)
        environ = {"MOSS_PROJECT_ID": PROJECT, "MOSS_PROJECT_KEY": KEY} if env is None else env
        with patch.object(test_inference, "Session", factory), patch.dict(os.environ, environ, clear=True):
            return test_inference.execute(args)

    def test_argument_validation(self):
        for argv in (["--repeat", "0"], ["--requests-per-second", "nan"], ["--requests-per-second", "0"],
                     ["--spent-so-far-usd", "11"], ["--model", "anthropic/claude-sonnet-5.5"],
                     ["--index-alt", "qa-main"], ["--index-main", "a,b"], ["--index-empty", ""],
                     ["--fixtures-out", str(self.tmp / "f.json")]):
            with self.subTest(argv=argv), self.assertRaises(RunError):
                self.execute(*argv)

    def test_list_cases_and_dry_run(self):
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            self.assertEqual(self.execute("--suite", "all", "--list-cases"), 0)
        self.assertEqual(sum(line.split()[0] in ("probe", "contract", "legacy")
                             for line in out.getvalue().splitlines() if line.strip()), 29)
        target = self.tmp / "fixtures.json"
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            self.assertEqual(self.execute("--suite", "legacy", "--dry-run", "--fixtures-out", str(target)), 0)
        self.assertEqual(json.loads(target.read_text()), json.loads((ROOT / "data" / "fixtures.json").read_text()))
        self.assertNotIn(KEY, out.getvalue())
        self.assertIn("Invocation worst-case USD 0.798706", out.getvalue())
        self.assertFalse((self.tmp / "ledger.json").exists())

    def test_admission(self):
        with self.assertRaisesRegex(RunError, "MOSS_PROJECT_ID"):
            self.execute("--suite", "probe", env={})
        with self.assertRaisesRegex(RunError, "--yes"):
            self.execute("--suite", "legacy")
        # Finding: the default invocation (contract at $1.00) is refused; c11 null_cap reserves 262,144 output tokens.
        with self.assertRaisesRegex(RunError, "exceeds"):
            self.execute()
        with self.assertRaisesRegex(RunError, "exceeds"):
            self.execute("--suite", "legacy", "--yes", "--spent-so-far-usd", "9.5")

    def test_end_to_end_exit_codes(self):
        self.assertEqual(self.execute("--suite", "legacy", "--yes"), 0)
        run = next(p for p in self.tmp.iterdir() if p.is_dir())
        self.assertEqual(len(list((run / "legacy").glob("*.json"))), 7)
        for name in ("summary.json", "summary.md", "cost_report.json"):
            self.assertTrue((run / name).exists(), name)
        states = {a["state"] for a in json.loads((self.tmp / "ledger.json").read_text())["attempts"]}
        self.assertEqual(states, {"settled", "unknown"})   # control-plane calls stay unknown
        self.assertNoSecrets()
        bad = FakeGateway(overrides={"basic": lambda c, h, r: r["response"].update(model="x")})
        self.assertEqual(self.execute("--suite", "legacy", "--yes", gateway=bad), 1)
        broke = FakeGateway(overrides={"basic": lambda c, h, r: FakeGateway().error(
            429, "requests", "Out of credit", "usage_limit_exceeded")})
        self.assertEqual(self.execute("--suite", "legacy", "--yes", gateway=broke), 2)
        self.assertTrue(json.loads(next(self.tmp.glob("*/summary.json")).read_text()) is not None)

    def test_probe_writes_capabilities(self):
        self.assertEqual(self.execute("--suite", "probe"), 0)
        caps = json.loads((self.tmp / "capabilities.json").read_text())
        self.assertTrue(caps["complete"])
        self.assertEqual(caps["features"]["cache_off"]["state"], "supported")

    def test_main_redacts_errors(self):
        import test_inference
        err = io.StringIO()
        with patch.object(test_inference, "execute", side_effect=RunError(f"boom {KEY}")), \
             patch.dict(os.environ, {"MOSS_PROJECT_KEY": KEY}), contextlib.redirect_stderr(err):
            self.assertEqual(test_inference.main(), 2)
        self.assertNotIn(KEY, err.getvalue())
        self.assertIn("[REDACTED]", err.getvalue())


class FakeTasks:
    """Scripted Tasks API for test_tasks.py; returns (status, body) per (method, route)."""

    def __init__(self, script):
        self.script, self.requests = script, []

    def __call__(self, req, timeout):
        route = req.full_url.split("/v1", 1)[1]
        self.requests.append((req.get_method(), route, json.loads(req.data) if req.data else None))
        status, value = self.script(req.get_method(), route, len(self.requests))
        response = MagicMock()
        response.status = status
        response.read.return_value = json.dumps(value).encode()
        response.__enter__.return_value = response
        return response


class TasksRunnerTests(TempDirTest):
    def run_tasks(self, script, *argv):
        import test_tasks
        fake = FakeTasks(script)
        path = Mock()
        path.return_value.parent = self.tmp
        with patch.object(test_tasks.urllib.request, "urlopen", fake), patch.object(test_tasks, "Path", path), \
             patch.object(test_tasks.time, "sleep"), patch.object(sys, "argv", ["test_tasks.py", *argv]), \
             patch.dict(os.environ, {"MOSS_PROJECT_ID": PROJECT, "MOSS_PROJECT_KEY": KEY}):
            try:
                test_tasks.main()
                code = 0
            except SystemExit as ex:
                code = ex.code
        return code, fake.requests

    def test_validation_only(self):
        echo = error_body("invalid_request_error", f"bad request for {PROJECT}:{KEY}")
        code, requests = self.run_tasks(lambda m, r, n: (400, echo))
        self.assertEqual(code, 0)
        self.assertEqual([r for _, r, _ in requests], ["/tasks"] * 3)
        self.assertEqual(requests[1][2]["limits"]["max_runtime_seconds"], 59)
        files = sorted(p.name for p in self.tmp.rglob("*.json"))
        self.assertEqual(files, ["001-invalid_environment.json", "002-runtime_below_minimum.json",
                                 "003-budget_below_minimum.json"])
        self.assertNoSecrets()

    def test_accepted_invalid_task_is_cancelled(self):
        def script(method, route, n):
            if n == 1:
                return 202, {"id": "task/1"}
            if route.endswith("/cancel"):
                return 200, {}
            return 200, {"status": "cancelled"}
        code, requests = self.run_tasks(script)
        self.assertEqual(code, 1)
        self.assertIn(("POST", "/tasks/task%2F1/cancel", {}), requests)

    def test_stops_on_auth_and_missing_id(self):
        self.assertEqual(self.run_tasks(lambda m, r, n: (401, {}))[0], 1)
        code, requests = self.run_tasks(lambda m, r, n: (202, {"no": "id"}))
        self.assertEqual((code, len(requests)), (1, 1))

    def test_live_lifecycle(self):
        state = {}
        def script(method, route, n):
            if route == "/tasks" and n <= 3:
                return 400, {}
            if route == "/tasks":
                tid = f"t{n}"
                state[tid] = 0
                return 202, {"id": tid}
            tid = route.split("/")[2]
            if route.endswith("/files"):
                return 409 if state[tid] < 2 else 200, {"data": []}
            if route.endswith("/cancel"):
                state[tid] = 9
                return 200, {}
            state[tid] += 1
            done = state[tid] >= 2
            return 200, {"status": ("cancelled" if state[tid] > 9 else "completed") if done else "running"}
        code, requests = self.run_tasks(script, "--live")
        self.assertEqual(code, 0)
        created = [b for m, r, b in requests if r == "/tasks" and m == "POST"][3:]
        self.assertEqual([("output_schema" in b) for b in created], [True, False])
        routes = [r for _, r, _ in requests]
        self.assertTrue(any(r.endswith("/files") for r in routes))
        self.assertEqual(sum(r.endswith("/cancel") for r in routes), 3)

    def test_live_unexpected_success_status(self):
        def script(method, route, n):
            if route == "/tasks":
                return (400, {}) if n <= 3 else (200, {"id": "t"})
            return 200, {"status": "cancelled"}
        code, requests = self.run_tasks(script, "--live")
        self.assertEqual(code, 1)
        self.assertIn("/tasks/t/cancel", [r for _, r, _ in requests])
