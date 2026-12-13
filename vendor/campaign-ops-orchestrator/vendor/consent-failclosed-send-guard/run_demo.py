"""End-to-end demo on synthetic data, offline. python run_demo.py

plan (slice 1 then the guard) -> show -> refused approvals -> named-human approval -> mock send with a 429 ->
re-run send (idempotent) -> attribution (refuses when it should) -> edit-after-approval check -> verify.
Writes outputs/demo/ and outputs/demo_transcript.txt. Nothing leaves this machine.
"""
from __future__ import annotations

import contextlib
import io
import json
import shutil
from datetime import datetime, timezone
from pathlib import Path

from cpo.esp_mock import MockESP
from cpo.util import read_csv, read_plain_csv
from fcg import approval, lift, pipeline, sender

ROOT = Path(__file__).resolve().parent
OUT = ROOT / "outputs" / "demo"
CFG = {n: json.loads((ROOT / "config" / f"{n}.json").read_text()) for n in ("approvers", "sources", "policy", "holdout")}


def main():
    if OUT.exists():
        shutil.rmtree(OUT)  # only this demo's own output folder
    buf = io.StringIO()
    with contextlib.redirect_stdout(buf):
        _demo()
    text = buf.getvalue()
    print(text, end="")
    (ROOT / "outputs" / "demo_transcript.txt").write_text(text)


def _try(label, fn):
    try:
        fn()
        print(f"{label} -> allowed")
    except approval.ApprovalError as e:
        print(f"{label} -> refused: {e}")


def _demo():
    r = pipeline.run(ROOT / "briefs" / "december_newsletter.json", pipeline.default_inputs(), OUT, "2026-12-01T09:00:00Z")
    rep = r["report"]
    c = rep["final_counts"]
    print(f"slice 1 would send {rep['slice1_sends']}; after the guard SEND {c.get('SEND', 0)}, HOLDOUT {c.get('HOLDOUT', 0)}, "
          f"HOLD {c.get('HOLD', 0)}, SUPPRESS {c.get('SUPPRESS', 0)}; caught only by slice 2: {rep['caught_only_by_slice2']}")
    for d in rep["decisions"]:
        if d["caught_only_by_slice2"]:
            print(f"  {d['contact_id']}  slice 1 SEND -> {d['guard_action']:<8} {' '.join(d['guard_codes'])}")
    for q in read_plain_csv(OUT / "unknown_values.csv"):
        print(f"  queued {q['id']} {q['field']} = {q['raw_value']!r}")
    print(f"bundle sha256 {r['bundle_sha256'][:16]}... approvable={r['approvable']}")
    t1 = datetime(2026, 12, 1, 10, tzinfo=timezone.utc)
    _try("approve as 'claude'", lambda: approval.approve(OUT, r["bundle_sha256"], "claude", t1, CFG["approvers"], r["held"]))
    _try("approve without --ack-holds", lambda: approval.approve(OUT, r["bundle_sha256"], "rubia", t1, CFG["approvers"], None))
    rec = approval.approve(OUT, r["bundle_sha256"], "rubia", t1, CFG["approvers"], r["held"])
    print(f"approved by {rec['approver_name']} (ack {rec['ack_holds']} holds) until {rec['expires_at']}")
    t2 = datetime(2026, 12, 1, 11, tzinfo=timezone.utc)
    sync = json.loads((ROOT / "sample_sync_manifest.json").read_text())
    esp = MockESP(OUT / "mock_esp_state.json", faults=[None, 429])
    n = sender.send(OUT, t2, esp, sync, CFG["sources"], CFG["policy"], sleep=lambda s: None)
    print(f"mock send: {n['accepted']} accepted, {n['retries']} retry after 429 (Retry-After honoured)")
    n2 = sender.send(OUT, t2, MockESP(OUT / "mock_esp_state.json"), sync, CFG["sources"], CFG["policy"], sleep=lambda s: None)
    print(f"send again: {n2['accepted']} new, {n2['skipped_logged']} skipped as already logged")
    rows = read_plain_csv(OUT / "audience_assignment.csv")
    outcomes = {x["contact_id"]: x["registered"] for x in read_csv(ROOT / "sample_outcomes.csv")}
    first = min(x["scheduled_utc"] for x in read_plain_csv(OUT / "guarded_send_plan.csv") if x["row_type"] == "recipient")
    res = lift.estimate(rows, outcomes, sender.sent_contact_ids(OUT), first, CFG["holdout"])
    print(f"lift on this run: {res['status']} ({', '.join(res['reason_codes'])}); descriptive {json.dumps(res['descriptive'], sort_keys=True)}")
    legacy = read_csv(ROOT / "sample_legacy_audience.csv")
    res2 = lift.estimate(legacy, outcomes, sender.sent_contact_ids(OUT), first, CFG["holdout"])
    print(f"lift on the legacy audience file: {res2['status']} ({', '.join(res2['reason_codes'])}); naive would have said {lift.naive_lift(legacy, outcomes)}")
    plan = OUT / "guarded_send_plan.csv"
    orig = plan.read_bytes()
    plan.write_bytes(orig + b"recipient,C102,liam.byrne@harbourledger.example,A,2026-12-03T10:00:00Z,,\n")
    _try("send after adding a row to the approved plan", lambda: sender.send(OUT, t2, MockESP(OUT / "mock_esp_state.json"), sync, CFG["sources"], CFG["policy"]))
    plan.write_bytes(orig)
    stale = dict(sync, esp="2026-11-30T06:30:00Z")
    _try("send with an ESP sync that is now 28.5h old", lambda: sender.send(OUT, t2, MockESP(OUT / "mock_esp_state.json"), stale, CFG["sources"], CFG["policy"]))
    from cpo.audit import verify
    print("audit chains: " + ", ".join(f"{f} {verify(OUT / f)[1]}" for f in ("audit.jsonl", "approvals.jsonl", "send_log.jsonl")))


if __name__ == "__main__":
    main()
