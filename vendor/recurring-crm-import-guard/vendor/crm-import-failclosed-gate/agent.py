"""crm-import-failclosed-gate CLI. Plans, approves, rehearses and rolls back CRM imports and requests on a LOCAL sandbox file.

No command writes to a real CRM. There is no auto-approve flag: approval needs a named human, the review bundle hash and the
number of review items they read.
"""
from __future__ import annotations

import argparse
import json
import sys
from datetime import datetime, timezone
from pathlib import Path

from ccp import llm
from ccp.approval import ApprovalError
from ccp.audit import verify
from ccp.sandbox import SandboxError
from ccp.schema import Snapshot
from ccp.util import parse_dt, read_json, sha256_file, write_json
from cig import approval, growth, pipeline
from cig.registry import load_registry

ROOT = Path(__file__).resolve().parent


def _now(s):
    if s:
        dt = parse_dt(s)
        if dt is None:
            sys.exit(f"--now: cannot parse '{s}'")
        return dt
    return datetime.now(timezone.utc)


def build_parser() -> argparse.ArgumentParser:
    ap = argparse.ArgumentParser(prog="agent.py", description=__doc__)
    sub = ap.add_subparsers(dest="cmd", required=True)

    def common(p, run=False):
        p.add_argument("--now", help="ISO time to evaluate against (default: current UTC time)")
        p.add_argument("--sandbox", default=str(ROOT / ".sandbox" / "crm.json"), help="local sandbox CRM file")
        p.add_argument("--overlay", default=str(pipeline.overlay_default(ROOT)), help="approved registry overlay file")
        if not run:
            p.add_argument("--snapshot", default=str(ROOT / "sample_portal_snapshot.json"))
            p.add_argument("--out", default=str(ROOT / "runs"))
    for name in ("plan-import", "plan-request"):
        p = sub.add_parser(name)
        p.add_argument("file")
        common(p)
    p = sub.add_parser("show")
    p.add_argument("run_dir")
    p = sub.add_parser("approve")
    p.add_argument("run_dir")
    p.add_argument("--approver", required=True, help="your id in config/approvers.json")
    p.add_argument("--sha256", required=True, help="full SHA-256 of review_bundle.json, from `show`")
    p.add_argument("--ack-items", type=int, required=True, help="how many review items you read (printed by `show`)")
    p.add_argument("--now")
    for name in ("apply-sandbox", "rollback"):
        p = sub.add_parser(name)
        p.add_argument("run_dir")
        common(p, run=True)
    p = sub.add_parser("verify-audit")
    p.add_argument("run_dir")
    p = sub.add_parser("init-sandbox")
    p.add_argument("--sandbox", default=str(ROOT / ".sandbox" / "crm.json"))
    p = sub.add_parser("registry-diff", help="write a registry diff from queue items YOU choose")
    p.add_argument("run_dir")
    p.add_argument("--pick", action="append", required=True, metavar="QID=OPTION", help="e.g. q03=united_kingdom (repeatable)")
    p.add_argument("--by", required=True, help="your id in config/approvers.json")
    p.add_argument("--out", help="diff file (default: <run_dir>/registry_diff.json)")
    p.add_argument("--snapshot", default=str(ROOT / "sample_portal_snapshot.json"))
    p.add_argument("--overlay", default=str(pipeline.overlay_default(ROOT)))
    p.add_argument("--now")
    p = sub.add_parser("registry-approve")
    p.add_argument("diff")
    p.add_argument("--approver", required=True)
    p.add_argument("--sha256", required=True)
    p.add_argument("--now")
    p = sub.add_parser("registry-apply")
    p.add_argument("diff")
    p.add_argument("--snapshot", default=str(ROOT / "sample_portal_snapshot.json"))
    p.add_argument("--overlay", default=str(pipeline.overlay_default(ROOT)))
    p.add_argument("--now")
    return ap


def main(argv=None) -> int:
    args = build_parser().parse_args(argv)
    overlay = Path(getattr(args, "overlay", pipeline.overlay_default(ROOT)))
    cfg = pipeline.load_config(ROOT, overlay)
    try:
        if args.cmd in ("plan-import", "plan-request"):
            model = llm.get_client()
            fn = pipeline.plan_import if args.cmd == "plan-import" else pipeline.plan_request
            res = fn(args.file, snapshot_path=args.snapshot, sandbox_path=args.sandbox, out_dir=args.out, now=_now(args.now), cfg=cfg, model=model)
            print(f"model: {'claude' if model else 'offline (no ANTHROPIC_API_KEY)'}")
            print(pipeline.show(res["run_dir"]))
            print(f"run folder: {res['run_dir']}")
        elif args.cmd == "show":
            print(pipeline.show(args.run_dir))
        elif args.cmd == "approve":
            rec = pipeline.approve_run(args.run_dir, args.sha256, args.approver, _now(args.now), cfg, args.ack_items)
            print(f"approved by {rec['approver_name']} ({rec['risk_tier']}); expires {rec['expires_at']}")
        elif args.cmd == "apply-sandbox":
            print(json.dumps(pipeline.apply_run(args.run_dir, args.sandbox, _now(args.now), cfg), indent=2))
        elif args.cmd == "rollback":
            print(json.dumps(pipeline.rollback_run(args.run_dir, args.sandbox, _now(args.now)), indent=2))
        elif args.cmd == "verify-audit":
            for name in ("trace.jsonl", "approvals.jsonl"):
                p = Path(args.run_dir) / name
                if p.exists():
                    ok, why = verify(p)
                    print(f"{name}: {why}")
                    if not ok:
                        return 1
        elif args.cmd == "init-sandbox":
            if Path(args.sandbox).exists():
                print(f"{args.sandbox} already exists; leaving it unchanged")
            else:
                pipeline.p1.ensure_sandbox(Path(args.sandbox), ROOT / "sample_sandbox_crm.json")
                print(f"copied sample_sandbox_crm.json to {args.sandbox}")
        elif args.cmd == "registry-diff":
            picks = dict(p.split("=", 1) for p in args.pick)
            snap = Snapshot.from_dict(read_json(args.snapshot))
            diff = growth.make_diff(Path(args.run_dir) / "registry_queue.csv", picks, args.by, _now(args.now), snap, cfg["registry"],
                                    growth.base_registry_sha(ROOT))
            out = Path(args.out or Path(args.run_dir) / "registry_diff.json")
            write_json(out, diff)
            print(f"wrote {out} with {len(diff['entries'])} entries\nsha256 {sha256_file(out)}")
        elif args.cmd == "registry-approve":
            rec = growth.approve_diff(args.diff, args.sha256, args.approver, _now(args.now), cfg["approvers"], cfg["policy2"])
            print(f"registry diff approved by {rec['approver_name']}; expires {rec['expires_at']}")
        elif args.cmd == "registry-apply":
            snap = Snapshot.from_dict(read_json(args.snapshot))
            print(json.dumps(growth.apply_diff(args.diff, overlay, _now(args.now), growth.base_registry_sha(ROOT), snap, cfg["registry"]), indent=2))
    except (ApprovalError, SandboxError, KeyError) as exc:
        print(f"REFUSED: {exc}", file=sys.stderr)
        return 2
    return 0


if __name__ == "__main__":
    sys.exit(main())
