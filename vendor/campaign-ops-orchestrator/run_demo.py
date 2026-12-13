"""End-to-end slice 3 demo on synthetic data. Local only: mock servers on 127.0.0.1, no credentials, no sends, no writes.
Usage: python run_demo.py [--out outputs/demo_NNN]   (a fresh numbered folder is used when --out is not given)
"""
from __future__ import annotations

import argparse
import json
import shutil
import sys
from datetime import datetime, timezone
from pathlib import Path

import ops3  # noqa: F401  (puts vendor/ on sys.path)
from ops3 import ROOT, VENDOR, pipeline as P, programme, registry_growth as rg
from cpo.llm import get_client
from cpo.util import read_csv, sha256_file
from fcg.values import load_registry

AS_OF = "2026-12-01T09:00:00Z"
NOW = datetime(2026, 12, 1, 10, 0, tzinfo=timezone.utc)


def fresh_dir() -> Path:
    n = 1
    while (ROOT / "outputs" / f"demo_{n:03d}").exists():
        n += 1
    return ROOT / "outputs" / f"demo_{n:03d}"


def verify_vendor() -> int:
    bad = 0
    pins = (ROOT / "vendor" / "VENDOR.sha256").read_text().splitlines()
    for line in pins:
        h, f = line.split("  ", 1)
        if sha256_file(VENDOR / f) != h:
            bad += 1
    return bad


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--out", default=None)
    a = ap.parse_args()
    out = Path(a.out) if a.out else fresh_dir()
    out.mkdir(parents=True)
    summary = {}
    print(f"vendored slice 2 + slice 1 files differing from their SHA-256 pins: {verify_vendor()}")
    policy = json.loads((ROOT / "config" / "connector_policy.json").read_text())
    reg0 = load_registry()
    brief = VENDOR / "briefs" / "december_newsletter.json"

    # 1. a sync that must be refused: Salesforce reports 40 records and serves 18
    bad = P.sync_all(out / "sync_refused", policy, reg0, params={"salesforce": {"truncate": True, "prior_count": 40}})
    refused = [e for e in bad["evidence"] if e["verdict"] != "OK"]
    print(f"sync with a truncated Salesforce snapshot: ok={bad['ok']}; {refused[0]['source']} {refused[0]['verdict']} ({refused[0]['detail']}); "
          f"manifest has {sorted(bad['manifest'])} (no salesforce entry, so slice 2 would block)")
    summary["truncated_sync"] = {"ok": bad["ok"], "verdicts": [e["verdict"] for e in bad["evidence"]]}

    # 2. a good sync; the ESP rate-limits once and the connector honours Retry-After
    good = P.sync_all(out / "run", policy, reg0, params={"esp": {"faults": ["429:1", "500:1"], "retry_after": [3]}})
    ev = {e["source"] + ":" + e["collection"]: e for e in good["evidence"]}
    print("sync ok=%s; snapshots: %s" % (good["ok"], ", ".join(f"{k}={v['verdict']}({v['records']} rec, watermark {v['watermark']})" for k, v in ev.items())))
    print(f"esp waits (seconds): {ev['esp:events']['sleeps']} (429 Retry-After 3, then 5xx exponential backoff); manifest from each source's own clock: {good['manifest']}")
    summary["sync"] = good["evidence"]

    # 3. slice 2 on the synced exports
    inputs = P.slice2_inputs(Path(good["dir"]))
    r1 = P.run_slice2(brief, inputs, out / "run" / "slice2_before", AS_OF)
    c1 = r1["report"]["final_counts"]
    guard1 = {d["contact_id"]: d for d in r1["report"]["decisions"]}
    print(f"slice 2 alone: {c1}; unknown values held for review: {r1['report']['unknown_values']}")

    # 4. registry growth from the hold queue (offline proposer; optional Claude only if a key is set)
    hq = P.hold_queue(inputs, json.loads(brief.read_text()), AS_OF, reg0)
    ev_world = rg.evidence_from_world(hq["queue"], hq["guard"]["unknown_values"], hq["world"], reg0)
    client = get_client()
    res = rg.build_proposals(hq["queue"], reg0, ev_world, client=client)
    review_dir = out / "run" / "registry"
    info = rg.prepare_review(review_dir, reg0, hq["queue"], ev_world, res, NOW)
    print(f"proposer mode: {res['mode']}; proposals accepted {len(res['accepted'])} ({info['loosening_count']} loosen, "
          f"{len(res['accepted']) - info['loosening_count']} tighten), rejected/refused {len(res['rejected'])}, left held {len(res['unchanged_unknown'])}")
    for x in res["rejected"][:6]:
        print(f"  refused {x['id']}: {x['reason']}")
    sha = info["review_sha256"]
    tries = [("claude", sha, info["loosening_count"], "agent identity"), ("rubia", "0" * 64, info["loosening_count"], "wrong hash"),
             ("rubia", sha, None, "no acknowledgement of loosening count")]
    for who, h, ack, label in tries:
        try:
            rg.approve(review_dir, h, who, NOW, ack)
            print("UNEXPECTED: approval accepted")
            return 1
        except rg.RegistryApprovalError as e:
            print(f"approve ({label}) -> refused: {e}")
    rec = rg.approve(review_dir, sha, "rubia", NOW, info["loosening_count"])
    print(f"approved by {rec['approver_name']} bound to review sha256 {sha[:16]}... until {rec['expires_at']}")
    # editing the diff after approval voids it
    diff_path = review_dir / "registry_diff.json"
    original = diff_path.read_text()
    diff_path.write_text(original.replace('"state": "allow"', '"state": "block"', 1) if '"state": "allow"' in original else original + " ")
    try:
        rg.apply_approved(review_dir, reg0, NOW)
        print("UNEXPECTED: edited diff applied")
        return 1
    except rg.RegistryApprovalError as e:
        print(f"apply after editing the reviewed diff -> refused: {e}")
    diff_path.write_text(original)  # restore the reviewed bytes (my own output file)
    new_reg = rg.apply_approved(review_dir, reg0, NOW)
    cfg2 = P.config_with_registry(new_reg, out / "run" / "config_after_growth")
    r2 = P.run_slice2(brief, inputs, out / "run" / "slice2_after", AS_OF, cfg_dir=cfg2)
    c2 = r2["report"]["final_counts"]
    guard2 = {d["contact_id"]: d for d in r2["report"]["decisions"]}
    truth = {r["contact_id"]: r["truth"] for r in read_csv(ROOT / "sample_truth.csv")}
    released = sorted(c for c, t in truth.items() if t == "benign_variant" and guard1[c]["guard_action"] != "SEND" and guard2[c]["guard_action"] == "SEND")
    leaks = sorted(c for c, t in truth.items() if t == "must_not_send" and guard2[c]["final_action"] in ("SEND", "HOLDOUT"))
    still = sorted(c for c, t in truth.items() if t == "benign_stays_held" and guard2[c]["guard_action"] != "SEND")
    print(f"slice 2 after reviewed growth: {c2}")
    print(f"held benign variants released: {released} ({len(released)} of {sum(t == 'benign_variant' for t in truth.values())})")
    print(f"must-not-send contacts sent after growth: {len(leaks)} of {sum(t == 'must_not_send' for t in truth.values())} labelled {leaks}")
    print(f"benign but deliberately still held: {still}")
    summary["registry"] = {"before": c1, "after": c2, "released": released, "must_not_send_leaks": leaks, "accepted": len(res["accepted"]),
                           "rejected": len(res["rejected"]), "mode": res["mode"]}

    # 5. cross-campaign holdout programme
    cfg = json.loads((ROOT / "config" / "holdout_program.json").read_text())
    prog = programme.run_programme(out / "run" / "programme", cfg, ROOT / "sample_external_sends.csv")
    an = prog["analysis"]
    print(f"programme: {prog['population']} contacts, global holdout {prog['global_holdout']} (persistent, logged); "
          f"NEWS-DEC treatment {prog['news_dec']['treatment']} / holdout {prog['news_dec']['holdout']}")
    print(f"WEBINAR-DEC audience {prog['webinar_dec']['audience']}: {prog['webinar_dec']['removed_with_protection']} removed (global holdout or held out of NEWS-DEC); "
          f"without protection {prog['webinar_dec']['would_have_treated_news_holdout_without_protection']} NEWS-DEC holdout contacts would have been treated")
    print(f"external send log: {prog['external_rows']} usable rows, {prog['external_rejected']} rejected; contamination pairs found {len(an['contaminated'])}; "
          f"global holdout contacts sent by someone: {len(an['global_violations'])}; campaigns refused for unlogged selection: {an['refused_campaigns']}")
    nl = prog["news_lift"]
    print(f"NEWS-DEC lift (synthetic outcomes): naive {nl['naive_lift']}, clean IPW {nl['clean_ipw_lift']}, bounds {nl['bounds_all']}, "
          f"contaminated in holdout {nl['contaminated_in_holdout']}; REACT-Q4 lift: {prog['react_q4_lift']['status']} ({prog['react_q4_lift']['reasons'][0][:48]})")
    summary["programme"] = prog
    (out / "demo_summary.json").write_text(json.dumps(summary, indent=1, sort_keys=True, default=str) + "\n")
    print(f"outputs in {out}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
