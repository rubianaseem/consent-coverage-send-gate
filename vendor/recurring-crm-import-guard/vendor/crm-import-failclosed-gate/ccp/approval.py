"""Enforced human approval, bound to a SHA-256 of the change bundle. Adapted from my hubspot-admin-agent.

Enforced in code (each rule has a test or failure-suite scenario):
  - The approver must be a named human in config/approvers.json. Agent, model and service identities are refused.
  - The approver supplies the full 64-character SHA-256 of bundle.json. It must match the file on disk and the
    hash recorded when the run was generated; every component listed in the bundle must be unchanged.
  - Blocked bundles cannot be approved. An approver may only approve up to their max_tier.
  - Stale snapshots (older than snapshot_max_age_hours) cannot be approved or applied.
  - Approvals expire after approval_ttl_hours and live in a hash-chained approvals.jsonl.
There is no auto-approve flag and no code path that applies a change without verify_approval() passing.
"""
from __future__ import annotations

import json
import re
from datetime import datetime, timedelta
from pathlib import Path

from .audit import AuditLog, verify
from .util import iso, parse_dt, read_json, sha256_file

RANK = {"low": 0, "medium": 1, "high": 2}


class ApprovalError(Exception):
    pass


def _is_agent(approver_id: str, blocked: list[str]) -> bool:
    toks = set(re.split(r"[^a-z0-9]+", (approver_id or "").lower()))
    return bool(toks & {b.lower() for b in blocked}) or not (approver_id or "").strip()


def check_bundle(run_dir: Path) -> dict:
    b = read_json(run_dir / "bundle.json")
    for name, h in b["components"].items():
        p = run_dir / name
        if not p.exists() or sha256_file(p) != h:
            raise ApprovalError(f"bundle component {name} changed or is missing; approval is void, re-run the plan")
    return b


def snapshot_age_hours(manifest: dict, now: datetime) -> float | None:
    exp = parse_dt(manifest.get("exported_at"))
    return None if exp is None else round((now - exp).total_seconds() / 3600, 2)


def approve(run_dir, sha256: str, approver_id: str, now: datetime, approvers: dict, policy: dict) -> dict:
    run_dir = Path(run_dir)
    m = read_json(run_dir / "manifest.json")
    if _is_agent(approver_id, approvers.get("blocked_identities", [])):
        raise ApprovalError(f"'{approver_id}' is an agent, model or service identity and can never approve")
    who = approvers.get("approvers", {}).get(approver_id)
    if not who:
        raise ApprovalError(f"unknown approver '{approver_id}'; approvers are named humans in config/approvers.json")
    if not re.fullmatch(r"[0-9a-f]{64}", sha256 or ""):
        raise ApprovalError("approval needs the full 64-character SHA-256 printed by `agent.py show`")
    current = sha256_file(run_dir / "bundle.json")
    if sha256 != current:
        raise ApprovalError("hash does not match bundle.json on disk; review the current bundle and use its hash")
    if current != m["bundle_sha256"]:
        raise ApprovalError("bundle.json differs from what this run generated; re-run instead of editing outputs")
    b = check_bundle(run_dir)
    tier = b["risk_tier"]
    if tier == "blocked":
        raise ApprovalError("bundle is BLOCKED; fix the blockers in findings.json and re-plan. Nobody can approve it")
    if RANK[tier] > RANK[who["max_tier"]]:
        raise ApprovalError(f"{who['name']} may approve up to {who['max_tier']}; this bundle is {tier}")
    age = snapshot_age_hours(m, now)
    if age is None or age > policy["snapshot_max_age_hours"] or age < -1:
        raise ApprovalError(f"snapshot age {age}h is outside the {policy['snapshot_max_age_hours']}h limit; re-export and re-plan")
    log = AuditLog(run_dir / "approvals.jsonl", clock=lambda: now)
    return log.append({"event": "approved", "sha256": sha256, "approver": approver_id, "approver_name": who["name"],
                       "run_id": m["run_id"], "risk_tier": tier,
                       "expires_at": iso(now + timedelta(hours=policy["approval_ttl_hours"]))})


def verify_approval(run_dir, now: datetime, policy: dict) -> dict:
    run_dir = Path(run_dir)
    m = read_json(run_dir / "manifest.json")
    ap = run_dir / "approvals.jsonl"
    if not ap.exists():
        raise ApprovalError("not approved: run `agent.py approve` with a named approver and the bundle hash")
    ok, why = verify(ap)
    if not ok:
        raise ApprovalError(f"approvals log failed verification: {why}")
    recs = [json.loads(x) for x in ap.read_text().splitlines() if x.strip()]
    mine = [r for r in recs if r.get("event") == "approved"]
    if not mine:
        raise ApprovalError("not approved")
    last = mine[-1]
    current = sha256_file(run_dir / "bundle.json")
    if current != last["sha256"] or current != m["bundle_sha256"]:
        raise ApprovalError("bundle changed after approval; approval is void")
    check_bundle(run_dir)
    if now > parse_dt(last["expires_at"]):
        raise ApprovalError("approval expired; review and approve again")
    age = snapshot_age_hours(m, now)
    if age is None or age > policy["snapshot_max_age_hours"]:
        raise ApprovalError(f"snapshot is now {age}h old; re-export and re-plan before applying")
    return last
