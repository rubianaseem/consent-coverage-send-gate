"""Mock ESP and the idempotent send executor. Nothing here can send real email: MockESP has no network code.

Idempotency is enforced twice, the way a real integration should do it:
  1. send_log.jsonl (hash-chained, append-only) records every accepted row; a resumed run skips logged keys.
  2. MockESP keeps its own idempotency store (like an Idempotency-Key header). If the process dies after the ESP
     accepted a row but before the log line was written, the retry gets `duplicate` back, not a second send.
The key is sha256(campaign_id | email | variant), so re-running the same approved plan can never double send.
429s honour Retry-After; 5xx use exponential backoff; after the attempt budget the run stops and can be resumed.
"""
from __future__ import annotations

import json
import random
import time
from datetime import datetime
from pathlib import Path

from .util import read_plain_csv
from .approval import BUNDLE, verify_release
from .audit import AuditLog, verify
from .util import sha256_bytes


class ESPError(Exception):
    def __init__(self, status: int, retry_after: float | None = None):
        super().__init__(f"esp_status_{status}")
        self.status = status
        self.retry_after = retry_after


class SimulatedCrash(Exception):
    pass


class MockESP:
    """In-process fake. `faults` is a list consumed one per call: 429, 503, 'crash_after_accept' or None."""

    def __init__(self, state_path: Path, faults: list | None = None):
        self.state_path = Path(state_path)
        self.faults = list(faults or [])
        self.calls = 0
        self.state = json.loads(self.state_path.read_text()) if self.state_path.exists() else {"accepted": {}}

    def _save(self):
        self.state_path.parent.mkdir(parents=True, exist_ok=True)
        self.state_path.write_text(json.dumps(self.state, indent=1, sort_keys=True))

    @property
    def unique_accepted(self) -> int:
        return len(self.state["accepted"])

    def schedule(self, key: str, row: dict) -> dict:
        self.calls += 1
        fault = self.faults.pop(0) if self.faults else None
        if fault == 429:
            raise ESPError(429, retry_after=2.0)
        if fault == 503:
            raise ESPError(503)
        if key in self.state["accepted"]:
            return {"status": "duplicate", "message_id": self.state["accepted"][key]}
        mid = "msg_" + key[:12]
        self.state["accepted"][key] = mid
        self._save()
        if fault == "crash_after_accept":
            raise SimulatedCrash("process died after the ESP accepted the row")
        return {"status": "accepted", "message_id": mid}


def idem_key(campaign_id: str, email: str, variant: str) -> str:
    return sha256_bytes(f"{campaign_id}|{email}|{variant}".encode())[:32]


def _logged_keys(path: Path) -> set[str]:
    if not path.exists():
        return set()
    ok, why = verify(path)
    if not ok:
        raise RuntimeError(f"send_log.jsonl failed verification ({why}); stop and investigate before resending")
    return {json.loads(x)["key"] for x in path.read_text().splitlines() if x.strip()}


def send(run_dir, now: datetime, policy: dict, esp: MockESP, sleep=time.sleep) -> dict:
    """Schedule every released row on the mock ESP exactly once. Returns counts."""
    run_dir = Path(run_dir)
    verify_release(run_dir, now, policy)
    bundle = json.loads((run_dir / "released" / BUNDLE).read_text())
    rows = read_plain_csv(run_dir / "released" / "send_plan_proposed.csv")
    log_path = run_dir / "send_log.jsonl"
    done = _logged_keys(log_path)
    log = AuditLog(log_path, clock=lambda: now)
    ep = policy["esp"]
    counts = {"rows": len(rows), "accepted": 0, "accepted_previously": 0, "skipped_logged": 0, "retries": 0,
              "stopped": False, "slept_seconds": 0.0}
    for row in rows:
        key = idem_key(bundle["campaign_id"], row["email"], row["variant"])
        if key in done:
            counts["skipped_logged"] += 1
            continue
        for attempt in range(1, ep["attempts"] + 1):
            try:
                res = esp.schedule(key, row)
                break
            except ESPError as exc:
                counts["retries"] += 1
                if attempt == ep["attempts"]:
                    counts["stopped"] = True
                    log_event = {"event": "send_stopped", "reason": str(exc), "after_rows": counts["accepted"]}
                    AuditLog(run_dir / "send_events.jsonl", clock=lambda: now).append(log_event)
                    return counts
                d = exc.retry_after if exc.retry_after else min(ep["max_delay_seconds"], ep["base_delay_seconds"] * 2 ** (attempt - 1))
                d += random.uniform(0, d * 0.1)
                counts["slept_seconds"] += d
                sleep(d)
        status = "accepted" if res["status"] == "accepted" else "accepted_previously"
        counts[status] += 1
        log.append({"key": key, "status": status, "message_id": res["message_id"], "row_type": row["row_type"],
                    "contact_id": row["contact_id"], "variant": row["variant"], "scheduled_utc": row["scheduled_utc"]})
        done.add(key)
    return counts
