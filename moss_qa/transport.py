"""One HTTPS exchange, including the entire stream lifetime."""
import email.utils
import http.client
import json
import math
import socket
import threading
import time
from datetime import datetime, timezone

from .core import RunError


class Pacer:
    def __init__(self, rate, clock=time.monotonic, sleep=time.sleep):
        self.interval = 1 / rate
        self.clock, self.sleep = clock, sleep
        self.next_start = 0
        self.lock = threading.Lock()

    def wait(self, stopped):
        with self.lock:
            while self.next_start > self.clock():
                if stopped():
                    raise RunError("Run stopped before request start")
                self.sleep(min(0.25, self.next_start - self.clock()))
            if stopped():
                raise RunError("Run stopped before request start")
            self.next_start = self.clock() + self.interval

    def defer(self, seconds):
        with self.lock:
            self.next_start = max(self.next_start, self.clock() + seconds)


def retry_after(headers):
    value = headers.get("retry-after")
    if not value:
        return None
    try:
        seconds = float(value)
    except ValueError:
        try:
            seconds = (email.utils.parsedate_to_datetime(value) - datetime.now(timezone.utc)).total_seconds()
        except (TypeError, ValueError, OverflowError):
            return None
    return max(0, seconds) if math.isfinite(seconds) else None


def parse_sse(lines, started, clock=time.perf_counter):
    raw, events, errors, deltas = [], [], [], []
    ttft = None
    for line in lines:
        s = line.decode("utf-8").rstrip("\r\n")
        raw.append(s)
        if not s.startswith("data:"):
            continue
        try:
            event = json.loads(s[5:].strip())
            if not isinstance(event, dict) or not isinstance(event.get("type"), str):
                raise ValueError("missing event type")
            events.append(event)
            if event["type"] == "response.output_text.delta":
                delta = event.get("delta")
                if not isinstance(delta, str):
                    raise ValueError("non-string delta")
                if delta:
                    if ttft is None:
                        ttft = (clock() - started) * 1000
                    deltas.append(delta)
        except ValueError as ex:
            errors.append(f"line {len(raw)}: {ex}")
    return {"response_sse": "\n".join(raw), "events": events, "sse_errors": errors,
            "ttft_ms": ttft, "delta_text": "".join(deltas),
            "response": events[-1].get("response") if events else None}


class ObservedResponse(http.client.HTTPResponse):
    """Remember a received status even if header parsing later times out."""
    def _read_status(self):
        status = super()._read_status()
        self.mark_received()
        return status


def wire_body(call, project):
    payload = dict(call.payload)
    if call.control:
        payload["projectId"] = project
    data = json.dumps(payload, ensure_ascii=False).encode()
    if call.wire == "malformed":
        return b'{"input":'
    if call.wire == "oversize":
        # JSON whitespace tests the HTTP byte limit without passing megabytes to a model.
        return b" " * (6 * 1024 * 1024) + data
    if call.method == "GET":
        return None
    return data


def exchange(call, headers, project, connection=http.client.HTTPSConnection):
    host = "service.usemoss.dev" if call.control else "inference.moss.dev"
    path = "/v1/manage" if call.control else "/v1/responses"
    data = wire_body(call, project)
    started = time.perf_counter()
    r = {"http_status": None, "headers": {}, "response": None, "start": started,
         "started_utc": datetime.now(timezone.utc).isoformat(), "ttft_ms": None}
    conn = connection(host, timeout=45)
    response = None
    timer = None
    received_status = False
    def response_factory(*args, **kwargs):
        def mark():
            nonlocal received_status
            received_status = True
        wrapped = ObservedResponse(*args, **kwargs)
        wrapped.mark_received = mark
        return wrapped
    conn.response_class = response_factory
    try:
        conn.connect()
        sock = conn.sock
        def expire():
            try:
                sock.shutdown(socket.SHUT_RDWR)
            except OSError:
                pass
        timer = threading.Timer(max(0, 55 - (time.perf_counter() - started)), expire)
        timer.daemon = True
        timer.start()
        r["connection_ms"] = (time.perf_counter() - started) * 1000
        try:
            conn.request(call.method, path, body=data, headers=headers)
        except BrokenPipeError:
            # A server may send its 413 before consuming an oversized body.
            if call.wire != "oversize":
                raise
        response = conn.getresponse()
        r["http_status"] = response.status
        r["headers"] = {k.lower(): v for k, v in response.getheaders()}
        if call.payload.get("stream") and response.status == 200:
            r.update(parse_sse(response, started))
        else:
            raw = response.read().decode("utf-8", errors="replace")
            try:
                r["response"] = json.loads(raw)
            except ValueError:
                r["response"] = raw
    except (OSError, http.client.HTTPException, UnicodeError) as ex:
        r["transport_error"] = f"{type(ex).__name__}: {ex}"
        r["no_response_connection_error"] = (not received_status and response is None
                                             and isinstance(ex, (OSError, http.client.RemoteDisconnected)))
    finally:
        if timer:
            timer.cancel()
        try:
            if response is not None:
                response.close()
        finally:
            conn.close()
        r["end"] = time.perf_counter()
        r["elapsed_ms"] = (r["end"] - started) * 1000
    return r

