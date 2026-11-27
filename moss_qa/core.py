"""Shared request plans, accounting, deterministic checks and safe serialization."""
import json
import math
import os
import re
import tempfile
from dataclasses import dataclass, field
from pathlib import Path
from urllib.parse import quote, quote_plus

ROOT = Path(__file__).resolve().parent.parent
FAST = "moss/fastlane-1"
PRICES = json.loads((ROOT / "prices.json").read_text())
PREMIUM = {p for p in PRICES["models"] if any(s in p for s in
           ("sonnet", "opus", "fable", "6.1-sol", "astra", "argon"))}
MASK = "[REDACTED]"


def normalize(value):
    s = value.strip()
    if s.endswith("."):
        s = s[:-1]
        outside_period = True
    else:
        outside_period = False
    if len(s) >= 2 and s[0] == s[-1] and s[0] in "\"'\x60":
        s = s[1:-1]
    if not outside_period and s.endswith("."):
        s = s[:-1]
    return s


def percentile(values, p):
    ordered = sorted(values)
    pos = (len(ordered) - 1) * p / 100
    lo, hi = math.floor(pos), math.ceil(pos)
    return ordered[lo] + (pos - lo) * (ordered[hi] - ordered[lo])


SENSITIVE = re.compile(r"authorization|api[-_]?key|project[-_]?key|provider[-_]?key|access[-_]?key|secret|password|signature|cookie|credential|(?:^|[-_])(?:access|refresh)[-_]token", re.I)
KEY_PATTERN = re.compile(r"(?i)\b(?:sk[-_]|moss_access_key_|invalid-key-|AIza|AKIA|gh[pousr]_)[\w.-]+")
STRING_FIELD = re.compile(r'''(?ix)(["']?(?:authorization|x-moss-provider-key|x-project-key|api[_-]?key|password|secret|access_token|signature)["']?\s*[:=]\s*)(?:"[^"]*"|'[^']*'|(?:bearer\s+)?[^\s,&}\]]+)''')
URL_QUERY = re.compile(r"(https?://[^\s<>\"'?#]+)\?[^\s<>\"']+", re.I)


class Redactor:
    def __init__(self, *values):
        self.secrets = sorted({v for s in values if s for v in (s, quote(s, safe=""), quote_plus(s))}, key=len, reverse=True)

    def __call__(self, value):
        if isinstance(value, dict):
            return {self(k): MASK if SENSITIVE.search(k) else self(v) for k, v in value.items()}
        if isinstance(value, (tuple, list)):
            return [self(v) for v in value]
        if isinstance(value, str):
            for secret in self.secrets:
                value = value.replace(secret, MASK)
            value = URL_QUERY.sub(r"\1?[REDACTED]", value)
            value = re.sub(r"(?i)\bBearer\s+[^\s\"',}]+", "Bearer " + MASK, value)
            return KEY_PATTERN.sub(MASK, STRING_FIELD.sub(r"\1[REDACTED]", value))
        return value


def save_json(path, value):
    path.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.NamedTemporaryFile("w", encoding="utf-8", dir=path.parent, delete=False) as out:
        tmp = Path(out.name)
        try:
            json.dump(value, out, ensure_ascii=False, indent=2, allow_nan=False)
            out.write("\n")
            out.flush()
            os.fsync(out.fileno())
        except BaseException:
            tmp.unlink(missing_ok=True)
            raise
    os.replace(tmp, path)


def read_json(path, default):
    return json.loads(path.read_text(encoding="utf-8")) if path.exists() else default


def usage_ok(u):
    if not isinstance(u, dict):
        return False
    for k in ("input_tokens", "output_tokens", "total_tokens"):
        if type(u.get(k)) is not int or u[k] < 0:
            return False
    return u["total_tokens"] == u["input_tokens"] + u["output_tokens"]


def cost(model, usage, retrievals=0, reply_hit=False):
    if reply_hit:
        return 0.0
    rates = PRICES["models"][model]
    if not usage_ok(usage):
        return None
    details = usage.get("input_tokens_details") or {}
    cached = details.get("cached_tokens", 0) if isinstance(details, dict) else None
    if type(cached) is not int or not 0 <= cached <= usage["input_tokens"]:
        return None
    tokens = ((usage["input_tokens"] - cached) * rates["input"] +
              cached * rates["cached_input"] + usage["output_tokens"] * rates["output"]) / 1e6
    return tokens + retrievals * PRICES["retrieval_usd"]


@dataclass
class Call:
    name: str
    payload: dict
    billing_model: str = FAST
    headers: dict = field(default_factory=dict)
    method: str = "POST"
    auth: str = "valid"
    wire: str = "json"
    cache: str = "default"
    control: bool = False

    @property
    def grounded(self):
        return "X-Moss-Indexes" in self.headers

    def bounds(self):
        if self.control:
            return 0, 0
        context = 262144 if self.billing_model == FAST else 128000
        # Include source text, fixed message framing and JSON escape expansion.
        # Reserve the full context whenever retrieval may add server-side text.
        estimated_payload = dict(self.payload)
        if self.payload.get("model", FAST) in (FAST, "moss"):
            estimated_payload.setdefault("temperature", 0)
        n = len(json.dumps(estimated_payload).encode()) + 512
        if n > 4500:
            raise ValueError("Request exceeds conservative 4,500 input-token ceiling")
        cap = self.payload.get("max_output_tokens")
        if cap is None:
            if self.name != "null_cap" or self.billing_model != FAST:
                raise ValueError("Only c11 null_cap may omit a numeric output ceiling")
            cap = context
        elif type(cap) is not int or not 1 <= cap <= 256:
            raise ValueError("Invalid output limit")
        return (context if self.grounded else n), cap

    def admission_rates(self):
        rates = PRICES["models"][self.billing_model]
        floors = PRICES["admission_rate_floors"].get(self.billing_model, {})
        input_price = max(rates["input"], floors.get("input", 0))
        if self.billing_model != FAST:
            input_price *= PRICES["vendor_cache_write_margin"]
        output_price = max(rates["output"], floors.get("output", 0))
        return input_price, output_price

    def estimate(self):
        if self.control:
            return 0.0
        inp, out = self.bounds()
        input_price, output_price = self.admission_rates()
        return (inp * input_price + out * output_price) / 1e6 + self.grounded * PRICES["retrieval_usd"]


@dataclass
class Case:
    id: str
    criterion: str
    calls: list
    evaluate: object
    repeated: bool = False
    parallel: bool = False
    tier: str = "core"


class CheckFailed(Exception):
    pass


class RunError(Exception):
    pass


class CreditExhausted(RunError):
    pass


class Skip(Exception):
    pass


def require(ok, message):
    if not ok:
        raise CheckFailed(message)


def body(r):
    v = r.get("response")
    return v if isinstance(v, dict) else {}


def output_text(r):
    chunks = []
    for item in body(r).get("output") or []:
        if isinstance(item, dict) and item.get("type") == "message":
            for part in item.get("content") or []:
                if isinstance(part, dict) and part.get("type") == "output_text" and isinstance(part.get("text"), str):
                    chunks.append(part["text"])
    return "".join(chunks)


def err(r):
    value = body(r).get("error")
    return value if isinstance(value, dict) else {}


def check_error(r, status, kind=None, code=None, field=None):
    require(r["http_status"] == status, f"{r['name']} expected HTTP {status}, got {r['http_status']}")
    e = err(r)
    require(isinstance(e.get("message"), str) and e["message"].strip(), f"{r['name']} missing JSON error message")
    if kind:
        require(e.get("type") == kind, f"{r['name']} expected error type {kind}")
    if code:
        require(e.get("code") == code, f"{r['name']} expected code {code}")
    if field:
        require(field in e["message"], f"Error message must name {field}")
    require(not r.get("credential_echo"), "Credential echoed by server")


def basic(r, model):
    require(r["http_status"] == 200, "Expected HTTP 200")
    require(normalize(output_text(r)) == "PONG", "Expected PONG")
    require(isinstance(body(r).get("id"), str) and body(r)["id"].strip(), "Missing response id")
    require(body(r).get("model") == model, "Unexpected model echo")
    require(usage_ok(r.get("usage")), "Invalid token counts")


def stream_check(r, terminal="response.completed", need_delta=True):
    require(r["http_status"] == 200 and not r.get("sse_errors"), "Invalid SSE or HTTP status")
    events = r.get("events", [])
    kinds = [e.get("type") for e in events]
    require(kinds and kinds[0] == "response.created", "Missing initial response.created")
    require(kinds[-1] == terminal and sum(k in ("response.completed", "response.incomplete", "response.failed") for k in kinds) == 1,
            "Invalid terminal event or events after termination")
    seq = [e["sequence_number"] for e in events if "sequence_number" in e]
    require(all(type(n) is int for n in seq) and all(a < b for a, b in zip(seq, seq[1:])),
            "Invalid, repeated or out-of-order sequence_number")
    if need_delta:
        require(bool(r.get("delta_text")) and r.get("ttft_ms") is not None, "Missing text delta")

