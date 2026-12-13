"""Command line for slice 3. Every command reads through a LOCAL fixture server (synthetic data); nothing calls a real CRM.

  python agent.py plan sample_week1_event_export.csv
  python agent.py show <run_dir>
  python agent.py memory-diff <run_dir> --decisions sample_memory_decisions.csv
  python agent.py memory-approve <run_dir> --approver rubia --sha256 <memory_diff.json sha256>
  python agent.py approve <run_dir> --approver rubia --sha256 <review_bundle3.json sha256> --ack-items N
  python agent.py apply <run_dir>
  python agent.py rollback <run_dir>
  python agent.py verify-trace <run_dir>
Options: --state DIR (default .state), --out DIR (default outputs/runs). Set ANTHROPIC_API_KEY to let Claude add near-match
proposals (proposals only). There is no auto-approve flag.
"""
from __future__ import annotations

import argparse
import csv
import json
import shutil
import sys
from datetime import datetime, timezone
from pathlib import Path

import rig
from ccp.approval import ApprovalError
from ccp.audit import verify
from ccp.llm import get_client
from ccp.util import read_json, sha256_file
from cig.registry import load_registry
from rig import VENDOR, approval3, fixtures as F, memory, pipeline3 as P

ROOT = rig.ROOT


def rows_from(path: Path) -> list[dict]:
    lines = [ln for ln in Path(path).read_text(encoding="utf-8").splitlines() if not ln.startswith("#")]
    return list(csv.DictReader(lines))


def world(state: Path, now: datetime) -> F.Scenario:
    box = state / "sandbox_crm.json"
    if not box.exists():
        state.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(VENDOR / "sample_sandbox_crm.json", box)
    sb = read_json(box)
    sf = [{"object": r["object"], "Email": r["Email"], "HasOptedOutOfEmail": r["HasOptedOutOfEmail"].lower() == "true"}
          for r in rows_from(ROOT / "sample_salesforce_contacts.csv")]
    inc = [r["email"] for r in rows_from(ROOT / "sample_inclusion_list.csv")]
    return F.Scenario(now, sb["properties"], **F.default_worlds(sb, now, sf, inc))


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("command", choices=["plan", "show", "memory-diff", "memory-approve", "approve", "apply", "rollback", "verify-trace"])
    ap.add_argument("target")
    ap.add_argument("--state", default=str(ROOT / ".state"))
    ap.add_argument("--out", default=str(ROOT / "outputs" / "runs"))
    ap.add_argument("--decisions")
    ap.add_argument("--approver")
    ap.add_argument("--sha256")
    ap.add_argument("--ack-items", type=int)
    ap.add_argument("--source-label", default="")
    a = ap.parse_args(argv)
    now = datetime.now(timezone.utc).replace(microsecond=0)
    state = Path(a.state)
    cfg = P.load_cfg3(state_dir=state)
    box = state / "sandbox_crm.json"
    try:
        if a.command in ("plan", "apply"):
            sc = world(state, now)
            with F.FixtureServer(sc) as srv:
                if a.command == "plan":
                    model = get_client()
                    r = P.plan(a.target, hubspot_base=srv.url, salesforce_base=srv.url, sandbox_path=box, out_dir=a.out, now=now,
                               cfg3=cfg, model=model, source_label=a.source_label)
                    print(f"run {r['run_id']}: tier {r['tier']}, review items {r['review_items']} (slice 2 layer, with memory: {r['slice2_review_items']}), "
                          f"plan ops {r['ops3']}, memory {r['memory_status']}"
                          + ("" if model else " [offline: no ANTHROPIC_API_KEY, deterministic proposer, not AI]"))
                    print(f"run dir: {r['run_dir']}")
                    print(f"review bundle sha256: {r['bundle3_sha256']}")
                else:
                    res = P.apply(a.target, sandbox_path=box, now=now, cfg3=cfg, hubspot_base=srv.url)
                    print(f"sandbox apply: applied {res['applied']}, skipped {res['skipped']}, post-check ok {res['post_check']['ok']}")
        elif a.command == "show":
            m3 = read_json(Path(a.target) / "manifest3.json")
            print(f"run {m3['run_id']}: tier {m3['tier']}, review items {m3['review_items']}, memory {m3['memory_status']}, "
                  f"held by slice 3: rows {m3['held_rows_slice3']}")
            print(f"read review_packet3.md and review_queue3.csv, then approve with --sha256 {sha256_file(Path(a.target) / approval3.BUNDLE3)} "
                  f"--ack-items {m3['review_items']}")
        elif a.command == "memory-diff":
            d = memory.build_diff(Path(a.target), Path(a.decisions), now, cfg["mem"], cfg["policy2"], load_registry(VENDOR))
            print(f"memory diff: {d['kept']} decision(s) kept, {len(d['rejected'])} rejected")
            for x in d["rejected"]:
                print(f"  rejected line {x['line']}: {x['reason']}")
            print(f"memory_diff.json sha256: {d['sha256']}")
        elif a.command == "memory-approve":
            snap_t = datetime.strptime(read_json(Path(a.target) / "snapshot.json")["exported_at"], "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=timezone.utc)
            r = memory.approve_diff(Path(a.target), a.sha256, a.approver, now, cfg["approvers"], cfg["mem"], state / "mapping_memory.jsonl", snap_t)
            print(f"memory {r['id']}: {r['status']}")
        elif a.command == "approve":
            r = approval3.approve(a.target, a.sha256, a.approver, now, cfg, a.ack_items if a.ack_items is not None else -1)
            print(f"approved by {r['name']} until {r['expires_at']}")
        elif a.command == "rollback":
            r = P.rollback(a.target, sandbox_path=box, now=now)
            print(f"rollback: {json.dumps(r)[:200]}")
        elif a.command == "verify-trace":
            ok, msg = verify(Path(a.target) / "trace3.jsonl")
            print(f"trace3.jsonl: {msg}")
            return 0 if ok else 1
    except (ApprovalError, memory.MemoryError_) as exc:
        print(f"refused: {exc}")
        return 2
    return 0


if __name__ == "__main__":
    sys.exit(main())
