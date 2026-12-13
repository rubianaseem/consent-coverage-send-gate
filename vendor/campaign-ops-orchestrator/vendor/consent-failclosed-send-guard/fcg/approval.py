"""Bundle-bound human approval and its verification. Adapted from my commit-evidence-calibration-guard.

review_bundle.json lists the SHA-256 of every file the reviewer is shown (guarded send plan, audience assignment,
guard report, unknown-value queue, reconciliation, alias proposals, review packet, slice 1's bundle) AND of the
validator source and config that produced them (fcg/*.py, cpo/preflight.py, config/*.json). Approval binds to the
SHA-256 of that bundle. Enforced in code:
  - named human from config/approvers.json; agent, model and service identities refused
  - the full 64-character hash, matching the bundle on disk and the hash this run recorded
  - every listed file re-hashed at approval AND at send: any edit, including to the validators, voids approval
  - the reviewer must state how many held contacts they reviewed (--ack-holds) and it must match
  - campaigns with blockers cannot be approved; approvals expire after approval_ttl_hours
There is no auto-approve flag.
"""
from __future__ import annotations

import json
import re
from datetime import datetime, timedelta
from pathlib import Path

from cpo.audit import AuditLog, verify
from cpo.util import parse_dt, sha256_file

ROOT = Path(__file__).resolve().parent.parent
BUNDLE = "review_bundle.json"
RUN_FILES = ["guarded_send_plan.csv", "audience_assignment.csv", "guard_report.json", "unknown_values.csv", "reconciliation.csv",
             "alias_proposals.json", "review_packet.md", "slice1/send_plan_bundle.json"]
SOURCE_FILES = ["fcg/values.py", "fcg/guard.py", "fcg/holdout.py", "fcg/lift.py", "fcg/proposals.py", "fcg/approval.py", "fcg/sender.py",
                "fcg/pipeline.py", "cpo/preflight.py", "config/flag_values.json", "config/sources.json", "config/holdout.json",
                "config/policy.json", "config/approvers.json"]


class ApprovalError(Exception):
    pass


def is_agent(approver_id: str, blocked: list[str]) -> bool:
    ident = "-".join(t for t in re.split(r"[^a-z0-9]+", (approver_id or "").lower()) if t)
    if not ident:
        return True
    padded = f"-{ident}-"
    return any(f"-{b}-" in padded for b in ("-".join(t for t in re.split(r"[^a-z0-9]+", x.lower()) if t) for x in blocked) if b)


def build_bundle(run_dir: Path, summary: dict) -> str:
    run_dir = Path(run_dir)
    b = {"bundle_version": "fcg.v1", **summary,
         "run_files": {f: sha256_file(run_dir / f) for f in RUN_FILES},
         "source_files": {f: sha256_file(ROOT / f) for f in SOURCE_FILES}}
    (run_dir / BUNDLE).write_text(json.dumps(b, indent=2, sort_keys=True) + "\n")
    return sha256_file(run_dir / BUNDLE)


def check_components(run_dir: Path) -> dict:
    run_dir = Path(run_dir)
    b = json.loads((run_dir / BUNDLE).read_text())
    for f, h in b["run_files"].items():
        p = run_dir / f
        if not p.exists() or sha256_file(p) != h:
            raise ApprovalError(f"{f} changed or is missing since the bundle was built; approval is void, re-run the plan")
    for f, h in b["source_files"].items():
        if sha256_file(ROOT / f) != h:
            raise ApprovalError(f"validator source or config {f} changed since review; approval is void, re-run the plan")
    return b


def approve(run_dir, sha256: str, approver_id: str, now: datetime, approvers: dict, ack_holds: int | None) -> dict:
    run_dir = Path(run_dir)
    m = json.loads((run_dir / "manifest.json").read_text())
    if is_agent(approver_id, approvers.get("blocked_identities", [])):
        raise ApprovalError(f"'{approver_id}' is an agent, model or service identity and can never approve")
    who = approvers.get("approvers", {}).get(approver_id)
    if not who:
        raise ApprovalError(f"unknown approver '{approver_id}'; approvers are named humans in config/approvers.json")
    if not re.fullmatch(r"[0-9a-f]{64}", sha256 or ""):
        raise ApprovalError("approval needs the full 64-character SHA-256 printed by `python agent.py show`")
    current = sha256_file(run_dir / BUNDLE)
    if sha256 != current:
        raise ApprovalError("hash does not match review_bundle.json on disk; review the current bundle and use its hash")
    if current != m["bundle_sha256"]:
        raise ApprovalError("review_bundle.json differs from what this run generated; re-run instead of editing outputs")
    b = check_components(run_dir)
    if b["blockers"]:
        raise ApprovalError(f"campaign has {len(b['blockers'])} blocker(s) ({', '.join(sorted({x['code'] for x in b['blockers']}))}); fix and re-run")
    if ack_holds is None or int(ack_holds) != b["held_contacts"]:
        raise ApprovalError(f"confirm you reviewed the held contacts: pass --ack-holds {b['held_contacts']} (see review_packet.md)")
    log = AuditLog(run_dir / "approvals.jsonl", clock=lambda: now)
    return log.append({"event": "approved", "bundle_sha256": sha256, "approver": approver_id, "approver_name": who["name"],
                       "run_id": m["run_id"], "ack_holds": int(ack_holds),
                       "expires_at": (now + timedelta(hours=approvers.get("approval_ttl_hours", 24))).strftime("%Y-%m-%dT%H:%M:%SZ")})


def verify_approval(run_dir, now: datetime) -> dict:
    run_dir = Path(run_dir)
    ap = run_dir / "approvals.jsonl"
    if not ap.exists():
        raise ApprovalError("not approved: run `python agent.py approve` with a named approver, the bundle hash and --ack-holds")
    ok, why = verify(ap)
    if not ok:
        raise ApprovalError(f"approvals log failed verification: {why}")
    recs = [json.loads(x) for x in ap.read_text().splitlines() if x.strip()]
    mine = [r for r in recs if r.get("event") == "approved"]
    if not mine:
        raise ApprovalError("not approved")
    last = mine[-1]
    m = json.loads((run_dir / "manifest.json").read_text())
    current = sha256_file(run_dir / BUNDLE)
    if current != last["bundle_sha256"] or current != m["bundle_sha256"]:
        raise ApprovalError("bundle changed after approval; approval is void")
    check_components(run_dir)
    if now > parse_dt(last["expires_at"]):
        raise ApprovalError("approval expired; review and approve again")
    return last
