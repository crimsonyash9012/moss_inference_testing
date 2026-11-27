"""The seven original case IDs with executable review criteria."""
from .core import FAST, Call, Case, basic, check_error, normalize, output_text, require, stream_check
from .fixtures import fixtures


DEFAULT_CAP = object()
# Vendor reasoning models spend ~20-60 hidden tokens before any visible text (2026-11-27 live run),
# so a 64-token ceiling truncates short exact answers. Fastlane keeps 64.
REASONING_CAP = 256


def prompt(name, model=FAST, text="hello", instructions="Reply with exactly: PONG", cap=DEFAULT_CAP, **fields):
    if cap is DEFAULT_CAP:
        cap = 64 if model in (FAST, "moss") else REASONING_CAP
    return Call(name, {"model": model, "instructions": instructions, "input": text,
                       "max_output_tokens": cap, **fields}, model)


def legacy(args):
    model = args.model
    rows = fixtures(args.seed)["indexes"]["qa-main"]
    record = rows[0]

    def stream(results, session):
        r = results[0]
        stream_check(r)
        require(normalize(r["delta_text"]) == "hello", "Expected streamed hello")

    cases = [Case("basic", "HTTP 200, PONG, id, requested model and consistent usage.",
                  [prompt("basic", model)], lambda rs, s: basic(rs[0], model), True),
             Case("stream", "Valid complete SSE reconstructs hello.",
                  [prompt("stream", model, instructions="Reply with exactly: hello", stream=True)], stream, True)]
    for name, code in (("missing_input", None), ("invalid_input_type", None), ("unknown_model", "model_not_found")):
        call = prompt(name, model)
        if name == "missing_input":
            del call.payload["input"]
        elif name == "invalid_input_type":
            call.payload["input"] = 42
        else:
            call.payload["model"] = "work-sample/nonexistent-model"
        cases.append(Case(name, "HTTP 400, JSON invalid_request_error and no credential echo.",
                          [call], lambda rs, s, code=code: check_error(rs[0], 400, "invalid_request_error", code)))
    for name, product, answer in (("grounded", record["product"], record["answer"]),
                                  ("grounded_unknown", "Nonexivo Q99", "NOT_FOUND")):
        verify = Call("verify_fixture", {"action": "getDocs", "indexName": args.index_main}, control=True)
        call = prompt(name, model, text=f"What is the warranty code for {product}?",
                      instructions="Reply with only its code from the documents. If absent, reply exactly NOT_FOUND.")
        call.headers["X-Moss-Indexes"] = args.index_main
        def evaluate(rs, s, answer=answer):
            require(rs[-1]["http_status"] == 200 and normalize(output_text(rs[-1])) == answer,
                    "Expected exact fixture answer")
        cases.append(Case(name, "Verified fixture yields the exact code or NOT_FOUND.",
                          [verify, call], evaluate, True))
    return cases

