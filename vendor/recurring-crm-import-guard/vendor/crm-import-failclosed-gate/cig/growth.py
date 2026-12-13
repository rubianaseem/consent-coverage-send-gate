"""Reviewed registry growth from the review queue. Proposals are never auto-applied.

Flow: plan writes registry_queue.csv (unrecognised picklist values, counted) -> optional proposals (hints or a validated model
list, never applied) -> a person writes a registry diff with `agent.py registry-diff` (naming the queue ids and the option each
means) -> a NAMED human approves the diff by its full SHA-256 -> `registry-apply` writes the overlay. The overlay is loaded by the
next plan, listed in that plan's review_bundle.json, and every entry carries 'reviewer:<id>:<date>' as its source.
Refused: consent-type properties, options that do not exist, a key that already maps to a different option, quarantined values,
agent identities, a changed diff, an expired approval, a registry that moved since the diff was made.
"""
from __future__ import annotations

import csv
import re
from datetime import datetime, timedelta
from pathlib import Path

from ccp.approval import ApprovalError, _is_agent
from ccp.audit import AuditLog, verify
from ccp.util import iso, parse_dt, read_json, sha256_file, sha256_obj, write_json

from .registry import load_registry, norm_cell

ROOT = Path(__file__).resolve().parent.parent


def read_queue(path) -> list[dict]:
    with open(path, newline="", encoding="utf-8") as fh:
        rows = list(csv.DictReader(fh))
    for r in rows:
        r["eligible"] = r["eligible"] == "yes"
        r["count"] = int(r["count"])
    return rows


def make_diff(queue_path, picks: dict[str, str], proposer: str, now: datetime, snapshot, registry: dict, base_registry_sha: str) -> dict:
    """picks: queue id -> option value. Raises ApprovalError for anything that must not become a registry key."""
    queue = {q["id"]: q for q in read_queue(queue_path)}
    entries = []
    for qid, option in sorted(picks.items()):
        q = queue.get(qid)
        if q is None:
            raise ApprovalError(f"queue id {qid} not found")
        if not q["eligible"] or q["property"] in registry["consent"]:
            raise ApprovalError(f"{qid}: {q['note'] or 'not eligible'}; it cannot become a registry key")
        if option not in snapshot.option_values(q["property"]):
            raise ApprovalError(f"{qid}: '{option}' is not an option on {q['property']}")
        cur = registry["keys"].get(q["property"], {}).get(q["key"])
        if cur and cur["option"] != option:
            raise ApprovalError(f"{qid}: key already maps to {cur['option']}; conflicting change refused")
        entries.append({"queue_id": qid, "prop": q["property"], "key": q["key"], "option": option,
                        "source": f"reviewer:{proposer}:{now.strftime('%Y-%m-%d')}"})
    return {"created_at": iso(now), "proposed_by": proposer, "base_registry_sha256": base_registry_sha, "entries": entries}


def approve_diff(diff_path, sha256: str, approver_id: str, now: datetime, approvers: dict, policy2: dict) -> dict:
    diff_path = Path(diff_path)
    if _is_agent(approver_id, approvers.get("blocked_identities", [])):
        raise ApprovalError(f"'{approver_id}' is an agent, model or service identity and can never approve")
    who = approvers.get("approvers", {}).get(approver_id)
    if not who:
        raise ApprovalError(f"unknown approver '{approver_id}'")
    if not re.fullmatch(r"[0-9a-f]{64}", sha256 or "") or sha256 != sha256_file(diff_path):
        raise ApprovalError("approval needs the full SHA-256 of the registry diff file on disk")
    log = AuditLog(diff_path.with_suffix(".approvals.jsonl"), clock=lambda: now)
    return log.append({"event": "registry_diff_approved", "sha256": sha256, "approver": approver_id, "approver_name": who["name"],
                       "expires_at": iso(now + timedelta(hours=policy2["registry_diff_ttl_hours"]))})


def apply_diff(diff_path, overlay_path, now: datetime, base_registry_sha: str, snapshot, registry: dict) -> dict:
    diff_path, overlay_path = Path(diff_path), Path(overlay_path)
    ap = diff_path.with_suffix(".approvals.jsonl")
    if not ap.exists():
        raise ApprovalError("registry diff is not approved")
    ok, why = verify(ap)
    if not ok:
        raise ApprovalError(f"approvals log failed verification: {why}")
    import json
    last = [json.loads(x) for x in ap.read_text().splitlines() if x.strip()][-1]
    if last["sha256"] != sha256_file(diff_path):
        raise ApprovalError("registry diff changed after approval; approval is void")
    if now > parse_dt(last["expires_at"]):
        raise ApprovalError("registry diff approval expired")
    diff = read_json(diff_path)
    if diff["base_registry_sha256"] != base_registry_sha:
        raise ApprovalError("registry file changed since the diff was made; re-create the diff")
    consent = registry["consent"]
    ov = read_json(overlay_path) if overlay_path.exists() else {"entries": [], "applied_diffs": []}
    if last["sha256"] in ov["applied_diffs"]:
        return {"applied": 0, "note": "diff already applied (idempotent)"}
    for e in diff["entries"]:
        if e["prop"] in consent or e["option"] not in snapshot.option_values(e["prop"]):
            raise ApprovalError(f"entry {e['queue_id']} is no longer valid; refusing the whole diff")
    seen = {(e["prop"], norm_cell(e["key"])): e for e in ov["entries"]}
    added = 0
    for e in diff["entries"]:
        k = (e["prop"], norm_cell(e["key"]))
        if k in seen and seen[k]["option"] != e["option"]:
            raise ApprovalError(f"entry {e['queue_id']} conflicts with an earlier overlay entry")
        if k not in seen:
            ov["entries"].append({kk: e[kk] for kk in ("prop", "key", "option", "source")} | {"approved_by": last["approver"], "diff_sha256": last["sha256"]})
            added += 1
    ov["applied_diffs"].append(last["sha256"])
    write_json(overlay_path, ov)
    return {"applied": added, "approved_by": last["approver"]}


def base_registry_sha(root: Path = ROOT) -> str:
    return sha256_file(root / "config" / "picklist_registry.json")


__all__ = ["make_diff", "approve_diff", "apply_diff", "read_queue", "base_registry_sha", "load_registry", "sha256_obj"]
