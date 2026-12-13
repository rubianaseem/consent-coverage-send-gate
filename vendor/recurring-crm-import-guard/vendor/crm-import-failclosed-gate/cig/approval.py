"""Bundle-bound human approval for a plan, enforced in code. Adapted from my consent-failclosed-send-guard.

review_bundle.json lists the SHA-256 of every file the reviewer is shown (change plan, findings, diff, mapping, gate report,
review queue, registry queue, proposals, review packet, slice 1's bundle.json) AND of the validator source and config that
produced them (cig/*.py, ccp/VENDORED.sha256 which pins every slice 1 file, config/*.json, slice1/config/*.json, the approved
registry overlay if any). Approval binds to the SHA-256 of review_bundle.json. Enforced in code:
  - named human from config/approvers.json; agent, model and service identities refused
  - the full 64-character hash, matching the bundle on disk and the one this run recorded
  - every listed file re-hashed at approval AND at apply: editing a reviewed file or a validator voids approval
  - the reviewer states how many review items they read (--ack-items) and it must match
  - blocked plans cannot be approved; approvers have a max tier; approvals expire after 24h; a stale snapshot refuses
There is no auto-approve flag and no code path that applies without verify_approval().
"""
from __future__ import annotations

import json
import re
from datetime import datetime, timedelta
from pathlib import Path

from ccp.approval import ApprovalError, _is_agent, snapshot_age_hours
from ccp.audit import AuditLog, verify
from ccp.util import iso, parse_dt, read_json, sha256_file, write_json

ROOT = Path(__file__).resolve().parent.parent
BUNDLE = "review_bundle.json"
RUN_FILES = ["bundle.json", "change_plan.md", "findings.json", "risk.json", "review_queue.csv", "diff.json", "dry_run.json", "mapping.json",
             "gate_report.json", "registry_queue.csv", "proposals.json", "review_packet.md"]
CONFIG_FILES = ["config/header_vocab.json", "config/picklist_registry.json", "config/blank_semantics.json", "config/policy_v2.json",
                "config/approvers.json", "slice1/config/policy.json", "slice1/config/header_synonyms.json", "slice1/config/picklist_aliases.json",
                "ccp/VENDORED.sha256"]
RANK = {"low": 0, "medium": 1, "high": 2}


def source_files(root: Path = ROOT) -> list[str]:
    return sorted(f"cig/{p.name}" for p in (root / "cig").glob("*.py")) + CONFIG_FILES


def build_bundle(run_dir: Path, root: Path = ROOT, overlay_path: Path | None = None) -> dict:
    run_dir = Path(run_dir)
    m = read_json(run_dir / "manifest.json")
    risk = read_json(run_dir / "risk.json")
    files = {n: sha256_file(run_dir / n) for n in RUN_FILES if (run_dir / n).exists()}
    src = {n: sha256_file(root / n) for n in source_files(root)}
    if overlay_path and Path(overlay_path).exists():
        src["registry_overlay"] = sha256_file(overlay_path)
    items = max(0, len((run_dir / "review_queue.csv").read_text(encoding="utf-8").splitlines()) - 1)
    b = {"run_id": m["run_id"], "kind": m["kind"], "risk_tier": risk["tier"], "snapshot_exported_at": m["exported_at"],
         "slice1_bundle_sha256": m["bundle_sha256"], "review_items": items, "files": files, "sources": src,
         "overlay_path": str(overlay_path) if overlay_path else ""}
    write_json(run_dir / BUNDLE, b)
    return b


def _check_files(run_dir: Path, root: Path) -> dict:
    b = read_json(run_dir / BUNDLE)
    for n, h in b["files"].items():
        p = run_dir / n
        if not p.exists() or sha256_file(p) != h:
            raise ApprovalError(f"reviewed file {n} changed or is missing; approval is void, re-run the plan")
    for n, h in b["sources"].items():
        p = Path(b["overlay_path"]) if n == "registry_overlay" else root / n
        if not p.exists() or sha256_file(p) != h:
            raise ApprovalError(f"validator source or config {n} changed since the plan; approval is void, re-run the plan")
    if sha256_file(run_dir / "bundle.json") != b["slice1_bundle_sha256"]:
        raise ApprovalError("slice 1 bundle.json changed; approval is void")
    return b


def approve(run_dir, sha256: str, approver_id: str, now: datetime, approvers: dict, policy2: dict, ack_items: int | None,
            root: Path = ROOT) -> dict:
    run_dir = Path(run_dir)
    m = read_json(run_dir / "manifest.json")
    if _is_agent(approver_id, approvers.get("blocked_identities", [])):
        raise ApprovalError(f"'{approver_id}' is an agent, model or service identity and can never approve")
    who = approvers.get("approvers", {}).get(approver_id)
    if not who:
        raise ApprovalError(f"unknown approver '{approver_id}'; approvers are named humans in config/approvers.json")
    if not re.fullmatch(r"[0-9a-f]{64}", sha256 or ""):
        raise ApprovalError("approval needs the full 64-character SHA-256 printed by `agent.py show`")
    if sha256 != sha256_file(run_dir / BUNDLE):
        raise ApprovalError("hash does not match review_bundle.json on disk; review the current bundle and use its hash")
    b = _check_files(run_dir, root)
    if b["risk_tier"] == "blocked":
        raise ApprovalError("plan is BLOCKED; fix the blockers in findings.json and re-plan. Nobody can approve it")
    if RANK[b["risk_tier"]] > RANK[who["max_tier"]]:
        raise ApprovalError(f"{who['name']} may approve up to {who['max_tier']}; this plan is {b['risk_tier']}")
    if ack_items is None or int(ack_items) != b["review_items"]:
        raise ApprovalError(f"state how many review items you read with --ack-items; this plan has {b['review_items']}")
    age = snapshot_age_hours(m, now)
    if age is None or age > 24 or age < -1:
        raise ApprovalError(f"snapshot age {age}h is outside the 24h limit; re-export and re-plan")
    log = AuditLog(run_dir / "approvals.jsonl", clock=lambda: now)
    return log.append({"event": "approved", "sha256": sha256, "approver": approver_id, "approver_name": who["name"], "run_id": m["run_id"],
                       "risk_tier": b["risk_tier"], "acked_items": b["review_items"],
                       "expires_at": iso(now + timedelta(hours=policy2["approval_ttl_hours"]))})


def verify_approval(run_dir, now: datetime, root: Path = ROOT) -> dict:
    run_dir = Path(run_dir)
    m = read_json(run_dir / "manifest.json")
    ap = run_dir / "approvals.jsonl"
    if not ap.exists():
        raise ApprovalError("not approved: run `agent.py approve` with a named approver, the bundle hash and --ack-items")
    ok, why = verify(ap)
    if not ok:
        raise ApprovalError(f"approvals log failed verification: {why}")
    recs = [json.loads(x) for x in ap.read_text().splitlines() if x.strip()]
    mine = [r for r in recs if r.get("event") == "approved"]
    if not mine:
        raise ApprovalError("not approved")
    last = mine[-1]
    if sha256_file(run_dir / BUNDLE) != last["sha256"]:
        raise ApprovalError("bundle changed after approval; approval is void")
    _check_files(run_dir, root)
    if now > parse_dt(last["expires_at"]):
        raise ApprovalError("approval expired; review and approve again")
    age = snapshot_age_hours(m, now)
    if age is None or age > 24:
        raise ApprovalError(f"snapshot is now {age}h old; re-export and re-plan before applying")
    return last
