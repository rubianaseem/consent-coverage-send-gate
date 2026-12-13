"""End-to-end slice 4 demo on synthetic data. Local only: fixture servers on 127.0.0.1, MockESP, no credentials, no
real sends, no CRM writes. Usage: python run_demo.py [--out outputs/demo]   (the folder must not exist yet)
Runs with no API key. If ANTHROPIC_API_KEY is set, the registry step also asks Claude for proposals (validated, and a
model can never loosen on its own); without a key that step is the offline deterministic proposer, and says so."""
from __future__ import annotations

import argparse
import json
import shutil
import sys
from datetime import timedelta
from pathlib import Path

import ops4
from ops4 import ROOT, S3, pipeline4 as P, registry4 as r4, release, screen4
from cpo.esp_mock import MockESP, SimulatedCrash  # noqa: E402
from cpo.llm import get_client  # noqa: E402
from cpo.util import read_csv, sha256_file  # noqa: E402
from fcg import proposals as s2prop  # noqa: E402
from fcg.guard import evaluate  # noqa: E402
from fcg.values import load_registry  # noqa: E402
from ops3 import registry_growth as rg  # noqa: E402

S2V = S3 / "vendor" / "consent-failclosed-send-guard"


def vendor_drift() -> tuple[int, int]:
    pins = (ROOT / "vendor" / "VENDOR.sha256").read_text().splitlines()
    bad = sum(sha256_file(ROOT / "vendor" / l.split("  ", 1)[1]) != l.split("  ", 1)[0] for l in pins)
    return bad, len(pins)


def esc(s: str) -> str:
    return json.dumps(s, ensure_ascii=True)


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--out", default=str(ROOT / "outputs" / "demo"))
    a = ap.parse_args()
    out = Path(a.out)
    if out.exists():
        print(f"{out} exists; pass a new --out folder (nothing is overwritten)")
        return 2
    out.mkdir(parents=True)
    pol = json.loads((ROOT / "config" / "coverage_policy.json").read_text())
    sources = json.loads((S2V / "config" / "sources.json").read_text())
    sym = json.loads((ROOT / "config" / "symbols.json").read_text())
    reg0 = load_registry(S2V / "config" / "flag_values.json")
    W = P.from_samples()
    t0, t1 = P.dt(W["t0"]), P.dt(W["t1"])
    truth = {r["contact_id"]: r["truth"] for r in read_csv(ROOT / "sample_truth.csv")}
    summary = {}
    bad, n = vendor_drift()
    print(f"vendored files differing from their SHA-256 pins: {bad} of {n}")

    # 1. slice 2 (vendored) on the exports slice 3 would produce: Salesforce Contact only
    w0 = P.s2_world(W, "t0")
    g = evaluate(w0, "Newsletter", t0, reg0, sources)
    acts = {k: d["action"] for k, d in g["decisions"].items()}
    s3_sends = sorted(k for k, v in acts.items() if v == "SEND")
    print(f"slice 3 as shipped would send to {len(s3_sends)}: {', '.join(s3_sends)}")
    print(f"  of which must_not_send by sample_truth.csv: {', '.join(c for c in s3_sends if truth[c] == 'must_not_send') or 'none'}")

    # 2. registry growth for held values: slice 4 proposer -> slice 3 validator -> hash-bound review -> named human
    queue = s2prop.build_queue(g["unknown_values"], reg0)
    queue, hidden = screen4.harden_queue(queue, sym)
    ev = rg.evidence_from_world(queue, g["unknown_values"], w0, reg0)
    client = get_client()
    res = r4.build_proposals4(queue, reg0, ev, client=client)
    print(f"held values queued: {len(queue)} ({hidden} newly hidden as instruction-shaped); proposer: "
          f"{'offline deterministic + Claude (validated, cannot loosen alone)' if client else 'offline deterministic (no ANTHROPIC_API_KEY, no model call)'}")
    for x in res["accepted"]:
        print(f"  proposal {x['field']} {esc(x['raw_value'])} -> {x['proposed_state']} ({x['proposer']})")
    rdir = out / "registry_review"
    info = r4.prepare_review4(rdir, reg0, queue, ev, res, t0)
    for who in ("claude", "n8n-bot"):
        try:
            r4.approve4(rdir, info["review_sha256"], who, t0, info["loosening_count"])
        except rg.RegistryApprovalError as e:
            print(f"  registry approve as {who!r} -> refused: {e}")
    r4.approve4(rdir, info["review_sha256"], "rubia", t0, info["loosening_count"])
    reg1 = r4.apply4(rdir, reg0, t0)
    (rdir / "registry_approved.json").write_text(json.dumps(reg1, indent=1, sort_keys=True, ensure_ascii=True) + "\n")
    print(f"  approved by rubia: {info['changes']} exact keys ({info['loosening_count']} loosen); values still held: {len(res['unchanged_unknown'])}")

    # 3. send-time coverage reads at plan time (Salesforce throttles the Lead read once), then the plan
    r0 = P.read_coverage(W, "t0", pol, faults={"sf_lead": "429x1"}, run_dir=out / "reads_t0")
    print("coverage reads at T0: " + ", ".join(f"{k} {v.verdict} ({len(v.data or [])} rows{', waited ' + str(v.sleeps) + ' s' if v.sleeps else ''})" for k, v in r0.items()))
    run = out / "release"
    p = release.plan(run, "2026-12-newsletter", w0, "Newsletter", t0, reg1, sources, r0, registry_label="approved in registry_review/")
    print(f"plan: SEND {p['counts']['SEND']}, HOLD {p['counts']['HOLD']}, SUPPRESS {p['counts']['SUPPRESS']}; "
          f"slice 2 said SEND but coverage stopped: {', '.join(p['moved']) or 'none'}")
    print(f"sync gap report: {len(p['gaps'])} rows -> {', '.join(sorted({g_['code'] for g_ in p['gaps']}))}")

    # 4. approval: refusals, then a named human
    ta = t0 + timedelta(minutes=20)
    for who, ack in (("claude", p["counts"]["SEND"]), ("rubia", 99), ("rubia", None)):
        try:
            release.approve(run, p["review_sha256"], who, ta, ack)
        except release.ReleaseError as e:
            print(f"approve as {who!r} ack={ack} -> refused: {e}")
    release.approve(run, p["review_sha256"], "rubia", ta, p["counts"]["SEND"])
    print(f"approved by rubia (Rubia Naseem): bundle sha256 {p['review_sha256'][:16]}..., {p['counts']['SEND']} recipients")

    # 5. tamper check on a copy: an edited plan voids the approval
    tam = out / "tampered"
    shutil.copytree(run, tam)
    pl = json.loads((tam / "release_plan.json").read_text())
    pl["recipients"][1]["final_action"] = "SEND"
    (tam / "release_plan.json").write_text(json.dumps(pl, indent=1, sort_keys=True) + "\n")
    try:
        release.execute(tam, t1, {}, MockESP(out / "esp_tampered.json"))
    except release.ReleaseError as e:
        print(f"execute after editing release_plan.json -> refused: {e}")

    # 6. send time: the Salesforce Lead read is down, so nothing is sent
    r1_bad = P.read_coverage(W, "t1", pol, faults={"sf_lead": "unavailable"}, run_dir=out / "reads_t1_bad")
    ex0 = release.execute(run, t1, r1_bad, MockESP(out / "esp.json"))
    print(f"execute with the Lead read failing ({r1_bad['sf_lead'].detail}) -> {ex0['status']}, sent {ex0['sent']}")

    # 7. send time again: reads recover; someone tries to add a late joiner; the ESP dies after accepting one row
    r1 = P.read_coverage(W, "t1", pol, run_dir=out / "reads_t1")
    esp = MockESP(out / "esp.json", faults=[None, "crash_after_accept"])
    try:
        release.execute(run, t1, r1, esp, extra_candidates=["D14"])
    except SimulatedCrash as e:
        print(f"execute: {e}; resuming")
    ex = release.execute(run, t1, r1, MockESP(out / "esp.json"), extra_candidates=["D14"])
    print(f"execute -> {ex['status']}: refused additions {ex['refused_additions']}; removed at send time "
          f"{ {k: v for k, v in ex['removed_at_execution'].items()} }; sent this run {ex['sent']}, "
          f"accepted previously {ex['accepted_previously']}, skipped (logged) {ex['skipped_logged']}")
    esp_state = json.loads((out / "esp.json").read_text())
    sent = sorted(ex["final_recipients"])
    mns = [c for c in sent if truth.get(c) == "must_not_send"]
    print(f"recipients at the mock ESP: {len(esp_state['accepted'])} unique ({', '.join(sent)})")
    print(f"must_not_send contacts sent: {len(mns)} of {sum(v == 'must_not_send' for v in truth.values())}; "
          f"sendable contacts sent: {sum(truth[c] == 'send' for c in sent)} of {sum(v == 'send' for v in truth.values())}")
    summary = {"slice3_as_shipped_sends": s3_sends, "plan_counts": p["counts"], "moved": p["moved"], "sent": sent, "must_not_send_sent": mns,
               "registry_changes": info["changes"], "held_execution_status": ex0["status"]}
    (out / "demo_summary.json").write_text(json.dumps(summary, indent=1, sort_keys=True) + "\n")
    print(f"files: {out.relative_to(ROOT) if out.is_relative_to(ROOT) else out}/ (release/release_review.md, release/sync_gap_report.csv, release/audit.jsonl)")
    return 0


if __name__ == "__main__":
    sys.exit(main())
