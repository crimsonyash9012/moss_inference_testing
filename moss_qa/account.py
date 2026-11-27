"""Crash-safe reservations and cumulative Developer credit accounting."""
import math
import os
import threading
from contextlib import contextmanager
from uuid import uuid4

from .core import PRICES, RunError, read_json, save_json


@contextmanager
def exclusive_run(directory):
    directory.mkdir(parents=True, exist_ok=True)
    with (directory / ".run.lock").open("a+b") as f:
        try:
            if os.name == "nt":
                import msvcrt
                if not f.tell():
                    f.write(b"0")
                    f.flush()
                f.seek(0)
                msvcrt.locking(f.fileno(), msvcrt.LK_NBLCK, 1)
            else:
                import fcntl
                fcntl.flock(f.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError as ex:
            raise RunError("Another run holds this results directory's ledger") from ex
        yield


def guard(estimate, spent, limit, override):
    if not all(math.isfinite(x) and x >= 0 for x in (estimate, spent, limit)):
        raise RunError("Invalid budget amount")
    if limit > 2 and not override:
        raise RunError("A cap above $2 requires --i-know-the-credit-limit")
    if estimate > min(limit, 10 - spent) + 1e-12:
        raise RunError(f"Estimate of {estimate:.6f} USD exceeds the invocation or remaining lifetime budget")


class Ledger:
    def __init__(self, directory, floor):
        self.path = directory / "ledger.json"
        self.data = read_json(self.path, {"version": 1, "opening_usd": 0, "attempts": []})
        if self.data["version"] != 1:
            raise RunError("Unknown ledger version")
        if floor is not None and floor > self.spent:
            self.data["opening_usd"] += floor - self.spent
        self.lock = threading.Lock()

    @property
    def spent(self):
        return self.data["opening_usd"] + sum(a["budget_usd"] for a in self.data["attempts"])

    def reserve(self, run_id, suite, case, call, reason, ceiling=10):
        with self.lock:
            bound = call.estimate()
            if self.spent + bound > ceiling + 1e-12:
                raise RunError("Insufficient reserved credit for the next attempt")
            entry = {"attempt_id": uuid4().hex, "run_id": run_id, "suite": suite, "case": case,
                     "call": call.name, "model": call.billing_model, "attempt_reason": reason,
                     "budget_usd": bound, "computed_cost_usd": None, "state": "pending",
                     "platform_operation": call.payload.get("action") if call.control else
                                           ("retrieval" if call.grounded else None),
                     "platform_operation_cost": "unknown" if call.control or call.grounded else None}
            self.data["attempts"].append(entry)
            save_json(self.path, self.data)
            return entry

    def cancel(self, entry):
        with self.lock:
            entry.update(state="not_sent", budget_usd=0, computed_cost_usd=0, retrievals=0)
            save_json(self.path, self.data)

    def settle(self, entry, result):
        with self.lock:
            amount = result["computed_cost_usd"]
            if amount is not None:
                entry["budget_usd"] = amount
                # Keep the possible vendor cache-write surcharge in the guard.
                if entry["model"] != "moss/fastlane-1" and result.get("usage"):
                    inp = result["usage"].get("input_tokens", 0)
                    if type(inp) is int and inp > 0:
                        entry["budget_usd"] += inp * PRICES["models"][entry["model"]]["input"] * (PRICES["vendor_cache_write_margin"] - 1) / 1e6
            entry.update(state="unknown" if amount is None else "settled", computed_cost_usd=amount,
                         http_status=result["http_status"], retrievals=result["retrievals"],
                         retrieval_cost_usd=result["retrieval_cost_usd"], usage=result.get("usage"))
            save_json(self.path, self.data)

