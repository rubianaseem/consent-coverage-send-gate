"""Enforced human approval of the exact reviewed send plan. Adapted from my email-marketing-agent.

Rules enforced in code (each has a test or failure-suite scenario):
  - Only send_plan_bundle.json can be approved, and only when preflight found no blockers.
  - The approver must be named in config/approvers.json. Agent, model and service identities never approve.
  - The approver supplies the full SHA-256 shown by `agent.py show`. It must match the file on disk AND the hash
    this run generated. There is no flag or code path that approves without a hash.
  - The bundle lists the SHA-256 of the send plan, preflight report, drafts, review queue, audience spec and
    compiled SQL. Editing any one voids the approval.
  - Stale exports can't be approved or released. Approvals expire after approval_ttl_hours.
Release copies files into released/. The mock send reads only released/ (see esp_mock.py).
"""
from __future__ import annotations

import json
import re
import shutil
from datetime import datetime, timedelta
from pathlib import Path

from .audit import AuditLog, verify
from .util import parse_dt, sha256_file

BUNDLE = "send_plan_bundle.json"
NEXT_STEP = ("Manual: import released/send_plan_proposed.csv into your ESP as a static list (or keep it as the review "
             "record), build the email from released/drafts.json, send the seed rows first, and keep the ESP's own "
             "subscription, bounce and frequency filters on. This repo only sends to its mock ESP.")


class ApprovalError(Exception):
    pass


def manifest(run_dir: Path) -> dict:
    p = Path(run_dir) / "manifest.json"
    if not p.exists():
        raise ApprovalError("no manifest.json in run directory")
    return json.loads(p.read_text())


def snapshot_age_hours(m: dict, now: datetime) -> float | None:
    exported = parse_dt(m.get("exported_at"))
    return None if exported is None else round((now - exported).total_seconds() / 3600, 1)


def check_bundle(run_dir: Path, base: Path | None = None):
    base = base or run_dir
    b = json.loads((base / BUNDLE).read_text())
    for name, h in b["components"].items():
        p = base / name
        if not p.exists() or sha256_file(p) != h:
            raise ApprovalError(f"bundle component {name} changed or is missing; approval is void, re-run the planner")
    return b


def approve(run_dir, sha256: str, approver_id: str, now: datetime, approvers: dict, policy: dict) -> dict:
    run_dir = Path(run_dir)
    m = manifest(run_dir)
    art = m["artifacts"].get(BUNDLE)
    if not art:
        raise ApprovalError("run has no send plan bundle")
    if not art.get("approvable"):
        raise ApprovalError(f"plan is not approvable: {art.get('reason', 'preflight blockers')}")
    if (approver_id or "").strip().lower() in {b.lower() for b in approvers.get("blocked_identities", [])}:
        raise ApprovalError(f"'{approver_id}' is an agent/service identity and can never approve")
    who = approvers.get("approvers", {}).get(approver_id)
    if not who:
        raise ApprovalError(f"unknown approver '{approver_id}'")
    if BUNDLE not in who["artifacts"]:
        raise ApprovalError(f"approver '{approver_id}' may not approve {BUNDLE}")
    if not re.fullmatch(r"[0-9a-f]{64}", sha256 or ""):
        raise ApprovalError("approval needs the full 64-character SHA-256 shown by `agent.py show`")
    current = sha256_file(run_dir / BUNDLE)
    if sha256 != current:
        raise ApprovalError("hash does not match the bundle on disk; review the current files and use its hash")
    if current != art["sha256"]:
        raise ApprovalError("bundle differs from what this run generated; re-run the planner instead of editing outputs")
    check_bundle(run_dir)
    age = snapshot_age_hours(m, now)
    if age is None or age > policy["snapshot_max_age_hours"]:
        raise ApprovalError(f"export is {age} hours old (limit {policy['snapshot_max_age_hours']}); re-export and re-run")
    log = AuditLog(run_dir / "approvals.jsonl", clock=lambda: now)
    return log.append({"event": "approved", "artifact": BUNDLE, "sha256": sha256, "approver": approver_id,
                       "approver_name": who["name"], "run_id": m["run_id"],
                       "expires_at": (now + timedelta(hours=policy["approval_ttl_hours"])).strftime("%Y-%m-%dT%H:%M:%SZ")})


def latest_approval(run_dir: Path) -> dict:
    ap = Path(run_dir) / "approvals.jsonl"
    if not ap.exists():
        raise ApprovalError("send plan has not been approved")
    ok, why = verify(ap)
    if not ok:
        raise ApprovalError(f"approvals log failed verification: {why}")
    recs = [json.loads(x) for x in ap.read_text().splitlines() if x.strip()]
    mine = [r for r in recs if r.get("artifact") == BUNDLE and r.get("event") == "approved"]
    if not mine:
        raise ApprovalError("send plan has not been approved")
    return mine[-1]


def release(run_dir, now: datetime, policy: dict) -> Path:
    run_dir = Path(run_dir)
    m = manifest(run_dir)
    last = latest_approval(run_dir)
    current = sha256_file(run_dir / BUNDLE)
    if current != last["sha256"]:
        raise ApprovalError("bundle changed after approval (hash mismatch); approval is void")
    b = check_bundle(run_dir)
    if now > parse_dt(last["expires_at"]):
        raise ApprovalError("approval expired; review and approve again")
    age = snapshot_age_hours(m, now)
    if age is None or age > policy["snapshot_max_age_hours"]:
        raise ApprovalError(f"export is now {age} hours old; re-export and re-run before releasing")
    out = run_dir / "released"
    out.mkdir(exist_ok=True)
    for f in [BUNDLE, *b["components"]]:
        shutil.copyfile(run_dir / f, out / f)
        if sha256_file(out / f) != sha256_file(run_dir / f):
            raise ApprovalError("copy verification failed")
    (out / "release.json").write_text(json.dumps({
        "sha256": current, "approved_by": last["approver_name"], "approved_at": last["ts"],
        "expires_at": last["expires_at"], "released_at": now.strftime("%Y-%m-%dT%H:%M:%SZ"), "run_id": m["run_id"],
        "next_step": NEXT_STEP}, indent=2) + "\n")
    AuditLog(run_dir / "approvals.jsonl", clock=lambda: now).append(
        {"event": "released", "artifact": BUNDLE, "sha256": current, "run_id": m["run_id"]})
    return out


def verify_release(run_dir: Path, now: datetime, policy: dict) -> dict:
    """Checks the mock sender runs before touching the ESP."""
    run_dir = Path(run_dir)
    rel = run_dir / "released" / "release.json"
    if not rel.exists():
        raise ApprovalError("nothing released: approve and release the send plan first")
    r = json.loads(rel.read_text())
    last = latest_approval(run_dir)
    if r["sha256"] != last["sha256"] or sha256_file(run_dir / "released" / BUNDLE) != r["sha256"]:
        raise ApprovalError("released bundle does not match the approval")
    check_bundle(run_dir, run_dir / "released")
    if now > parse_dt(last["expires_at"]):
        raise ApprovalError("approval expired before send; review and approve again")
    return r
