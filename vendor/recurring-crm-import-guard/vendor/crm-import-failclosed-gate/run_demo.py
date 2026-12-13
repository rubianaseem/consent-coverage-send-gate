"""End-to-end demo on synthetic data, offline. python run_demo.py

slice 1 and slice 2 plan the same messy HubSpot-style export -> what slice 2 adds -> refused approvals -> named-human approval ->
sandbox apply -> rollback proof -> reviewed registry growth (consent refused, diff approved, overlay applied, re-plan) -> lifecycle
requests -> audit verification. Writes outputs/demo/ and outputs/demo_transcript.txt. Nothing leaves this machine, no API key is used.
"""
from __future__ import annotations

import shutil
import sys
from datetime import timedelta
from pathlib import Path

from ccp import pipeline as p1
from ccp.approval import ApprovalError
from ccp.audit import verify
from ccp.sandbox import content_hash, load
from ccp.schema import Snapshot
from ccp.util import parse_dt, read_json, sha256_file, write_json
from cig import growth, pipeline as p2

ROOT = Path(__file__).resolve().parent
OUT = ROOT / "outputs" / "demo"
NOW = parse_dt("2026-11-29T10:00:00Z")
LINES: list[str] = []


def say(msg=""):
    LINES.append(msg)
    print(msg)


def refused(fn, *a, **k):
    try:
        fn(*a, **k)
    except ApprovalError as exc:
        return str(exc)
    return None


def main() -> int:
    if OUT.exists():
        shutil.rmtree(OUT)
    OUT.mkdir(parents=True)
    box, overlay = OUT / "sandbox.json", OUT / "registry_overlay.json"
    shutil.copyfile(ROOT / "sample_sandbox_crm.json", box)
    snap_path = ROOT / "sample_portal_snapshot.json"
    cfg = p2.load_config(ROOT, overlay)
    src = ROOT / "sample_import_hubspot_export.csv"
    say("SYNTHETIC DATA. Nothing here is a real person and nothing is written to a real CRM.\n")

    s1 = p1.plan_import(src, snapshot_path=snap_path, sandbox_path=OUT / "s1box.json", out_dir=OUT / "slice1_run", now=NOW,
                        cfg=p1.load_config(ROOT / "slice1"))
    r = p2.plan_import(src, snapshot_path=snap_path, sandbox_path=box, out_dir=OUT / "runs", now=NOW, cfg=cfg)
    say(f"1. same file, two plans: slice 1 tier {s1['tier']} with {s1['ops']} ops; slice 2 tier {r['tier']} with {r['ops']} ops")
    rep = read_json(Path(r["run_dir"]) / "gate_report.json")
    for h in rep["header_changes"]:
        say(f"   header '{h['header']}': slice 1 {h['slice1']}, slice 2 {h['slice2']}")
    for d in rep["dropped"]:
        say(f"   {d['code']}: {d['detail']}")
    find = read_json(Path(r["run_dir"]) / "findings.json")
    s1find = {(f["code"], f["row"]) for f in read_json(Path(s1["run_dir"]) / "findings.json")}
    only2 = [f for f in find if f["severity"] in ("medium", "high") and (f["code"], f["row"]) not in s1find and f["row"]]
    for f in only2:
        say(f"   caught only by slice 2: row {f['row']} {f['code']} ({f['property']})")
    say(f"   registry queue: {rep['queue_items']} unrecognised picklist values held, none guessed")

    say("\n2. approval attempts")
    h = sha256_file(Path(r["run_dir"]) / "review_bundle.json")
    n = r["review_items"]
    say(f"   approve as 'claude' -> refused: {refused(p2.approve_run, r['run_dir'], h, 'claude', NOW, cfg, n)[:80]}")
    say(f"   approve with a short hash -> refused: {refused(p2.approve_run, r['run_dir'], h[:12], 'rubia', NOW, cfg, n)[:60]}")
    say(f"   approve without reading the items (--ack-items 1) -> refused: {refused(p2.approve_run, r['run_dir'], h, 'rubia', NOW, cfg, 1)[:60]}")
    say(f"   approve as 'mops-admin' (max tier medium) -> refused: {refused(p2.approve_run, r['run_dir'], h, 'mops-admin', NOW, cfg, n)[:60]}")
    say(f"   apply with no approval -> refused: {refused(p2.apply_run, r['run_dir'], box, NOW, cfg)[:60]}")
    rec = p2.approve_run(r["run_dir"], h, "rubia", NOW, cfg, n)
    say(f"   approve as 'rubia' with the full hash and --ack-items {n} -> ok, expires {rec['expires_at']}")

    say("\n3. sandbox apply and rollback (a local JSON file, never a CRM)")
    before = content_hash(load(box))
    res = p2.apply_run(r["run_dir"], box, NOW, cfg)
    say(f"   applied {res.get('applied', res.get('ops'))} ops; sandbox hash changed: {content_hash(load(box)) != before}")
    pieter = load(box)["records"]["pieter.devries@harbour.example.com"]
    say(f"   existing opted-out contact still hs_email_optout={pieter['hs_email_optout']} (the import tried to set false and was held)")
    rb = p2.rollback_run(r["run_dir"], box, NOW)
    say(f"   rollback restores the pre-apply sandbox exactly: {content_hash(load(box)) == before}")

    say("\n4. reviewed registry growth (proposals are never applied)")
    snap = Snapshot.from_dict(read_json(snap_path))
    qpath = Path(r["run_dir"]) / "registry_queue.csv"
    queue = growth.read_queue(qpath)
    for q in queue:
        say(f"   {q['id']} {q['property']} '{q['key']}' x{q['count']} eligible={q['eligible']}")
    base = growth.base_registry_sha(ROOT)
    uk = next(q["id"] for q in queue if q["key"] == "u.k.")
    yes = next(q["id"] for q in queue if q["key"] == "yes")
    say(f"   pick 'yes' as granted (consent) -> refused: {refused(growth.make_diff, qpath, {yes: 'granted'}, 'rubia', NOW, snap, cfg['registry'], base)}")
    diff = growth.make_diff(qpath, {uk: "united_kingdom"}, "rubia", NOW, snap, cfg["registry"], base)
    dpath = Path(r["run_dir"]) / "registry_diff.json"
    write_json(dpath, diff)
    say(f"   diff written ({len(diff['entries'])} entry), sha256 {sha256_file(dpath)[:16]}...")
    say(f"   apply before approval -> refused: {refused(growth.apply_diff, dpath, overlay, NOW, base, snap, cfg['registry'])}")
    say(f"   approve as 'claude' -> refused: {refused(growth.approve_diff, dpath, sha256_file(dpath), 'claude', NOW, cfg['approvers'], cfg['policy2'])[:70]}")
    growth.approve_diff(dpath, sha256_file(dpath), "rubia", NOW, cfg["approvers"], cfg["policy2"])
    say(f"   approved by rubia; applied: {growth.apply_diff(dpath, overlay, NOW, base, snap, cfg['registry'])}")
    cfg2 = p2.load_config(ROOT, overlay)
    r2 = p2.plan_import(src, snapshot_path=snap_path, sandbox_path=box, out_dir=OUT / "runs", now=NOW, cfg=cfg2)
    q2 = growth.read_queue(Path(r2["run_dir"]) / "registry_queue.csv")
    say(f"   re-plan with the overlay: queue {len(queue)} -> {len(q2)}; 'U.K.' now accepted with source "
        f"{read_json(overlay)['entries'][0]['source']}; 'Norway', 'Prospect' and consent 'yes' still held")

    say("\n5. lifecycle requests (slice 1 vs slice 2 tier)")
    for name in ("lifecycle_any_from_lead", "lifecycle_add_unplaced", "lifecycle_add_placed"):
        f = ROOT / "requests" / f"{name}.json"
        a = p1.plan_request(f, snapshot_path=snap_path, sandbox_path=OUT / "s1box.json", out_dir=OUT / "slice1_run", now=NOW, cfg=p1.load_config(ROOT / "slice1"))
        b = p2.plan_request(f, snapshot_path=snap_path, sandbox_path=box, out_dir=OUT / "runs", now=NOW, cfg=cfg)
        say(f"   {name}: slice 1 {a['tier']}, slice 2 {b['tier']}")

    say("\n6. approval goes stale")
    say(f"   apply 25 hours later -> refused: {refused(p2.apply_run, r['run_dir'], box, NOW + timedelta(hours=25), cfg)[:70]}")

    say("\n7. audit trail")
    for name in ("trace.jsonl", "approvals.jsonl"):
        ok, why = verify(Path(r["run_dir"]) / name)
        say(f"   {name}: {why}")
    say("\nDone. Run folder: " + str(Path(r["run_dir"]).relative_to(ROOT)))
    (ROOT / "outputs" / "demo_transcript.txt").write_text("\n".join(LINES) + "\n", encoding="utf-8")
    return 0


if __name__ == "__main__":
    sys.exit(main())
