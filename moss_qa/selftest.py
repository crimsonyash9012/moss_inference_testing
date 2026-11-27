"""Offline regression checks. All socket connections are forbidden here."""
import json
import tempfile
import time
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

from .account import Ledger, guard
from .core import (FAST, Call, Case, CheckFailed, CreditExhausted, Redactor, RunError,
                   cost, normalize, percentile, save_json, stream_check)
from .fixtures import fixtures, guard_index_name
from .legacy import prompt
from .run import Session
from .transport import Pacer, exchange, parse_sse, retry_after


def sample(call, status=200, response=None, headers=None):
    start = time.perf_counter()
    return {"name": call.name, "http_status": status, "headers": headers or {}, "response": response,
            "start": start, "end": time.perf_counter(), "elapsed_ms": 0}


def rate_error(call, code="rate_limit_exceeded"):
    return sample(call, 429, {"error": {"type": "requests", "code": code, "message": "wait"}},
                  {"retry-after": "0", "x-ratelimit-limit-requests": "120"})


class HarnessTests(unittest.TestCase):
    def setUp(self):
        from test_inference import parser
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.path = Path(directory.name)
        self.args = parser().parse_args(["--results-dir", str(self.path), "--requests-per-second", "1000000"])
        self.ledger = Ledger(self.path, 1)
        self.s = Session(self.args, "test-run", self.ledger)
        self.s.key, self.s.project = "test-private-token", "qa_project"
        self.s.redact = Redactor(self.s.key, self.s.project)
        self.s.suite = "contract"
        self.call = prompt("check")
        self.case = Case("example", "fixture check", [self.call], lambda rs, s: None)

    def test_normalize_and_percentile(self):
        for text in ('  "PONG". ', "'PONG.'", "\x60PONG\x60", "PONG."):
            self.assertEqual(normalize(text), "PONG")
        self.assertEqual(normalize("PONG.."), "PONG.")
        self.assertEqual(normalize('""PONG""'), '"PONG"')
        self.assertEqual(percentile([40, 10, 30, 20], 25), 17.5)

    def test_fixtures(self):
        data = fixtures()
        self.assertEqual(data, fixtures())
        self.assertNotEqual(data, fixtures(42))
        self.assertEqual([len(x) for x in data["indexes"].values()], [37, 37, 0, 1001])
        docs = sum(data["indexes"].values(), [])
        answers = [d["answer"] for d in docs]
        for doc in docs:
            self.assertIn(doc["answer"], doc["text"])
            self.assertEqual(sum(doc["answer"] in s for s in answers), 1)
        with self.assertRaises(ValueError):
            guard_index_name("faq")
        guard_index_name("qa-empty")

    def test_cost_ledger_budget(self):
        u = {"input_tokens": 100, "output_tokens": 20, "total_tokens": 120,
             "input_tokens_details": {"cached_tokens": 40}}
        self.assertAlmostEqual(cost(FAST, u, 1), (60 * .25 + 40 * .03 + 20 * 1.75) / 1e6 + .0005)
        self.assertEqual(cost(FAST, u, 0, True), 0)
        for _ in range(2):
            self.s.send = lambda c, h, p: sample(c, response={"usage": u})
            self.s.dispatch(self.case, self.call, [])
        self.assertAlmostEqual(Ledger(self.path, 0).spent, 1 + 2 * cost(FAST, u))
        self.assertEqual(Ledger(self.path, 5).spent, 5)
        for estimate, spent, limit in [(.2, 9.9, 1), (1.1, 0, 1), (.1, 0, 3)]:
            with self.assertRaises(RunError):
                guard(estimate, spent, limit, False)
        pending = self.ledger.reserve("id", "legacy", "basic", self.call, "initial")
        self.assertGreater(pending["budget_usd"], 0)
        self.assertEqual(Ledger(self.path, 0).data["attempts"][-1]["state"], "pending")

    def test_secret_redaction(self):
        redact = Redactor("private/value", "local-id")
        data = {"Authorization": "opaque", "x-mOSs-PrOvider-Key": "opaque2",
                "raw": 'data: {"api_key":"secret3","url":"https://example.org/path?x=signed"}',
                "body": ["private%2Fvalue", "local-id", "moss_access_key_abcdefgh", "sk-demo123"],
                "signed": "https://example.org/?x=private/value"}
        path = self.path / "redacted.json"
        save_json(path, redact(data))
        raw = path.read_text()
        for s in ("opaque", "secret3", "?x=", "private", "local-id", "moss_access_key_", "sk-demo"):
            self.assertNotIn(s, raw)

    def test_stream(self):
        records = [{"type": t, "sequence_number": i} for i, t in enumerate(
                   ["response.created", "response.output_text.delta", "response.completed"])]
        records[1]["delta"] = "PONG"
        lines = [("data: " + json.dumps(e)).encode() for e in records]
        r = parse_sse(lines, time.perf_counter())
        stream_check({"http_status": 200, **r})
        for bad in ([*lines, b"data: [DONE]"], lines[:-1], [*lines, lines[1]], [lines[0], lines[1], *lines[1:]]):
            with self.assertRaises(CheckFailed):
                stream_check({"http_status": 200, **parse_sse(bad, time.perf_counter())})

    def test_transport_closes(self):
        conn = Mock()
        response = conn.getresponse.return_value
        response.status = 200
        response.getheaders.return_value = []
        response.read.side_effect = OSError("lost body")
        r = exchange(self.call, {}, "", connection=lambda *a, **k: conn)
        self.assertFalse(r["no_response_connection_error"])
        response.close.assert_called_once()
        conn.close.assert_called_once()

    def test_pacing(self):
        now = [0.0]
        def sleep(seconds):
            now[0] += seconds
        p = Pacer(2, lambda: now[0], sleep)
        p.wait(lambda: False)
        p.wait(lambda: False)
        self.assertEqual(now[0], .5)
        p.defer(2)
        p.wait(lambda: False)
        self.assertEqual(now[0], 2.5)
        self.assertIsNone(retry_after({"retry-after": "nan"}))

    def test_retry_and_credit(self):
        dropped = dict(sample(self.call, None), transport_error="connection lost", no_response_connection_error=True)
        good = sample(self.call)
        for responses, count, reason in (([dropped, good], 2, "connection_retry"),
                                         ([rate_error(self.call), good], 2, "pacing_retry"),
                                         ([sample(self.call, 503)], 1, "initial"),
                                         ([sample(self.call, 400)], 1, "initial")):
            self.s.last_end = 0
            scripted = iter(responses)
            def send(c, h, p):
                now = time.perf_counter()
                return dict(next(scripted), start=now, end=now)
            self.s.send = Mock(side_effect=send)
            attempts = []
            self.s.dispatch(self.case, self.call, attempts)
            self.assertEqual(len(attempts), count)
            self.assertEqual(attempts[-1]["attempt_reason"], reason)
        self.s.last_end = 0
        self.s.send = Mock(side_effect=[dropped, dropped])
        with self.assertRaises(RunError):
            self.s.dispatch(self.case, self.call, [])
        self.assertEqual(self.s.send.call_count, 2)
        self.s.send = Mock(return_value=rate_error(self.call, "usage_limit_exceeded"))
        with self.assertRaises(CreditExhausted):
            self.s.dispatch(self.case, self.call, [])
        with self.assertRaises(RunError):
            self.s.dispatch(self.case, self.call, [])
        self.assertEqual(self.s.send.call_count, 1)


def run():
    with patch("socket.getaddrinfo", side_effect=AssertionError("network forbidden")), \
         patch("socket.socket.connect", side_effect=AssertionError("network forbidden")):
        from . import selftest_suites
        loader = unittest.defaultTestLoader
        suite = unittest.TestSuite([loader.loadTestsFromTestCase(HarnessTests),
                                    loader.loadTestsFromModule(selftest_suites)])
        return 0 if unittest.TextTestRunner(verbosity=2).run(suite).wasSuccessful() else 2

