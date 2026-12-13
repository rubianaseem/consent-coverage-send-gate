"""Mocked CRM API used only for a DRY-RUN validation of the planned ops. It never writes anything.

MockCRMAPI mimics the shape of a batch validation endpoint: per-op results, a rate limit with Retry-After,
and injectable transient failures. DryRunner batches ops, retries with exponential backoff (honouring
Retry-After), checkpoints finished batches to disk and resumes from the checkpoint after a failure.
"""
from __future__ import annotations

import json
from pathlib import Path

from .schema import Snapshot
from .values import is_email, parse_date, parse_number


class RateLimited(Exception):
    def __init__(self, retry_after: float):
        super().__init__(f"429 retry after {retry_after}s")
        self.retry_after = retry_after


class ServerError(Exception):
    pass


class DryRunIncomplete(Exception):
    pass


class MockCRMAPI:
    def __init__(self, snapshot: Snapshot, failures: list | None = None, limit_per_window: int = 5,
                 window_s: float = 10.0, clock=None):
        self.snapshot = snapshot
        self.failures = list(failures or [])  # items: "429", "500", or None (= normal)
        self.limit, self.window = limit_per_window, window_s
        self.clock = clock or FakeClock()
        self.calls: list[float] = []
        self.requests = 0

    def validate_batch(self, ops: list[dict]) -> list[dict]:
        self.requests += 1
        if self.failures:
            f = self.failures.pop(0)
            if f == "429":
                raise RateLimited(2.0)
            if f == "500":
                raise ServerError("503 upstream unavailable")
        now = self.clock()
        self.calls = [t for t in self.calls if now - t < self.window]
        if len(self.calls) >= self.limit:
            raise RateLimited(round(self.window - (now - self.calls[0]), 3))
        self.calls.append(now)
        return [self._check(op) for op in ops]

    def _check(self, op: dict) -> dict:
        s = self.snapshot
        k = op["kind"]
        if k in ("create_record", "update_value"):
            if not is_email(op["email"]):
                return {"op_id": op["op_id"], "ok": False, "error": "INVALID_EMAIL"}
            vals = op["after"] if k == "create_record" else {op["property"]: op["after"]}
            for prop, v in vals.items():
                p = s.props.get(prop)
                if p is None:
                    return {"op_id": op["op_id"], "ok": False, "error": f"PROPERTY_DOESNT_EXIST {prop}"}
                if p["type"] == "enumeration":
                    parts = v.split(";") if p.get("field_type") == "checkbox" else [v]
                    if any(x not in s.option_values(prop) for x in parts):
                        return {"op_id": op["op_id"], "ok": False, "error": f"INVALID_OPTION {prop}"}
                elif p["type"] == "number" and not parse_number(v)[0]:
                    return {"op_id": op["op_id"], "ok": False, "error": f"INVALID_NUMBER {prop}"}
                elif p["type"] == "date" and parse_date(v)[2] != "iso":
                    return {"op_id": op["op_id"], "ok": False, "error": f"INVALID_DATE {prop}"}
            return {"op_id": op["op_id"], "ok": True}
        if k == "add_property":
            ok = op["property"] not in s.props
            return {"op_id": op["op_id"], "ok": ok, **({} if ok else {"error": "PROPERTY_EXISTS"})}
        if k == "add_lifecycle_rule":
            return {"op_id": op["op_id"], "ok": True}
        ok = op["property"] in s.props
        return {"op_id": op["op_id"], "ok": ok, **({} if ok else {"error": "PROPERTY_DOESNT_EXIST"})}


class FakeClock:
    def __init__(self, t: float = 0.0):
        self.t = t

    def __call__(self) -> float:
        return self.t

    def sleep(self, s: float) -> None:
        self.t += s


class DryRunner:
    def __init__(self, api: MockCRMAPI, policy: dict, checkpoint: Path, sleep=None, log=None):
        self.api, self.cfg, self.checkpoint = api, policy["dry_run"], Path(checkpoint)
        self.sleep = sleep or getattr(api.clock, "sleep", lambda s: None)
        self.log = log or (lambda e: None)
        self.slept = 0.0

    def _load(self) -> dict:
        if self.checkpoint.exists():
            return json.loads(self.checkpoint.read_text())
        return {"done_batches": [], "results": []}

    def run(self, ops: list[dict]) -> dict:
        state = self._load()
        size = self.cfg["batch_size"]
        batches = [ops[i:i + size] for i in range(0, len(ops), size)]
        resumed = len(state["done_batches"])
        if resumed:
            self.log({"event": "dry_run_resume", "batches_done": resumed, "batches_total": len(batches)})
        retries = 0
        for bi, batch in enumerate(batches):
            if bi in state["done_batches"]:
                continue
            for attempt in range(1, self.cfg["max_attempts"] + 1):
                try:
                    res = self.api.validate_batch(batch)
                    break
                except (RateLimited, ServerError) as exc:
                    retries += 1
                    delay = getattr(exc, "retry_after", None) or min(
                        self.cfg["max_delay_s"], self.cfg["base_delay_s"] * 2 ** (attempt - 1))
                    self.log({"event": "dry_run_retry", "batch": bi, "attempt": attempt, "error": type(exc).__name__,
                              "delay_s": delay})
                    if attempt == self.cfg["max_attempts"]:
                        self.checkpoint.write_text(json.dumps(state))
                        raise DryRunIncomplete(f"batch {bi} failed after {attempt} attempts; checkpoint saved")
                    self.sleep(delay)
                    self.slept += delay
            state["done_batches"].append(bi)
            state["results"].extend(res)
            self.checkpoint.write_text(json.dumps(state))
        errors = [r for r in state["results"] if not r["ok"]]
        return {"ops": len(ops), "batches": len(batches), "resumed_batches": resumed, "retries": retries,
                "api_requests": self.api.requests, "rejected": len(errors), "errors": errors[:20], "complete": True}
