"""Slice 3 approval: a named human approves the SHA-256 of review_bundle3.json; enforced in code.

review_bundle3.json lists the SHA-256 of every slice 3 file the reviewer sees (connector evidence, snapshot, schema diff,
memory reuse, coverage, diff3, review queue and packet), slice 2's review_bundle.json, the rig/*.py source, config/*.json,
vendor/VENDOR.sha256 and the memory store head. Rules:
  - named human from config/approvers.json; agent, model and service identities refused; approver max tier enforced
  - full 64-character hash matching the file on disk; --ack-items must equal the review item count
  - every listed file re-hashed at approval AND at apply, and slice 2's own reviewed files and vendored sources re-checked
  - approvals expire after approval_ttl_hours; blocked plans cannot be approved
  - at apply the live schema is re-read through the connector; if it differs from the reviewed snapshot, apply refuses
There is no auto-approve flag and no code path that applies without verify().
"""
from __future__ import annotations

import re
from datetime import datetime, timedelta
from pathlib import Path

from ccp.approval import ApprovalError, _is_agent
from ccp.util import parse_dt, read_json, sha256_file, sha256_obj, write_json
from cig import approval as a2

from . import ROOT, VENDOR

BUNDLE3 = "review_bundle3.json"
RUN_FILES3 = ["manifest3.json", "snapshot.json", "connector_evidence.json", "schema_diff.json", "memory_reuse.json", "proposals3.json",
              "coverage.json", "findings3.json", "diff3.json", "review_queue3.csv", "review_packet3.md", "memory_candidates.csv", "input.csv",
              "memory_overlay.json"]
RANK = {"low": 0, "medium": 1, "high": 2, "blocked": 99}


def source_files(root: Path = ROOT) -> list[str]:
    return sorted([f"rig/{p.name}" for p in (root / "rig").glob("*.py")] + [f"config/{p.name}" for p in (root / "config").glob("*.json")]
                  + ["vendor/VENDOR.sha256"])


def build(run_dir: Path, root: Path = ROOT, store_head: str = "") -> dict:
    run_dir = Path(run_dir)
    m3 = read_json(run_dir / "manifest3.json")
    files = {n: sha256_file(run_dir / n) for n in RUN_FILES3 if (run_dir / n).exists()}
    if m3.get("slice2_run_dir"):
        files["slice2/review_bundle.json"] = sha256_file(Path(m3["slice2_run_dir"]) / a2.BUNDLE)
    b = {"run_id": m3["run_id"], "risk_tier": m3["tier"], "review_items": m3["review_items"], "files": files,
         "sources": {n: sha256_file(root / n) for n in source_files(root)}, "memory_store_head": store_head,
         "snapshot_server_time": m3.get("snapshot_server_time", "")}
    write_json(run_dir / BUNDLE3, b)
    return b


def _check(run_dir: Path, root: Path) -> dict:
    b = read_json(run_dir / BUNDLE3)
    m3 = read_json(run_dir / "manifest3.json")
    for n, h in b["files"].items():
        p = (Path(m3["slice2_run_dir"]) / a2.BUNDLE) if n == "slice2/review_bundle.json" else run_dir / n
        if not p.exists() or sha256_file(p) != h:
            raise ApprovalError(f"reviewed file {n} changed or is missing; approval is void, re-run the plan")
    for n, h in b["sources"].items():
        if not (root / n).exists() or sha256_file(root / n) != h:
            raise ApprovalError(f"source or config {n} changed since the plan; approval is void, re-run the plan")
    if m3.get("slice2_run_dir"):
        a2._check_files(Path(m3["slice2_run_dir"]), VENDOR)
    return b


def approve(run_dir, sha256: str, approver: str, now: datetime, cfg3: dict, ack_items: int, root: Path = ROOT) -> dict:
    run_dir = Path(run_dir)
    approvers = cfg3["approvers"]
    if _is_agent(approver, approvers.get("blocked_identities", [])):
        raise ApprovalError(f"'{approver}' is an agent, model or service identity and can never approve")
    who = approvers.get("approvers", {}).get(approver)
    if not who:
        raise ApprovalError(f"unknown approver '{approver}'; approvers are named humans in config/approvers.json")
    if not re.fullmatch(r"[0-9a-f]{64}", sha256 or ""):
        raise ApprovalError("approval needs the full 64-character SHA-256 of review_bundle3.json")
    if sha256_file(run_dir / BUNDLE3) != sha256:
        raise ApprovalError("hash does not match review_bundle3.json on disk; review the current bundle and use its hash")
    b = _check(run_dir, root)
    if b["risk_tier"] == "blocked":
        raise ApprovalError("blocked plans cannot be approved; fix the blockers and re-plan")
    if RANK[b["risk_tier"]] > RANK[who["max_tier"]]:
        raise ApprovalError(f"{approver} may approve up to tier {who['max_tier']}, this plan is {b['risk_tier']}")
    if int(ack_items) != int(b["review_items"]):
        raise ApprovalError(f"--ack-items {ack_items} does not match the {b['review_items']} review items; read the queue first")
    rec = {"run_id": b["run_id"], "approver": approver, "name": who["name"], "bundle_sha256": sha256,
           "approved_at": now.strftime("%Y-%m-%dT%H:%M:%SZ"),
           "expires_at": (now + timedelta(hours=cfg3["policy3"]["approval_ttl_hours"])).strftime("%Y-%m-%dT%H:%M:%SZ")}
    write_json(run_dir / "approval3.json", rec)
    # the reviewed snapshot becomes the baseline that later schema diffs are measured against
    write_json(Path(cfg3["state_dir"]) / "schema_baseline.json",
               {"properties": read_json(run_dir / "snapshot.json")["properties"], "from_run": b["run_id"], "approved_by": approver})
    return rec


def verify(run_dir, now: datetime, cfg3: dict, root: Path = ROOT) -> dict:
    run_dir = Path(run_dir)
    p = run_dir / "approval3.json"
    if not p.exists():
        raise ApprovalError("no approval on file; a named human must approve review_bundle3.json first")
    rec = read_json(p)
    if now > parse_dt(rec["expires_at"]):
        raise ApprovalError("approval expired; re-plan and re-approve")
    if sha256_file(run_dir / BUNDLE3) != rec["bundle_sha256"]:
        raise ApprovalError("review_bundle3.json changed after approval; approval is void")
    _check(run_dir, root)
    return rec


def props_fingerprint(props: list[dict]) -> str:
    return sha256_obj(sorted(props, key=lambda p: p["name"]))
