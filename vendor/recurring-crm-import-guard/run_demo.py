"""End-to-end demo on synthetic data with a fixed clock: three weekly exports from one event platform.

Week 1 is planned, reviewed and remembered; week 2 reuses the reviewed memory; week 3 shows memory refusing to silence a
column that started carrying consent answers, and a schema change holding rows. Everything runs against a local fixture
server and a sandbox file under outputs/demo. No API key is needed and none is used.
"""
from __future__ import annotations

import shutil
from datetime import timedelta
from pathlib import Path

import rig
from agent import world
from ccp.approval import ApprovalError
from ccp.util import parse_dt, read_json, write_json
from cig import pipeline as p2
from cig.registry import load_registry
from rig import VENDOR, approval3, fixtures as F, memory, pipeline3 as P

ROOT = rig.ROOT
NOW = parse_dt("2026-12-07T10:00:00Z")


def slice2_alone(csv_path: Path, work: Path, now) -> dict:
    snap = dict(read_json(VENDOR / "sample_portal_snapshot.json"), exported_at=now.strftime("%Y-%m-%dT%H:%M:%SZ"))
    write_json(work / "s2_snap.json", snap)
    box = work / "s2_box.json"
    if not box.exists():
        shutil.copyfile(VENDOR / "sample_sandbox_crm.json", box)
    return p2.plan_import(csv_path, snapshot_path=work / "s2_snap.json", sandbox_path=box, out_dir=work / "slice2_alone", now=now,
                          cfg=p2.load_config(VENDOR, work / "none.json"))


def main() -> int:
    work = ROOT / "outputs" / "demo"
    shutil.rmtree(work, ignore_errors=True)
    work.mkdir(parents=True)
    state = work / "state"
    cfg = P.load_cfg3(state_dir=state)
    sc = world(state, NOW)
    box = state / "sandbox_crm.json"
    print("SYNTHETIC DEMO. Local fixture server, sandbox file only, no API key (deterministic, not AI).")
    with F.FixtureServer(sc) as srv:
        def plan(name, now):
            sc.now = now
            r = P.plan(ROOT / name, hubspot_base=srv.url, salesforce_base=srv.url, sandbox_path=box, out_dir=work / "runs", now=now,
                       cfg3=cfg, source_label="event platform weekly export")
            s2 = slice2_alone(ROOT / name, work, now)
            return r, s2

        r1, s21 = plan("sample_week1_event_export.csv", NOW)
        ev = read_json(Path(r1["run_dir"]) / "connector_evidence.json")
        print("1. connectors (judged by the source's own clock):",
              ", ".join(f"{k} {v['verdict']}" for k, v in ev.items()))
        print(f"   week 1: slice 2 alone {s21['review_items']} review items; slice 3 {r1['review_items']} "
              f"(memory {r1['memory_status']}); slice 3 holds rows {r1['held_rows_slice3']}")
        for f in r1["findings3"]:
            if f["code"].startswith("COVERAGE_") and f["severity"] == "high":
                print(f"   {f['code']} row {f['row']}: {f['detail'][:96]}")
        approval3.approve(r1["run_dir"], r1["bundle3_sha256"], "rubia", NOW, cfg, r1["review_items"])
        d = memory.build_diff(Path(r1["run_dir"]), ROOT / "sample_memory_decisions.csv", NOW, cfg["mem"], cfg["policy2"], load_registry(VENDOR))
        print(f"2. reviewer decisions -> memory diff: {d['kept']} kept, {len(d['rejected'])} rejected, sha256 {d['sha256'][:16]}...")
        try:
            memory.approve_diff(Path(r1["run_dir"]), d["sha256"], "claude", NOW, cfg["approvers"], cfg["mem"], state / "mapping_memory.jsonl", NOW)
        except memory.MemoryError_ as exc:
            print(f"   approve memory as 'claude' -> refused: {exc}")
        m = memory.approve_diff(Path(r1["run_dir"]), d["sha256"], "rubia", NOW, cfg["approvers"], cfg["mem"], state / "mapping_memory.jsonl", NOW)
        print(f"   approve memory as 'rubia' -> {m['status']} ({m['id']})")

        t2 = NOW + timedelta(days=7)
        r2, s22 = plan("sample_week2_event_export.csv", t2)
        print(f"3. week 2 (same header set): slice 2 alone {s22['review_items']} review items; slice 3 {r2['review_items']} "
              f"(memory {r2['memory_status']}); slice 3 holds rows {r2['held_rows_slice3']}")
        for f in r2["findings3"]:
            if f["severity"] == "high":
                print(f"   {f['code']} row {f['row']}")
        approval3.approve(r2["run_dir"], r2["bundle3_sha256"], "rubia", t2, cfg, r2["review_items"])
        res = P.apply(r2["run_dir"], sandbox_path=box, now=t2, cfg3=cfg, hubspot_base=srv.url)
        print(f"   approved as rubia; sandbox apply: {res['applied']} ops, post-check ok {res['post_check']['ok']}")
        rb = P.rollback(r2["run_dir"], sandbox_path=box, now=t2)
        print(f"   rollback of week 2 restores the sandbox exactly: {rb.get('matches_pre_apply_state')}")

        t3 = NOW + timedelta(days=14)
        for p in sc.properties:
            if p["name"] == "region":
                for o in p["options"]:
                    if o["value"] == "na":
                        o["label"] = "Not assigned (legacy)"
        sb = read_json(box)
        sb["properties"] = sc.properties
        write_json(box, sb)
        r3, s23 = plan("sample_week3_event_export.csv", t3)
        print(f"4. week 3 (yes/no answers in 'Newsletter edition'; region option 'na' relabelled): slice 2 alone "
              f"{s23['review_items']} review items; slice 3 {r3['review_items']} (memory {r3['memory_status']})")
        for f in r3["findings3"]:
            if f["severity"] in ("high", "medium") and f["code"] != "SCHEMA_CHANGED_SINCE_LAST_APPROVED":
                print(f"   {f['code']}{' row ' + str(f['row']) if f['row'] else ''}: {f['detail'][:90]}")
        try:
            approval3.approve(r3["run_dir"], r3["bundle3_sha256"][:12], "rubia", t3, cfg, r3["review_items"])
        except ApprovalError as exc:
            print(f"   approve with a short hash -> refused: {exc}")
    print(f"run folders: {work / 'runs'}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
