"""Plan, approve, execute. Planning and execution are separate steps with separate inputs.

  plan      slice 2's guard (vendored) on the exports + the send-time coverage gate on accepted T0 reads. Writes the
            reviewed files and a bundle whose SHA-256 the human approves. Nothing is sent.
  approve   a named human from config/approvers.json, the full 64-character bundle hash, and the number of recipients
            they agree to send to. Agent/model/service identities are refused. 24 h expiry. No auto-approve flag exists.
  execute   re-verifies the approval (every reviewed file and every source file re-hashed), re-reads Salesforce Lead and
            Contact, the inclusion segment and HubSpot opt-outs at send time, and can only REMOVE recipients from the
            approved list. If any send-time read is not accepted, nothing is sent. Anyone not in the approved list is
            refused even if a caller passes them in. Sends go to slice 1's MockESP (no network code): idempotency key
            per contact, 429 Retry-After, 5xx backoff, resumable, hash-chained execution log with pseudonymised addresses.
"""
from __future__ import annotations

import csv
import json
import os
import random
import re
from datetime import datetime, timedelta
from pathlib import Path

from . import ROOT, F2, S3
from .connectors4 import accepted as reads_ok
from . import coverage_gate as cg
from cpo.audit import AuditLog, verify  # noqa: E402
from cpo.esp_mock import ESPError, MockESP, idem_key  # noqa: E402
from cpo.util import parse_dt, pseudonym, sha256_bytes, sha256_file  # noqa: E402
from fcg.approval import is_agent  # noqa: E402
from fcg.guard import evaluate as s2_evaluate  # noqa: E402

BUNDLE = "release_bundle.json"
RUN_FILES = ["release_plan.json", "recipients_private.csv", "coverage_evidence.json", "sync_gap_report.csv", "release_review.md"]
S2V = S3 / "vendor" / "consent-failclosed-send-guard"
SOURCE_FILES = {"ops4/release.py": ROOT, "ops4/coverage_gate.py": ROOT, "ops4/connectors4.py": ROOT, "config/coverage_policy.json": ROOT,
                "config/approvers.json": ROOT, "rig/coverage.py": F2, "fcg/guard.py": S2V, "fcg/values.py": S2V}


class ReleaseError(Exception):
    pass


def _cfg(name):
    return json.loads((ROOT / "config" / name).read_text())


def _salt():
    return os.environ.get("OPS4_PII_SALT", "demo-salt-not-secret")


def _fmt(dt: datetime) -> str:
    return dt.strftime("%Y-%m-%dT%H:%M:%SZ")


def plan(run_dir, campaign_id: str, world: dict, subscription_type: str, as_of: datetime, registry: dict, sources_cfg: dict,
         reads: dict, registry_label: str = "") -> dict:
    run_dir = Path(run_dir)
    if run_dir.exists() and any(run_dir.iterdir()):
        raise ReleaseError(f"{run_dir} is not empty; use a fresh run folder")
    run_dir.mkdir(parents=True, exist_ok=True)
    pol = _cfg("coverage_policy.json")
    g = s2_evaluate(world, subscription_type, as_of, registry, sources_cfg)
    inputs, why = cg.inputs_from_reads(reads, pol["required_reads"])
    cov = cg.evaluate(world["contacts"], inputs, why, pol)
    salt = _salt()
    rec, priv = [], []
    for c in world["contacts"]:
        cid = c["contact_id"]
        s2 = g["decisions"][cid]
        cv = cov["decisions"][cid]
        final = cg.combine(s2["action"], cv["action"])
        if g["blockers"]:
            final = "HOLD"
        rec.append({"contact_id": cid, "address": pseudonym(c.get("email", ""), salt), "slice2_action": s2["action"], "slice2_codes": s2["codes"],
                    "coverage_action": cv["action"], "coverage_codes": cv["codes"], "syncing": cv["syncing"], "final_action": final})
        priv.append({"contact_id": cid, "email": c.get("email", "")})
    counts = {a: sum(r["final_action"] == a for r in rec) for a in ("SEND", "HOLD", "SUPPRESS")}
    moved = [r["contact_id"] for r in rec if r["slice2_action"] == "SEND" and r["final_action"] != "SEND"]
    pl = {"plan_version": "ops4.release.v1", "campaign_id": campaign_id, "subscription_type": subscription_type, "as_of": _fmt(as_of),
          "registry_version": registry.get("registry_version"), "registry_sha256": sha256_bytes(json.dumps(registry, sort_keys=True).encode()),
          "registry_label": registry_label, "campaign_blockers": g["blockers"], "coverage_verified": cov["verified"],
          "coverage_reason": cov["reason"], "counts": counts, "slice2_send_moved_by_coverage": moved, "recipients": rec}
    (run_dir / "release_plan.json").write_text(json.dumps(pl, indent=1, sort_keys=True) + "\n")
    with open(run_dir / "recipients_private.csv", "w", newline="") as fh:
        w = csv.DictWriter(fh, ["contact_id", "email"])
        w.writeheader()
        w.writerows(priv)
    (run_dir / "coverage_evidence.json").write_text(json.dumps({k: v.evidence() | {"records": len(v.data or [])} for k, v in reads.items()},
                                                               indent=1, sort_keys=True) + "\n")
    with open(run_dir / "sync_gap_report.csv", "w", newline="") as fh:
        w = csv.DictWriter(fh, ["contact_id", "code", "severity", "detail", "fix"])
        w.writeheader()
        w.writerows(cov["gaps"])
    lines = ["# Release review (read, then approve with the hash printed by the plan step)", "",
             f"Campaign `{campaign_id}`, subscription type {subscription_type}, planned at {_fmt(as_of)}. SYNTHETIC DATA.",
             f"Coverage reads verified: {cov['verified']}{' (' + cov['reason'] + ')' if cov['reason'] else ''}",
             f"Campaign blockers from slice 2: {len(g['blockers'])}", "",
             f"SEND {counts['SEND']} | HOLD {counts['HOLD']} | SUPPRESS {counts['SUPPRESS']}", "",
             f"Slice 2 would have sent these, the coverage gate stopped them: {', '.join(moved) or 'none'}", "",
             "| contact | slice 2 | coverage | final | syncing | codes |", "|---|---|---|---|---|---|"]
    for r in rec:
        lines.append(f"| {r['contact_id']} | {r['slice2_action']} | {r['coverage_action']} | {r['final_action']} | {r['syncing']} | "
                     f"{', '.join(r['slice2_codes'] + r['coverage_codes'])} |")
    lines += ["", "Approving means: send to the SEND rows only. Execution re-reads Salesforce and HubSpot and can only remove rows."]
    (run_dir / "release_review.md").write_text("\n".join(lines) + "\n")
    bundle = {"bundle_version": "ops4.release.v1", "send_count": counts["SEND"], "run_files": {f: sha256_file(run_dir / f) for f in RUN_FILES},
              "source_files": {f: sha256_file(base / f) for f, base in SOURCE_FILES.items()}}
    (run_dir / BUNDLE).write_text(json.dumps(bundle, indent=1, sort_keys=True) + "\n")
    AuditLog(run_dir / "audit.jsonl", clock=lambda: as_of).append({"event": "planned", "counts": counts, "coverage_verified": cov["verified"],
                                                                   "bundle_sha256": sha256_file(run_dir / BUNDLE)})
    return {"review_sha256": sha256_file(run_dir / BUNDLE), "counts": counts, "moved": moved, "gaps": cov["gaps"],
            "verified": cov["verified"], "blockers": g["blockers"]}


def _components(run_dir: Path) -> dict:
    b = json.loads((run_dir / BUNDLE).read_text())
    for f, h in b["run_files"].items():
        if not (run_dir / f).exists() or sha256_file(run_dir / f) != h:
            raise ReleaseError(f"{f} changed since review; approval is void")
    for f, h in b["source_files"].items():
        if sha256_file(SOURCE_FILES[f] / f) != h:
            raise ReleaseError(f"source or policy {f} changed since review; approval is void")
    return b


def approve(run_dir, sha256: str, approver_id: str, now: datetime, ack_send_count) -> dict:
    run_dir = Path(run_dir)
    ap = _cfg("approvers.json")
    if is_agent(approver_id or "", ap["blocked_identities"]):
        raise ReleaseError(f"'{approver_id}' is an agent, model or service identity and can never approve")
    who = ap["approvers"].get(approver_id)
    if not who:
        raise ReleaseError(f"unknown approver '{approver_id}'; approvers are named humans in config/approvers.json")
    if not re.fullmatch(r"[0-9a-f]{64}", sha256 or ""):
        raise ReleaseError("approval needs the full 64-character SHA-256 of release_bundle.json")
    if sha256_file(run_dir / BUNDLE) != sha256:
        raise ReleaseError("hash does not match the bundle on disk; review the current files and use their hash")
    b = _components(run_dir)
    pl = json.loads((run_dir / "release_plan.json").read_text())
    if pl["campaign_blockers"]:
        raise ReleaseError("slice 2 reported campaign blockers; fix the sources and re-plan")
    if not pl["coverage_verified"]:
        raise ReleaseError("coverage reads were not verified at plan time; nothing can be approved")
    if ack_send_count is None or int(ack_send_count) != b["send_count"]:
        raise ReleaseError(f"confirm the number of recipients you reviewed: pass --ack-send-count {b['send_count']}")
    return AuditLog(run_dir / "approvals.jsonl", clock=lambda: now).append(
        {"event": "release_approved", "bundle_sha256": sha256, "approver": approver_id, "approver_name": who["name"], "send_count": b["send_count"],
         "expires_at": _fmt(now + timedelta(hours=ap["approval_ttl_hours"]))})


def verify_approval(run_dir, now: datetime) -> dict:
    run_dir = Path(run_dir)
    p = run_dir / "approvals.jsonl"
    if not p.exists():
        raise ReleaseError("not approved")
    ok, why = verify(p)
    if not ok:
        raise ReleaseError(f"approvals log failed verification: {why}")
    last = [json.loads(x) for x in p.read_text().splitlines() if x.strip()][-1]
    if sha256_file(run_dir / BUNDLE) != last["bundle_sha256"]:
        raise ReleaseError("bundle changed after approval; approval is void")
    _components(run_dir)
    if now > parse_dt(last["expires_at"]):
        raise ReleaseError("approval expired; re-plan and approve again")
    pl = json.loads((run_dir / "release_plan.json").read_text())
    if now - parse_dt(pl["as_of"]) > timedelta(hours=_cfg("coverage_policy.json")["max_plan_age_hours"]):
        raise ReleaseError("the plan is older than max_plan_age_hours; re-plan")
    return last


def execute(run_dir, now: datetime, reads: dict, esp: MockESP, extra_candidates: list[str] | None = None, sleep=None,
            recheck: bool = True) -> dict:
    run_dir = Path(run_dir)
    sleep = sleep or (lambda s: None)
    verify_approval(run_dir, now)
    pl = json.loads((run_dir / "release_plan.json").read_text())
    with open(run_dir / "recipients_private.csv", newline="") as fh:
        emails = {r["contact_id"]: r["email"] for r in csv.DictReader(fh)}
    approved = [r["contact_id"] for r in pl["recipients"] if r["final_action"] == "SEND"]
    log = AuditLog(run_dir / "audit.jsonl", clock=lambda: now)
    refused = sorted(set(extra_candidates or []) - set(approved))
    if refused:
        log.append({"event": "additions_refused", "contact_ids": refused, "reason": "not in the approved plan; re-plan and re-approve"})
    out = {"status": "", "approved": len(approved), "removed_at_execution": {}, "refused_additions": refused, "sent": 0,
           "accepted_previously": 0, "skipped_logged": 0, "retries": 0, "slept_seconds": 0.0}
    final = list(approved)
    if recheck:
        pol = _cfg("coverage_policy.json")
        if not reads_ok({k: reads[k] for k in pol["required_reads"] if k in reads}) or any(k not in reads for k in pol["required_reads"]):
            bad = {k: (reads[k].verdict if k in reads else "not_read") for k in pol["required_reads"]}
            log.append({"event": "execution_held", "reason": "send-time coverage reads not accepted", "verdicts": bad})
            out["status"] = "HELD_UNVERIFIED"
            out["verdicts"] = bad
            return out
        inputs, why = cg.inputs_from_reads(reads, pol["required_reads"])
        contacts = [{"contact_id": c, "email": emails[c]} for c in approved]
        cov = cg.evaluate(contacts, inputs, why, pol)
        final = [c for c in approved if cov["decisions"][c]["action"] == "SEND"]
        out["removed_at_execution"] = {c: cov["decisions"][c]["codes"] for c in approved if c not in final}
    assert set(final) <= set(approved), "execution may only remove recipients"
    lp = run_dir / "execution_log.jsonl"
    done = set()
    if lp.exists():
        ok, why = verify(lp)
        if not ok:
            raise ReleaseError(f"execution_log.jsonl failed verification ({why}); stop and investigate")
        done = {json.loads(x)["key"] for x in lp.read_text().splitlines() if x.strip()}
    elog = AuditLog(lp, clock=lambda: now)
    salt = _salt()
    for cid in final:
        key = idem_key(pl["campaign_id"], emails[cid], "A")
        if key in done:
            out["skipped_logged"] += 1
            continue
        res = None
        for attempt in range(1, 6):
            try:
                res = esp.schedule(key, {"contact_id": cid})
                break
            except ESPError as exc:
                out["retries"] += 1
                if attempt == 5:
                    log.append({"event": "execution_stopped", "reason": str(exc), "after": out["sent"]})
                    out["status"] = "STOPPED_RESUMABLE"
                    return out
                d = exc.retry_after or min(30.0, 1.0 * 2 ** (attempt - 1))
                d += random.Random(attempt).uniform(0, d * 0.1)
                out["slept_seconds"] += d
                sleep(d)
        st = "sent" if res["status"] == "accepted" else "accepted_previously"
        out[st] += 1
        elog.append({"key": key, "status": st, "contact_id": cid, "address": pseudonym(emails[cid], salt), "message_id": res["message_id"]})
        done.add(key)
    out["status"] = "DONE"
    out["final_recipients"] = final
    log.append({"event": "executed", "sent": out["sent"], "removed": sorted(out["removed_at_execution"]), "refused": refused})
    return out
