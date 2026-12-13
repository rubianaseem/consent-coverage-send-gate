"""Command line for slice 3. Everything is local; nothing is sent or written to a CRM, ESP or Salesforce.

  python agent.py sync            --out outputs/run            mock connectors -> checked exports + manifest
  python agent.py propose         --out outputs/run            slice 2 on the synced exports, then the registry review files
  python agent.py approve-registry --out outputs/run --approver NAME --sha256 <64 hex> --ack-loosening N
  python agent.py apply-registry  --out outputs/run            writes <out>/registry_approved.json (never edits config/ or vendor/)
  python agent.py programme       --out outputs/programme      cross-campaign holdout demo from sample_external_sends.csv
There is no flag that approves for you: approval needs a named human, the full hash of the reviewed files and the
loosening count you read.
"""
from __future__ import annotations

import argparse
import json
import sys
from datetime import datetime, timezone
from pathlib import Path

import ops3
from ops3 import ROOT, VENDOR, pipeline as P, programme, registry_growth as rg
from cpo.llm import get_client
from cpo.util import parse_dt
from fcg.values import load_registry

AS_OF = "2026-12-01T09:00:00Z"
POLICY = json.loads((ROOT / "config" / "connector_policy.json").read_text())


def _now(a):
    return parse_dt(a.now)


def cmd_sync(a):
    r = P.sync_all(a.out, POLICY, load_registry())
    for e in r["evidence"]:
        print(f"{e['source']}:{e['collection']} {e['verdict']} records={e['records']} watermark={e['watermark']} {e['detail']}")
    print("manifest:", r["manifest"])
    return 0 if r["ok"] else 2


def cmd_propose(a):
    out = Path(a.out)
    reg = load_registry()
    brief = VENDOR / "briefs" / "december_newsletter.json"
    inputs = P.slice2_inputs(out / "synced")
    hq = P.hold_queue(inputs, json.loads(brief.read_text()), a.as_of, reg)
    ev = rg.evidence_from_world(hq["queue"], hq["guard"]["unknown_values"], hq["world"], reg)
    res = rg.build_proposals(hq["queue"], reg, ev, client=get_client())
    info = rg.prepare_review(out / "registry", reg, hq["queue"], ev, res, _now(a))
    print(f"mode {res['mode']}: {len(res['accepted'])} proposals, {info['loosening_count']} loosening, {len(res['rejected'])} refused")
    print(f"read {out / 'registry' / 'registry_review.md'}, then approve with:")
    print(f"  python agent.py approve-registry --out {a.out} --approver <your id> --sha256 {info['review_sha256']} --ack-loosening {info['loosening_count']}")
    return 0


def cmd_approve(a):
    try:
        rec = rg.approve(Path(a.out) / "registry", a.sha256, a.approver, _now(a), a.ack_loosening)
    except rg.RegistryApprovalError as e:
        print("refused:", e)
        return 1
    print(f"approved by {rec['approver_name']} until {rec['expires_at']}")
    return 0


def cmd_apply(a):
    try:
        new = rg.apply_approved(Path(a.out) / "registry", load_registry(), _now(a))
    except rg.RegistryApprovalError as e:
        print("refused:", e)
        return 1
    dest = Path(a.out) / "registry_approved.json"
    if dest.exists():
        print("refused: registry_approved.json already exists; use a fresh --out")
        return 1
    dest.write_text(json.dumps(new, indent=1, ensure_ascii=True, sort_keys=True) + "\n")
    print(f"wrote {dest}; re-run slice 2 with a config folder that uses it (see run_demo.py)")
    return 0


def cmd_programme(a):
    cfg = json.loads((ROOT / "config" / "holdout_program.json").read_text())
    r = programme.run_programme(a.out, cfg, ROOT / "sample_external_sends.csv")
    print(json.dumps({k: v for k, v in r.items() if k != "analysis"}, indent=1, default=str))
    print("analysis:", {k: len(v) for k, v in r["analysis"].items()})
    return 0


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest="cmd", required=True)

    def add(name, fn, out="outputs/run"):
        s = sub.add_parser(name)
        s.add_argument("--out", default=out)
        s.add_argument("--now", default="2026-12-01T10:00:00Z")
        s.add_argument("--as-of", default=AS_OF)
        s.set_defaults(fn=fn)
        return s
    add("sync", cmd_sync)
    add("propose", cmd_propose)
    s = add("approve-registry", cmd_approve)
    s.add_argument("--approver", required=True)
    s.add_argument("--sha256", required=True)
    s.add_argument("--ack-loosening", type=int)
    add("apply-registry", cmd_apply)
    add("programme", cmd_programme, "outputs/programme")
    a = ap.parse_args(argv)
    return a.fn(a)


if __name__ == "__main__":
    sys.exit(main())
