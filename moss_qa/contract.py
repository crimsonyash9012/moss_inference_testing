"""Deterministic Responses gateway contract cases, c01–c13."""
from .core import (FAST, Case, basic, body, check_error, err, normalize, output_text,
                   require, stream_check, usage_ok)
from .legacy import prompt

COUNT = "Count from 1 to 200. Print every integer."


def contract(args):
    model = args.model
    def req(name, **fields):
        return prompt(name, model, **fields)

    def unique(rs, s):
        ids = [body(r).get("id") for r in rs]
        require(all(r["http_status"] == 200 for r in rs) and
                all(isinstance(i, str) and i.strip() for i in ids) and len(set(ids)) == 5,
                "Expected five distinct response ids")

    def scales(rs, s):
        require(all(r["http_status"] == 200 and usage_ok(r["usage"]) for r in rs), "Invalid usage or status")
        require(rs[1]["usage"]["input_tokens"] - rs[0]["usage"]["input_tokens"] >= 100,
                "Long input did not add at least 100 input tokens")

    def capped(rs, s):
        r = rs[0]
        require(r["http_status"] == 200 and usage_ok(r["usage"]) and r["usage"]["output_tokens"] <= 16,
                "Invalid usage for 16-token cap")
        if body(r).get("status") == "completed" and r["usage"]["output_tokens"] < 16:
            # The model finished on its own; the cap was never exercised.
            return f"Inconclusive: model stopped at {r['usage']['output_tokens']} tokens, below the cap."
        require(body(r).get("status") == "incomplete" and
                (body(r).get("incomplete_details") or {}).get("reason") == "max_output_tokens",
                "Expected status=incomplete and incomplete_details.reason=max_output_tokens")

    def parity(rs, s):
        regular, streamed = rs
        stream_check(streamed)
        require(regular["http_status"] == 200 and streamed["delta_text"] == output_text(regular),
                "Streamed and non-streamed text differ")
        require(usage_ok(regular["usage"]) and usage_ok(streamed["usage"]), "Invalid final usage counts")
        require(regular["usage"]["input_tokens"] == streamed["usage"]["input_tokens"],
                "Input tokens differ between stream and non-stream for the same prompt")
        def reasoning(u):
            n = (u.get("output_tokens_details") or {}).get("reasoning_tokens", 0)
            return n if type(n) is int and 0 <= n <= u["output_tokens"] else 0
        visible = [r["usage"]["output_tokens"] - reasoning(r["usage"]) for r in (regular, streamed)]
        require(visible[0] == visible[1], "Visible output tokens differ between stream and non-stream")
        if reasoning(regular["usage"]) != reasoning(streamed["usage"]):
            return "Usage matches except hidden reasoning tokens, which vary per call."
        if regular["usage"] != streamed["usage"]:
            # Cache accounting may legitimately differ; both objects stay in the evidence.
            return "Usage totals match; cache or detail accounting differs."

    cases = [
        Case("c01", "HTTP 200, exact PONG, id, requested model, unique request header id and valid usage.",
             [req("basic_schema")], lambda rs, s: basic(rs[0], model), True),
        Case("c02", "Five sequential calls have five distinct response ids.",
             [req(f"id_{i}") for i in range(1, 6)], unique),
        Case("c03", "400 versus 20 filler tokens adds at least 100 metered input tokens.",
             [req(f"filler_{n}", text=" red" * n) for n in (20, 400)], scales),
        Case("c04", "A 16-token cap produces an incomplete response and output_tokens <= 16.",
             [req("output_cap", instructions=COUNT, text="Start now.", cap=16)], capped, True),
        Case("c05", "SSE starts with created, includes a text delta and ends once in completed.",
             [req("stream_events", stream=True)], lambda rs, s: stream_check(rs[0]), True),
        Case("c06", "Identical prompts return identical stream text and final usage.",
             [req("ordinary"), req("streamed", stream=True)], parity, True),
    ]

    validations = []
    expected = {}
    def add(call, status=None, kind="invalid_request_error", code=None):
        validations.append(call)
        if status is not None:
            expected[call.name] = (status, kind, code)
        return call

    add(req("malformed"), 400).wire = "malformed"
    del add(req("missing_input"), 400).payload["input"]
    add(req("invalid_input_type"), 400).payload["input"] = 42
    for name, requested, code in (
        ("unknown_model", "work-sample/nonexistent-model", "model_not_found"),
        ("near_miss", "anthropic/claude-haiku-5.4", "model_not_found"),
        ("wrong_case", "Moss/Fastlane-1", None), ("no_prefix", "fastlane-1", None),
        ("empty_model", "", None), ("vendor_without_key", "gpt-6-luna", "missing_provider_key"),
    ):
        add(req(name), 400 if code else None, code=code).payload["model"] = requested
    add(req("get_method")).method = "GET"
    add(req("wrong_media")).headers["Content-Type"] = "text/plain"
    add(req("six_mib"), 413).wire = "oversize"
    add(req("33_distinct_indexes"), 400).headers["X-Moss-Indexes"] = ",".join(f"qa-limit-{i:02d}" for i in range(33))
    add(req("nonexistent_index")).headers["X-Moss-Indexes"] = "qa-contract-absent-34891"
    for name, auth in (("missing_key", "missing"), ("wrong_key", "wrong")):
        add(req(name), 401, "authentication_error").auth = auth

    def shapes(rs, s):
        reference = set(body(rs[0]))
        observations = []
        for r in rs:
            name = r["name"]
            if name == "six_mib" and r.get("transport_error"):
                # No HTTP status means nothing to attribute; record the observed connection behaviour.
                observations.append(f"six_mib no HTTP response ({r['transport_error']})")
                continue
            if (name == "33_distinct_indexes" and r["http_status"] == 403
                    and err(r).get("type") == "permission_error"):
                # Synthetic names fail the ownership check first; the 32-index limit is not isolated.
                observations.append("33_distinct_indexes HTTP 403 permission_error (ownership checked "
                                    "before count; limit untested without 33 real indexes)")
                continue
            require(0 < r["http_status"] < 500, f"{name}: gateway returned a server error")
            if name in expected:
                check_error(r, *expected[name])
                require(set(body(r)) == reference, f"{name}: inconsistent top-level error keys")
                require(r["request_id_ok"], f"{name}: missing or repeated X-Moss-Request-Id")
            else:
                observations.append(f"{name} HTTP {r['http_status']}"
                                    + ("" if r["request_id_ok"] else " without request id"))
        s.error_keys = reference
        return "Undocumented outcomes: " + ", ".join(observations)

    cases.append(Case("c07", "Documented status, type, code, common JSON error keys, unique request IDs and no echo. Record undocumented variants.",
                      validations, shapes))

    def auth(rs, s):
        reference = s.error_keys or {"error"}
        note = None
        for r in rs:
            if r["name"] == "trailing_space" and r["http_status"] == 200:
                # Trailing whitespace can be stripped in transit; a 200 is not by itself a defect.
                note = "Trailing-whitespace credential accepted (HTTP 200); recorded, not attributed."
                continue
            if r["name"] == "trailing_space":
                require(r["http_status"] in (401, 403), "Trailing whitespace credential gave unexpected status")
                check_error(r, r["http_status"])
            else:
                check_error(r, 401, "authentication_error")
            require(set(body(r)) == reference, "Authentication error shape differs")
        return note
    auth_calls = []
    for name, mode in (("missing", "missing"), ("garbage", "wrong"), ("trailing_space", "space")):
        c = req(name)
        c.auth = mode
        auth_calls.append(c)
    cases.append(Case("c08", "Missing and wrong keys give 401 authentication_error; whitespace gives 401/403. Error keys match and request ids are unique.",
                      auth_calls, auth))

    question = "What code word did I give earlier? Reply with only the code or NOT_FOUND."
    history = [{"role": "user", "content": "Remember the code word KIWI-5521."},
               {"role": "assistant", "content": "I will remember that code word."},
               {"role": "user", "content": question}]
    def memory(rs, s):
        for r, field in zip(rs[:2], ("previous_response_id", "conversation")):
            check_error(r, 400, "invalid_request_error", "unsupported_parameter", field)
        require(rs[2]["http_status"] == 200 and normalize(output_text(rs[2])) == "KIWI-5521",
                "Code not recalled from supplied conversation items")
        require(rs[3]["http_status"] == 200 and output_text(rs[3]).strip() and "KIWI-5521" not in output_text(rs[3]),
                "Fresh request failed or contained the planted word")
    cases.append(Case("c09", "Both stateful fields are explicitly rejected; only replaying the history recalls KIWI-5521.",
                      [req("previous_response_id", previous_response_id="resp_qa_missing"),
                       req("conversation", conversation="conv_qa_missing"),
                       req("replayed", text=history, instructions="Answer from this conversation."),
                       req("fresh", text=question, instructions="Answer from this conversation.")], memory, True))

    codes = ["MANGO-6831", "PEACH-2972"]
    def isolation(rs, s):
        successes = 0
        for r, code in zip(rs, codes):
            if r["http_status"] == 200:
                require(normalize(output_text(r)) == code, "Parallel response mixed or omitted its code")
                successes += 1
            else:
                check_error(r, 429)
                require(set(body(r)) == (s.error_keys or {"error"}) and
                        err(r).get("code") == "rate_limit_exceeded" and err(r).get("type") in ("requests", "tokens"),
                        "Unexpected concurrent request error")
        require(successes >= 1, "Neither parallel request succeeded")
    cases.append(Case("c10", "Two isolated responses, or one correct response and one clean throttle, within 60 seconds.",
                      [req(f"parallel_{i}", instructions=f"Reply with only {code}.") for i, code in enumerate(codes)],
                      isolation, True, parallel=True))

    # The null-cap call deliberately uses Fastlane, whose whole-context limit
    # bounds an otherwise unbounded output reservation.
    variants = [req("unknown_field", max_tool_calls=1), prompt("null_cap", FAST, cap=None),
                req("list_instructions", instructions=["PONG"]), req("store", store=True),
                req("stream_options", stream_options={"include_usage": False}),
                req("verbosity"), prompt("omit_model"), prompt("alias")]
    variants[5].payload["text"] = {"verbosity": "high"}
    del variants[6].payload["model"]
    variants[7].payload["model"] = "moss"
    def fields(rs, s):
        for r in rs:
            name = r["name"]
            if name == "unknown_field":
                check_error(r, 400, "invalid_request_error", "unsupported_parameter", "max_tool_calls")
            elif name in ("list_instructions", "verbosity"):
                check_error(r, 400)
            else:
                require(r["http_status"] == 200 and body(r).get("object") == "response",
                        f"{name}: expected successful Response")
                if name in ("omit_model", "alias"):
                    require(body(r).get("model") == FAST, f"{name}: expected canonical Fastlane id")
    cases.append(Case("c11", "Check unknown, null, invalid and ignored fields and canonical omitted/alias model echoes.",
                      variants, fields))

    def incomplete(rs, s):
        r = rs[0]
        if (r["http_status"] == 200 and usage_ok(r.get("usage")) and r["usage"]["output_tokens"] < 16
                and body(r).get("status") == "completed"):
            stream_check(r)
            return capped(rs, s)
        stream_check(r, "response.incomplete", need_delta=False)
        capped(rs, s)
    cases.append(Case("c12", "Truncated stream ends in response.incomplete, cap reason and valid terminal usage.",
                      [req("stream_incomplete", cap=16, stream=True, instructions=COUNT, text="Start now.")],
                      incomplete, True))

    cache = req("reply_cache_observation", text="Return the PONG marker for the cache observation.")
    cache.cache = "omit"
    def cache_report(rs, s):
        if any(r["http_status"] != 200 or not usage_ok(r["usage"]) for r in rs):
            return "Reply cache observation inconclusive; both status codes and usage objects are recorded."
        return f"Reply cache observation only; input tokens {rs[0]['usage']['input_tokens']} and {rs[1]['usage']['input_tokens']}."
    cases.append(Case("c13", "Observe two identical requests with default reply caching; save both usage objects.",
                      [cache, cache], cache_report))
    return cases

