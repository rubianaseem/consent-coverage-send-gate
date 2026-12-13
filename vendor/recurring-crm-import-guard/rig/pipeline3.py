"""Slice 3 orchestration: connectors -> snapshot -> memory -> slice 2 gate (unchanged) -> schema, deny and coverage holds
-> review bundle. Planning writes only to the run folder and the local state folder; apply touches only the sandbox file.

Planning versus execution: plan() never changes the sandbox; apply() needs approval3.verify() and a live schema re-read.
"""
from __future__ import annotations

import csv
import json
import shutil
from collections import Counter
from datetime import datetime
from pathlib import Path

from ccp import sandbox
from ccp.approval import ApprovalError
from ccp.audit import AuditLog
from ccp.schema import Snapshot
from ccp.util import decode_bytes, mask_email, parse_csv_text, parse_dt, read_json, sha256_bytes, sha256_file, sha256_obj, write_json
from cig import pipeline as p2
from cig.registry import load_registry

from . import ROOT, VENDOR, approval3, connectors as C, coverage, memory, proposer
from .schema_diff import changed_values

SEV = {"info": 0, "low": 1, "medium": 2, "high": 3, "blocker": 4}
Q3_FIELDS = ["change_id", "row", "record", "property", "code", "severity", "detail", "layer"]


def load_cfg3(root: Path = ROOT, state_dir: Path | None = None) -> dict:
    sd = Path(state_dir) if state_dir else root / ".state"
    return {"root": root, "state_dir": sd, "conn": read_json(root / "config" / "connector_policy.json"),
            "mem": read_json(root / "config" / "memory_policy.json"), "approvers": read_json(root / "config" / "approvers.json"),
            "policy3": read_json(root / "config" / "policy3.json"), "deps": read_json(root / "config" / "portal_dependencies.json"),
            "policy2": read_json(VENDOR / "config" / "policy_v2.json")}


def _tier(slice2_tier: str, findings: list[dict], weights: dict) -> str:
    if slice2_tier == "blocked" or any(f["severity"] == "blocker" for f in findings):
        return "blocked"
    s3 = max((SEV[f["severity"]] for f in findings), default=0)
    t3 = {0: "low", 1: "low", 2: "medium", 3: "high"}[s3]
    order = ["low", "medium", "high"]
    return order[max(order.index(slice2_tier), order.index(t3))]


def _read_connectors(cfg3, hubspot_base, salesforce_base, now, sleep, on_page):
    sd = cfg3["state_dir"]
    st = C.load_state(sd / "connector_state.json")
    base = read_json(sd / "schema_baseline.json") if (sd / "schema_baseline.json").exists() else {}
    hp_state = dict(st.get("hubspot_properties", {}), last_properties=base.get("properties"))
    res = {"hubspot_properties": C.hubspot_properties(hubspot_base, cfg3["conn"], hp_state, now, sleep)}
    res["salesforce_describe"] = C.salesforce_describe(salesforce_base, cfg3["conn"], st.get("salesforce_describe", {}), now, sleep)
    for kind, b in (("hs_memberships", hubspot_base), ("hs_contacts", hubspot_base), ("sf_query", salesforce_base)):
        res[kind] = C.paged(kind, b, cfg3["conn"], st.get(kind, {}), now, sd / "checkpoints" / f"{kind}.json", sleep,
                            on_page=(lambda i, k=kind: on_page(k, i)) if on_page else None)
    for k, r in res.items():
        C.accept_into_state(sd / "connector_state.json", k, r)
    return res


def _holds_for_schema(ops: list[dict], changed: dict) -> list[dict]:
    out, seen = [], set()
    for o in ops:
        vals = o["after"].items() if o["kind"] == "create_record" else [(o.get("property"), o.get("after"))]
        for prop, v in vals:
            ch = changed.get(prop)
            if not ch or (o["row"], prop) in seen:
                continue
            parts = set(str(v or "").split(";"))
            if "*" in ch or parts & ch:
                seen.add((o["row"], prop))
                out.append({"code": "OPTION_CHANGED_SINCE_LAST_APPROVED", "severity": "high", "row": o["row"], "property": prop,
                            "detail": f"this row writes a {prop} option whose definition changed since the last approved snapshot; held"})
    return out


def plan(csv_path, *, hubspot_base: str, salesforce_base: str, sandbox_path, out_dir, now: datetime, cfg3: dict, model=None,
         sleep=None, on_page=None, source_label: str = "") -> dict:
    sd = Path(cfg3["state_dir"])
    sd.mkdir(parents=True, exist_ok=True)
    data = Path(csv_path).read_bytes()
    res = _read_connectors(cfg3, hubspot_base, salesforce_base, now, sleep, on_page)
    hp = res["hubspot_properties"]
    evidence = {k: r.evidence() for k, r in res.items()}
    try:
        entries, head = memory.load_store(sd / "mapping_memory.jsonl")
        store_problem = ""
    except memory.MemoryError_ as exc:
        entries, head, store_problem = [], "invalid", str(exc)
    props_fp = sha256_obj(sorted(hp.data, key=lambda p: p["name"])) if hp.accepted else hp.verdict
    run_id = "imp3-" + sha256_bytes(data + props_fp.encode() + head.encode() + json.dumps(
        {k: (r.verdict, r.watermark, len(r.data or [])) for k, r in res.items()}, sort_keys=True).encode())[:10]
    run_dir = Path(out_dir) / run_id
    if run_dir.exists():
        shutil.rmtree(run_dir)
    run_dir.mkdir(parents=True)
    log = AuditLog(run_dir / "trace3.jsonl", clock=lambda: now).append
    log({"event": "run_started", "input_sha256": sha256_bytes(data), "model": getattr(model, "name", "none")})
    for k, r in res.items():
        log({"event": "connector", "source": k, "verdict": r.verdict, "requests": r.requests, "passes": r.passes, "resumed": r.resumed,
             "sleeps": r.sleeps})
    (run_dir / "input.csv").write_bytes(data)
    write_json(run_dir / "connector_evidence.json", evidence)
    findings3: list[dict] = []
    m3 = {"run_id": run_id, "input_sha256": sha256_bytes(data), "source_label": source_label, "slice2_run_dir": "",
          "snapshot_server_time": hp.server_time, "store_head": head}
    if not hp.accepted:
        findings3.append({"code": f"SCHEMA_{hp.verdict}", "severity": "blocker", "row": None, "property": None,
                          "detail": f"HubSpot property snapshot not accepted: {hp.detail}. Nothing is planned on an unverified schema."})
        return _finish(run_dir, m3, findings3, [], [], "blocked", log, cfg3, head, extra={"connector": hp.verdict})
    snap_dict = {"_synthetic": "SYNTHETIC DATA. Connector-sourced snapshot (local fixture server).", "portal": cfg3["conn"]["portal"],
                 "object": cfg3["conn"]["object"], "properties": hp.data, "dependencies": cfg3["deps"]["dependencies"],
                 "lifecycle_order": cfg3["deps"]["lifecycle_order"], "exported_at": hp.server_time,
                 "_provenance": {"source": "hubspot_properties", "server_time": hp.server_time, "watermark": hp.watermark,
                                 "verdict": hp.verdict}}
    write_json(run_dir / "snapshot.json", snap_dict)
    write_json(run_dir / "schema_diff.json", {"verdict": hp.verdict, "changes": hp.diff})
    if hp.diff:
        findings3.append({"code": "SCHEMA_CHANGED_SINCE_LAST_APPROVED", "severity": "medium", "row": None, "property": None,
                          "detail": f"{len(hp.diff)} property change(s) since the last approved snapshot: "
                                    + "; ".join(f"{c['kind']} {c['property']}{'=' + c['value'] if c.get('value') else ''}" for c in hp.diff[:6])})
    snap = Snapshot.from_dict(snap_dict)
    text, _, _ = decode_bytes(data)
    headers, rows = parse_csv_text(text)
    cols = [[r[i] if i < len(r) else "" for r in rows] for i in range(len(headers))]
    base_reg = load_registry(VENDOR)
    src_now = parse_dt(hp.server_time)
    if store_problem:
        reuse = {"status": "store_invalid", "entry_id": None, "vocab": {}, "overlay": [], "deny": [], "dropped_props": [],
                 "refused_columns": [], "near": None, "fingerprint": memory.fingerprint(headers),
                 "findings": [{"code": "MEMORY_STORE_INVALID", "severity": "high", "row": None, "property": None,
                               "detail": f"mapping memory failed its hash-chain check ({store_problem}); memory disabled for this run"}]}
    else:
        reuse = memory.reuse(entries, headers, cols, snap, src_now, cfg3["mem"], base_reg, cfg3["policy2"])
    findings3 += reuse["findings"]
    props3 = {"mode": "not_applicable", "proposals": []}
    if reuse["status"] == "near_match":
        near = reuse["near"]
        cur = {memory.norm_key(h): h for h in headers}
        added = [cur[k] for k in cur if k not in set(near["headers_norm"])]
        removed = [(near["headers"].get(k) or {}).get("raw", k) for k in near["headers_norm"] if k not in cur]
        old = {memory.norm_key((v or {}).get("raw", k)): v for k, v in near["headers"].items()}
        props3 = proposer.propose(added, removed, old, set(cfg3["policy2"]["consent_type_properties"]), cfg3["mem"]["model_confidence_cap"],
                                  model=model, log=log)
    write_json(run_dir / "proposals3.json", props3)
    write_json(run_dir / "memory_overlay.json", {"entries": reuse["overlay"]})
    mem_view = {k: v for k, v in reuse.items() if k not in ("near", "vocab", "overlay")}
    mem_view.update(vocab_entries=len(reuse["vocab"]), overlay_entries=len(reuse["overlay"]),
                    near_entry=(reuse["near"] or {}).get("id"))
    write_json(run_dir / "memory_reuse.json", mem_view)
    log({"event": "memory", "status": reuse["status"], "entry": reuse["entry_id"], "vocab": len(reuse["vocab"]),
         "overlay": len(reuse["overlay"]), "deny": len(reuse["deny"]), "refused_columns": len(reuse["refused_columns"])})
    cfg2 = p2.load_config(VENDOR, run_dir / "memory_overlay.json")
    cfg2["vocab"] = dict(cfg2["vocab"], **reuse["vocab"])
    r2 = p2.plan_import(run_dir / "input.csv", snapshot_path=run_dir / "snapshot.json", sandbox_path=sandbox_path, out_dir=run_dir / "slice2",
                        now=now, cfg=cfg2, model=None)
    s2 = Path(r2["run_dir"])
    m3["slice2_run_dir"] = str(s2)
    mapping = read_json(s2 / "mapping.json")
    ops = read_json(s2 / "diff.json")["ops"]
    findings3 += memory.deny_holds(reuse["deny"], rows, headers, mapping)
    findings3 += _holds_for_schema(ops, changed_values(hp.diff))
    cov_keys = cfg3["policy3"]["coverage_sources"]
    bad = [f"{k} {res[k].verdict}" for k in cov_keys if not res[k].accepted]
    inputs = None if bad else {"hs_contacts": res["hs_contacts"].data, "memberships": res["hs_memberships"].data,
                               "sf_records": res["sf_query"].data}
    state = sandbox.load(sandbox_path)
    cov = coverage.check(headers, rows, mapping, state["records"], inputs, cfg3["policy3"]["optout_property"], ", ".join(bad))
    write_json(run_dir / "coverage.json", {"verified": inputs is not None, "unverified_because": bad, "stats": cov["stats"]})
    findings3 += cov["findings"]
    hold_codes = set(cfg3["policy3"]["hold_codes"])
    held = sorted({f["row"] for f in findings3 if f["code"] in hold_codes and f["row"]})
    ops3 = [o for o in ops if o["row"] not in set(held)]
    write_json(run_dir / "diff3.json", {"ops": ops3, "held_rows_slice3": held, "slice2_ops": len(ops), "slice2_run_id": r2["run_id"]})
    return _finish(run_dir, m3, findings3, ops3, rows, r2["tier"], log, cfg3, head, s2=s2, r2=r2, mapping=mapping, reuse=reuse,
                   props3=props3, headers=headers, held=held, cov=cov)


def _finish(run_dir, m3, findings3, ops3, rows, s2_tier, log, cfg3, head, extra=None, s2=None, r2=None, mapping=None, reuse=None,
            props3=None, headers=None, held=None, cov=None):
    write_json(run_dir / "findings3.json", findings3)
    review = []
    if s2 is not None:
        with open(s2 / "review_queue.csv", encoding="utf-8") as fh:
            for q in csv.DictReader(fh):
                review.append(dict(q, record=mask_email(q.get("record", "")) if q.get("record") else "", layer="slice2"))
        queue = list(csv.DictReader(open(s2 / "registry_queue.csv", encoding="utf-8")))
        memory.write_candidates(run_dir, mapping, queue, props3 or {})
    emails = {}
    if rows and mapping:
        ei = next((d["index"] for d in mapping if d.get("target") == "email" and d.get("status") == "mapped"), None)
        if ei is not None:
            emails = {n: mask_email(r[ei]) for n, r in enumerate(rows, 1) if ei < len(r)}
    for f in findings3:
        if SEV[f["severity"]] >= SEV["medium"]:
            review.append({"change_id": m3["run_id"], "row": f["row"] or "", "record": emails.get(f["row"], "") if f["row"] else "",
                           "property": f["property"] or "", "code": f["code"], "severity": f["severity"], "detail": f["detail"], "layer": "slice3"})
    with open(run_dir / "review_queue3.csv", "w", newline="", encoding="utf-8") as fh:
        w = csv.DictWriter(fh, fieldnames=Q3_FIELDS, extrasaction="ignore", lineterminator="\n")
        w.writeheader()
        w.writerows(review)
    tier = _tier(s2_tier, findings3, cfg3["policy3"]["risk_weights"])
    m3.update(tier=tier, review_items=len(review), slice2_tier=s2_tier, ops3=len(ops3), held_rows_slice3=held or [],
              memory_status=(reuse or {}).get("status", "not_run"), **(extra or {}))
    write_json(run_dir / "manifest3.json", m3)
    _packet(run_dir, m3, findings3, review, reuse, props3, r2)
    b = approval3.build(run_dir, cfg3["root"], head)
    log({"event": "planned", "tier": tier, "review_items": len(review), "ops3": len(ops3), "held_slice3": len(held or []),
         "codes": dict(Counter(f["code"] for f in findings3 if SEV[f["severity"]] >= 2))})
    return {"run_id": m3["run_id"], "run_dir": str(run_dir), "tier": tier, "review_items": len(review), "ops3": len(ops3),
            "held_rows_slice3": held or [], "memory_status": m3["memory_status"], "slice2_tier": s2_tier,
            "slice2_review_items": (r2 or {}).get("review_items"), "slice2_queue": (r2 or {}).get("queue"),
            "bundle3_sha256": sha256_file(run_dir / approval3.BUNDLE3), "findings3": findings3}


def _packet(run_dir, m3, findings3, review, reuse, props3, r2):
    ev = read_json(run_dir / "connector_evidence.json")
    L = [f"# Review packet {m3['run_id']} (slice 3)", "", "SYNTHETIC DEMO DATA. No CRM writes by this tool.", "",
         f"Risk tier: **{m3['tier']}** (slice 2 tier {m3['slice2_tier']}). Review items: {m3['review_items']}.", "",
         "## Connector evidence (source clocks)", "", "| source | verdict | server time | watermark | requests | detail |", "|---|---|---|---|---|---|"]
    for k, e in ev.items():
        L.append(f"| {k} | {e['verdict']} | {e['server_time']} | {e['watermark']} | {e['requests']} | {e['detail'][:90]} |")
    if reuse:
        L += ["", "## Mapping memory", "", f"Status: {reuse['status']}" + (f" (entry {reuse['entry_id']})" if reuse.get("entry_id") else ""),
              f"Remembered header decisions used: {len(reuse['vocab'])}; remembered values used: {len(reuse['overlay'])}; deny entries: {len(reuse['deny'])}."]
        if reuse.get("refused_columns"):
            L.append("Refused for columns: " + ", ".join(f"'{c}'" for c in reuse["refused_columns"]))
    if props3 and props3.get("proposals"):
        L += ["", "## Near-match proposals (not applied)", ""] + [
            f"- '{p['added']}' may be '{p['removed']}' ({p['method']}, {p['confidence']})" for p in props3["proposals"]]
    rows3 = [f for f in findings3 if SEV[f["severity"]] >= 2]
    if rows3:
        L += ["", "## Slice 3 findings", ""] + [f"- {f['code']} ({f['severity']}){' row ' + str(f['row']) if f['row'] else ''}: {f['detail']}" for f in rows3[:40]]
    L += ["", "Slice 2's own packet is in slice2/<run>/review_packet.md and is part of this bundle.", "",
          "Approve with: python agent.py approve <run_dir> --approver <your-id> --sha256 <review_bundle3.json sha256> --ack-items N"]
    (run_dir / "review_packet3.md").write_text("\n".join(L) + "\n", encoding="utf-8")


def apply(run_dir, *, sandbox_path, now: datetime, cfg3: dict, hubspot_base: str, sleep=None, crash_after=None) -> dict:
    run_dir = Path(run_dir)
    log = AuditLog(run_dir / "trace3.jsonl", clock=lambda: now).append
    try:
        rec = approval3.verify(run_dir, now, cfg3)
    except ApprovalError as exc:
        log({"event": "apply_refused", "reason": str(exc)[:120]})
        raise
    snap = read_json(run_dir / "snapshot.json")
    st = C.load_state(cfg3["state_dir"] / "connector_state.json").get("hubspot_properties", {})
    live = C.hubspot_properties(hubspot_base, cfg3["conn"], dict(st, last_properties=None), now, sleep)
    if not live.accepted or approval3.props_fingerprint(live.data) != approval3.props_fingerprint(snap["properties"]):
        why = f"live schema re-read {live.verdict}" if not live.accepted else "live schema differs from the reviewed snapshot"
        log({"event": "apply_refused", "reason": why})
        raise ApprovalError(f"LIVE_SCHEMA_CHANGED_SINCE_REVIEW: {why}; re-plan and re-approve")
    m3 = read_json(run_dir / "manifest3.json")
    m2 = read_json(Path(m3["slice2_run_dir"]) / "manifest.json")
    ops = read_json(run_dir / "diff3.json")["ops"]
    log({"event": "apply_started", "approved_by": rec["approver"], "ops": len(ops)})
    try:
        return sandbox.apply(run_dir, sandbox_path, ops, m2, rec["bundle_sha256"], log, crash_after=crash_after)
    except sandbox.SandboxError as exc:
        log({"event": "apply_refused", "reason": str(exc)[:120]})
        raise


def rollback(run_dir, *, sandbox_path, now: datetime) -> dict:
    log = AuditLog(Path(run_dir) / "trace3.jsonl", clock=lambda: now).append
    return sandbox.rollback(run_dir, sandbox_path, log)
