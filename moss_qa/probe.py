"""Feature observations for the Fastlane Responses route."""
from .core import FAST, Call, Case, CheckFailed, RunError, body, err, require, stream_check, usage_ok
from .legacy import prompt


def observe(s, name, state, **evidence):
    s.caps["features"][name] = {"state": state, **evidence}


def finalize_probe(session, summaries):
    observations = {r["id"]: r for r in summaries}
    fields = (("index_management",), ("cache_off",), ("temperature",), ("json_object",),
              ("json_schema",), ("previous_response_id",), ("sse", "usage", "rate_limit_headers"),
              ("incomplete",), ("multiple_indexes",))
    for i, names in enumerate(fields):
        case = observations.get(f"p{i:02d}", {})
        for name in names:
            if name not in session.caps["features"]:
                observe(session, name, "untested" if case.get("status") in (None, "SKIP") else "undetermined",
                        reason=" / ".join(case.get("notes", [])) or "Probe did not finish")


def accepted(s, name, r, field):
    status, error = r["http_status"], err(r)
    evidence = {"http_status": status, "request_id": r["headers"].get("x-moss-request-id")}
    if status == 200:
        require(isinstance(r["response"], dict) and usage_ok(r["usage"]), "Malformed successful response")
        observe(s, name, "supported", **evidence)
        return True
    if (status == 400 and error.get("type") == "invalid_request_error"
            and error.get("code") == "unsupported_parameter"
            and field.lower() in str(error.get("message", "")).lower()):
        observe(s, name, "unsupported", response=r["response"], **evidence)
        return False
    observe(s, name, "undetermined", response=r["response"], **evidence)
    if status in (401, 402, 403, 429):
        raise RunError(f"{name} unavailable, HTTP {status}")
    raise CheckFailed(f"Unexpected response probing {name}: HTTP {status}")


def usage_paths(value, prefix="usage"):
    paths = []
    for k, v in value.items():
        path = f"{prefix}.{k}"
        paths.append(path)
        if isinstance(v, dict):
            paths.extend(usage_paths(v, path))
    return sorted(paths)


def probe(args):
    def request(name, **fields):
        return prompt(name, cap=16, **fields)

    def inventory(rs, s):
        r = rs[0]
        require(r["http_status"] == 200 and isinstance(r["response"], list), "listIndexes did not return an array")
        require(all(isinstance(v, dict) and isinstance(v.get("name"), str) for v in r["response"]),
                "Index inventory has invalid entries")
        s.inventory = {v["name"] for v in r["response"]}
        observe(s, "index_management", "supported", transport="REST", observed_action="listIndexes",
                documented_actions=["getDocs", "addDocs", "deleteDocs", "deleteIndex"],
                creation="Optional SDK or portal supplies the initial index", indexes=sorted(s.inventory))

    def cache(rs, s):
        accepted_results = [accepted(s, "cache_off", r, "X-Moss-Cache") for r in rs]
        if not all(accepted_results):
            require(not any(accepted_results), "Cache-off support differed on identical requests")
            return "Cache bypass explicitly unsupported; default header omitted."
        if any(r["reply_cache_hit"] for r in rs):
            observe(s, "cache_off", "undetermined", reason="Header accepted but zero input tokens observed")
            return "Header accepted; cache bypass unconfirmed. Default header omitted."
        observe(s, "cache_off", "supported", input_tokens=[r["usage"]["input_tokens"] for r in rs],
                reason="Both identical requests accepted with nonzero input tokens")
        return None

    def stream(rs, s):
        r = rs[0]
        stream_check(r)
        require(usage_ok(r["usage"]), "Invalid terminal stream usage")
        observe(s, "sse", "supported", types=[e["type"] for e in r["events"]])
        observe(s, "usage", "supported", fields=usage_paths(r["usage"]), observed=r["usage"])
        headers = {k: v for k, v in r["headers"].items() if k.startswith("x-ratelimit-") or k == "retry-after"}
        observe(s, "rate_limit_headers", "observed", headers=headers)

    def incomplete(rs, s):
        r = rs[0]
        require(r["http_status"] == 200 and body(r).get("status") == "incomplete",
                "Expected an incomplete capped response")
        require((body(r).get("incomplete_details") or {}).get("reason") == "max_output_tokens",
                "Expected max_output_tokens reason")
        observe(s, "incomplete", "supported", field="status", value="incomplete",
                reason_field="incomplete_details.reason")

    def field_check(name, field):
        def evaluate(rs, s):
            ok = accepted(s, name, rs[0], field)
            if name == "previous_response_id":
                require(not ok, "Gateway accepted the documented unsupported field")
                return None
            return None if ok else f"{name} explicitly unsupported; response saved."
        return evaluate

    c = request("cache_off", text="QA cache probe. Reply with PONG.")
    c.cache = "off"
    cases = [
        Case("p00", "The REST control plane lists indexes in this project.",
             [Call("inventory", {"action": "listIndexes"}, control=True)], inventory),
        Case("p01", "Two identical cache-off requests are accepted and have nonzero input tokens.", [c, c], cache),
    ]
    schema = {"type": "object", "properties": {"code": {"type": "string"}}, "required": ["code"],
              "additionalProperties": False}
    for id_, feature, field, fields in [
        ("p02", "temperature", "temperature", {"temperature": 0}),
        ("p03", "json_object", "format", {"text": {"format": {"type": "json_object"}}}),
        ("p04", "json_schema", "format", {"text": {"format": {"type": "json_schema",
             "name": "qa_code", "schema": schema, "strict": True}}}),
        ("p05", "previous_response_id", "previous_response_id", {"previous_response_id": "resp_qa_missing"}),
    ]:
        call = request(feature)
        if feature.startswith("json_"):
            call.payload.update(instructions='Reply with exactly this JSON object: {"code":"A"}.', input="Return JSON.")
        call.payload.update(fields)
        cases.append(Case(id_, f"Record {feature} acceptance or its field-specific rejection.",
                          [call], field_check(feature, field)))
    multi = request("multiple_indexes")
    multi.headers["X-Moss-Indexes"] = ",".join([args.index_main, args.index_alt])
    cases.extend([
        Case("p06", "A complete text stream exposes its event types, terminal usage and rate headers.",
             [request("stream", stream=True)], stream),
        Case("p07", "Record the incomplete status and cap reason.", [request("incomplete",
             instructions="Count from 1 to 200. Print every integer.", text="Start now.")], incomplete),
        Case("p08", "Two distinct existing QA indexes are accepted in one comma-separated header.",
             [multi], field_check("multiple_indexes", "X-Moss-Indexes")),
    ])
    return cases

