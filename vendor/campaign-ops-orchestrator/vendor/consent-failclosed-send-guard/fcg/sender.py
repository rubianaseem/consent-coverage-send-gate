"""Mock send of an approved, guarded plan. Nothing here can send real email: cpo.esp_mock.MockESP has no network code.

Before the first row: verify_approval (bundle, every reviewed file and validator source re-hashed, TTL), then the
source freshness gate again against the sync manifest as it is NOW (an approval does not make a stale export fresh),
then a defence-in-depth check that no holdout or non-SEND contact is in the plan.
Idempotency key = sha256(campaign | email | variant) (cpo.esp_mock.idem_key); the hash-chained send_log.jsonl and
MockESP's own key store both stop double sends after a crash. 429 honours Retry-After, 5xx backs off exponentially,
and when the attempt budget runs out the run stops and can be resumed. The log stores pseudonymised addresses.
"""
from __future__ import annotations

import json
import os
import random
import time
from datetime import datetime
from pathlib import Path

from cpo.audit import AuditLog, verify
from cpo.esp_mock import ESPError, MockESP, idem_key
from cpo.util import pseudonym, read_plain_csv

from .approval import ApprovalError, verify_approval
from .guard import freshness


def _logged(path: Path) -> set[str]:
    if not path.exists():
        return set()
    ok, why = verify(path)
    if not ok:
        raise RuntimeError(f"send_log.jsonl failed verification ({why}); stop and investigate before resending")
    return {json.loads(x)["key"] for x in path.read_text().splitlines() if x.strip()}


def send(run_dir, now: datetime, esp: MockESP, sync_now: dict, sources_cfg: dict, policy: dict, sleep=time.sleep) -> dict:
    run_dir = Path(run_dir)
    verify_approval(run_dir, now)
    if sources_cfg.get("recheck_at_send", True):
        stale = freshness(sync_now, now, sources_cfg)
        if stale:
            raise ApprovalError("source sync failed the freshness gate at send time: " +
                                ", ".join(f"{s['source']} {s['code']}" for s in stale) + "; re-export, re-run and re-approve")
    m = json.loads((run_dir / "manifest.json").read_text())
    rows = read_plain_csv(run_dir / "guarded_send_plan.csv")
    arms = {r["contact_id"]: r["arm"] for r in read_plain_csv(run_dir / "audience_assignment.csv")}
    report = json.loads((run_dir / "guard_report.json").read_text())
    ok_ids = {d["contact_id"] for d in report["decisions"] if d["final_action"] == "SEND"}
    for r in rows:
        if r["row_type"] == "recipient" and (arms.get(r["contact_id"]) != "treatment" or r["contact_id"] not in ok_ids):
            raise ApprovalError(f"plan row {r['contact_id']} is not a treatment-arm SEND decision; refusing the whole send")
    salt = os.environ.get("CPO_TRACE_SALT", "demo-salt-not-secret")
    log_path = run_dir / "send_log.jsonl"
    done = _logged(log_path)
    log = AuditLog(log_path, clock=lambda: now)
    ep = policy["esp"]
    counts = {"rows": len(rows), "accepted": 0, "accepted_previously": 0, "skipped_logged": 0, "retries": 0, "stopped": False,
              "slept_seconds": 0.0}
    for row in rows:
        key = idem_key(m["campaign_id"], row["email"], row["variant"])
        if key in done:
            counts["skipped_logged"] += 1
            continue
        res = None
        for attempt in range(1, ep["attempts"] + 1):
            try:
                res = esp.schedule(key, row)
                break
            except ESPError as exc:
                counts["retries"] += 1
                if attempt == ep["attempts"]:
                    counts["stopped"] = True
                    AuditLog(run_dir / "send_events.jsonl", clock=lambda: now).append(
                        {"event": "send_stopped", "reason": str(exc), "after_rows": counts["accepted"]})
                    return counts
                d = exc.retry_after if exc.retry_after else min(ep["max_delay_seconds"], ep["base_delay_seconds"] * 2 ** (attempt - 1))
                d += random.uniform(0, d * 0.1)
                counts["slept_seconds"] += d
                sleep(d)
        status = "accepted" if res["status"] == "accepted" else "accepted_previously"
        counts[status] += 1
        log.append({"key": key, "status": status, "message_id": res["message_id"], "row_type": row["row_type"],
                    "contact_id": row["contact_id"], "address": pseudonym(row["email"], salt), "variant": row["variant"],
                    "scheduled_utc": row["scheduled_utc"]})
        done.add(key)
    return counts


def sent_contact_ids(run_dir) -> set[str]:
    p = Path(run_dir) / "send_log.jsonl"
    if not p.exists():
        return set()
    return {json.loads(x)["contact_id"] for x in p.read_text().splitlines() if x.strip() and json.loads(x).get("row_type") == "recipient"}
