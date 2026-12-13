"""Command line for the fail-closed send guard. Every command is local; nothing sends real email or writes to a CRM.

  python agent.py plan      --out outputs/run [--brief ...] [--as-of ...]   slice 1 + guard + holdout + bundle
  python agent.py show      --out outputs/run                               counts, blockers and the bundle hash
  python agent.py approve   --out outputs/run --approver rubia --sha256 <64 hex> --ack-holds N
  python agent.py send      --out outputs/run [--now ...]                   mock ESP only, after approval
  python agent.py attribute --out outputs/run --outcomes sample_outcomes.csv [--audience other.csv]
  python agent.py verify    --out outputs/run                               hash chains and bundle components
  python agent.py replay    --out outputs/run --to outputs/replay           re-run from recorded inputs, compare hashes
"""
from __future__ import annotations

import argparse
import csv
import json
import sys
from pathlib import Path

from cpo.audit import verify
from cpo.esp_mock import MockESP
from cpo.util import parse_dt, read_csv, read_plain_csv

from fcg import approval, lift, pipeline, sender
from cpo.llm import get_client

ROOT = Path(__file__).resolve().parent
AS_OF = "2026-12-01T09:00:00Z"


def _cfg(name):
    return json.loads((ROOT / "config" / f"{name}.json").read_text())


def cmd_plan(a):
    r = pipeline.run(a.brief, pipeline.default_inputs(), a.out, a.as_of, client=get_client())
    rep = r["report"]
    print(f"run {r['run_id']}: slice 1 would send {rep['slice1_sends']}; after guard {json.dumps(rep['final_counts'], sort_keys=True)}")
    print(f"caught only by slice 2: {rep['caught_only_by_slice2']}; unrecognised values queued: {rep['unknown_values']}; conflicts: {rep['conflicts']}")
    print(f"alias proposals: {r['proposals']['mode']}, {len(r['proposals']['proposals'])} proposed (never applied)")
    print("approvable" if r["approvable"] else "NOT approvable: " + ", ".join(sorted({b['code'] for b in rep['blockers']})))
    print(f"bundle sha256 {r['bundle_sha256']}")
    return 0


def cmd_show(a):
    m = json.loads((Path(a.out) / "manifest.json").read_text())
    b = json.loads((Path(a.out) / approval.BUNDLE).read_text())
    print(f"campaign {m['campaign_id']} run {m['run_id']}")
    print(f"recipients {b['recipients']}, seed rows {b['seed_rows']}, holdout {b['holdout_rows']}, held for review {b['held_contacts']}")
    print(f"blockers: {', '.join(sorted({x['code'] for x in b['blockers']})) or 'none'}")
    print(f"review: {Path(a.out) / 'review_packet.md'}")
    print(f"bundle sha256 {m['bundle_sha256']}")
    return 0


def cmd_approve(a):
    rec = approval.approve(a.out, a.sha256, a.approver, parse_dt(a.now), _cfg("approvers"), a.ack_holds)
    print(f"approved by {rec['approver_name']} until {rec['expires_at']}")
    return 0


def cmd_send(a):
    esp = MockESP(Path(a.out) / "mock_esp_state.json")
    sync = json.loads(Path(a.sync).read_text())
    c = sender.send(a.out, parse_dt(a.now), esp, sync, _cfg("sources"), _cfg("policy"))
    print(json.dumps(c, sort_keys=True))
    return 0 if not c["stopped"] else 3


def cmd_attribute(a):
    out = Path(a.out)
    rows = read_csv(a.audience) if a.audience else read_plain_csv(out / "audience_assignment.csv")
    outcomes = {r["contact_id"]: r.get("registered", "") for r in read_csv(a.outcomes)}
    first_send = min((r["scheduled_utc"] for r in read_plain_csv(out / "guarded_send_plan.csv")
                      if r["row_type"] == "recipient"), default="")
    res = lift.estimate(rows, outcomes, sender.sent_contact_ids(out), first_send, _cfg("holdout"))
    name = "lift_report_legacy.json" if a.audience else "lift_report.json"
    (out / name).write_text(json.dumps(res, indent=2, sort_keys=True) + "\n")
    print(f"lift: {res['status']}" + (f" ({', '.join(res.get('reason_codes', []))})" if res.get("reason_codes") else "")
          + (f", estimate {res['lift']}" if res.get("lift") is not None else "")
          + (f", bounds {res['bounds']}" if res.get("bounds") else ""))
    print(f"descriptive: {json.dumps(res['descriptive'], sort_keys=True)}")
    return 0


def cmd_verify(a):
    out = Path(a.out)
    ok_all = True
    for f in ("audit.jsonl", "approvals.jsonl", "send_log.jsonl"):
        if (out / f).exists():
            ok, why = verify(out / f)
            ok_all &= ok
            print(f"{f}: {why}")
    try:
        approval.check_components(out)
        print("bundle components: unchanged")
    except approval.ApprovalError as e:
        ok_all = False
        print(f"bundle components: {e}")
    return 0 if ok_all else 1


def cmd_replay(a):
    r = pipeline.replay(a.out, a.to)
    print(json.dumps(r, indent=2))
    return 0 if r["identical"] else 1


def main(argv=None) -> int:
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = p.add_subparsers(dest="cmd", required=True)

    def add(name, fn):
        s = sub.add_parser(name)
        s.add_argument("--out", default="outputs/run")
        s.set_defaults(fn=fn)
        return s
    s = add("plan", cmd_plan)
    s.add_argument("--brief", default=str(ROOT / "briefs" / "december_newsletter.json"))
    s.add_argument("--as-of", default=AS_OF)
    add("show", cmd_show)
    s = add("approve", cmd_approve)
    s.add_argument("--approver", required=True)
    s.add_argument("--sha256", required=True)
    s.add_argument("--ack-holds", type=int)
    s.add_argument("--now", default="2026-12-01T10:00:00Z")
    s = add("send", cmd_send)
    s.add_argument("--now", default="2026-12-01T11:00:00Z")
    s.add_argument("--sync", default=str(ROOT / "sample_sync_manifest.json"))
    s = add("attribute", cmd_attribute)
    s.add_argument("--outcomes", default=str(ROOT / "sample_outcomes.csv"))
    s.add_argument("--audience")
    add("verify", cmd_verify)
    s = add("replay", cmd_replay)
    s.add_argument("--to", default="outputs/replay")
    a = p.parse_args(argv)
    try:
        return a.fn(a)
    except (approval.ApprovalError, RuntimeError) as e:
        print(f"refused: {e}")
        return 2


if __name__ == "__main__":
    sys.exit(main())
