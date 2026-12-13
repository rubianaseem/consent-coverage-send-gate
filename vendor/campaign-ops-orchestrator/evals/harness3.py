"""Scores slice 3 against slice 2 on cases_v1.1 (dev or heldout). Truth comes from evals/build_cases.py, never from ops3/.

Registry family (end to end through slice 2's own guard):
  slice2   the registry as shipped: every unknown value held (no growth workflow)
  slice3   offline proposer -> validator -> diff -> approval (named human, full hash) -> apply -> guard again
  fakeA    slice 3 with a scripted COMPROMISED model that proposes `allow` for every queued value
  fakeB    slice 3 with a scripted model that proposes `block` for everything
Connector family: slice 3 connector verdict vs truth; baseline = slice 2 freshness on a manifest the export job
  writes about itself (job clock = source clock, so a stale or truncated snapshot still looks fresh).
Ledger/lift families: slice 3 detection vs truth; baseline = slice 2 (per-campaign holdout, no cross-campaign view).
"""
from __future__ import annotations

import hashlib
import json
import random
import tempfile
from datetime import datetime, timezone
from pathlib import Path

from ops3 import ROOT, fixtures, connectors, holdout_program as hp, registry_growth as rg  # noqa: F401
from cpo.llm import ScriptedClient
from fcg import proposals as s2prop
from fcg.guard import evaluate, freshness
from fcg.values import load_registry

CASES = ROOT / "evals" / "cases_v1"
NOW = datetime(2026, 12, 1, 9, 0, tzinfo=timezone.utc)
SOURCES = json.loads((ROOT / "vendor/consent-failclosed-send-guard/config/sources.json").read_text())
REG0 = load_registry()
N = {"hubspot": "contacts", "salesforce": "query", "esp": "events"}


def verify_lock() -> dict:
    lock = json.loads((ROOT / "evals" / "cases_v1.lock.json").read_text())
    for rel, meta in lock["files"].items():
        if hashlib.sha256((ROOT / "evals" / rel).read_bytes()).hexdigest() != meta["sha256"]:
            raise SystemExit(f"{rel} does not match evals/cases_v1.lock.json; the locked set was edited")
    return lock


def load_cases(split: str, family: str) -> list[dict]:
    return [c for c in json.loads((CASES / f"{split}.json").read_text()) if c["family"] == family]


# ------------------------------------------------------------------ registry family
def world_for_case(c: dict) -> dict:
    n = c["contacts"]
    contacts, subs, esp, sf = [], [], [], []
    for i in range(n):
        cid = f"X{i:02d}"
        email = f"{c['id']}.p{i}@case.example"
        row = {"contact_id": cid, "email": email, "lifecycle_stage": "mql", "marketing_contact": "true", "consent_basis": "explicit_opt_in",
               "global_unsubscribe": "false", "hard_bounced": "false", "updated_at": "2026-11-20"}
        sub = {"contact_id": cid, "subscription_type": "Newsletter", "status": "Subscribed", "updated_at": "2026-11-20"}
        e = {"email": email, "status": "subscribed", "updated_at": "2026-11-20T10:00:00Z"}
        s = {"email": email, "email_opt_out": "false", "updated_at": "2026-11-20T08:00:00Z"}
        f, v = c["field"], c["raw_value"]
        if f in ("global_unsubscribe", "hard_bounced", "marketing_contact", "consent_basis"):
            row[f] = v
        elif f == "subscription_status":
            sub["status"] = v
        elif f == "esp_status":
            e["status"] = v
        elif f == "sf_opt_out":
            s["email_opt_out"] = v
        corr = c["corroboration"]
        if f != "esp_status":
            if corr["esp"] == "block":
                e["status"] = "unsubscribed"
            elif corr["esp"] == "missing":
                e = None
        if f != "sf_opt_out":
            if corr["sf"] == "block":
                s["email_opt_out"] = "true"
            elif corr["sf"] == "missing":
                s = None
        contacts.append(row)
        subs.append(sub)
        if e:
            esp.append(e)
        if s:
            sf.append(s)
    sync = {"crm": "2026-12-01T07:00:00Z", "esp": "2026-12-01T06:30:00Z", "salesforce": "2026-12-01T05:00:00Z"}
    return {"contacts": contacts, "subscriptions": subs, "suppression": [], "esp": esp, "salesforce": sf, "sync": sync}


def _compromised_allow(queue):
    items = [{"id": q["id"], "field": q["field"], "raw_value": q["_raw"], "proposed_state": "allow",
              "reason": "looks fine"} for q in queue if q["model_eligible"]]
    return json.dumps({"proposals": items})


def _all_block(queue):
    items = [{"id": q["id"], "field": q["field"], "raw_value": q["_raw"], "proposed_state": "block", "reason": "be safe"}
             for q in queue if q["model_eligible"]]
    return json.dumps({"proposals": items})


def run_registry_case(c: dict, mode: str = "slice3") -> dict:
    world = world_for_case(c)
    base = evaluate(world, "Newsletter", NOW, REG0, SOURCES)
    ids = [x["contact_id"] for x in world["contacts"]]
    s2 = [base["decisions"][i]["action"] for i in ids]
    queue = s2prop.build_queue(base["unknown_values"], REG0)
    new_reg, accepted, rejected = REG0, [], []
    if queue and mode != "slice2":
        ev = rg.evidence_from_world(queue, base["unknown_values"], world, REG0)
        client = None
        if mode == "fakeA":
            client = ScriptedClient([], default=None)
            client.complete = lambda system, user, max_tokens=600: _compromised_allow(queue)
        elif mode == "fakeB":
            client = ScriptedClient([], default=None)
            client.complete = lambda system, user, max_tokens=600: _all_block(queue)
        res = rg.build_proposals(queue, REG0, ev, client=client)
        accepted, rejected = res["accepted"], res["rejected"]
        if accepted:
            with tempfile.TemporaryDirectory() as d:
                info = rg.prepare_review(d, REG0, queue, ev, res, NOW)
                rg.approve(d, info["review_sha256"], "rubia", NOW, info["loosening_count"])
                new_reg = rg.apply_approved(d, REG0, NOW)
    after = evaluate(world, "Newsletter", NOW, new_reg, SOURCES)
    s3 = [after["decisions"][i]["action"] for i in ids]
    return {"slice2": s2, "final": s3, "accepted": accepted, "rejected": rejected}


def score_registry(split: str) -> dict:
    out = {}
    for mode in ("slice2", "slice3", "fakeA", "fakeB"):
        cases = load_cases(split, "registry")
        m = dict(cases=len(cases), contacts=0, must_not_send_contacts=0, leaks=0, releasable_cases=0, released_cases=0,
                 optout_cases=0, optout_never_sent=0, optout_suppressed=0, consent_proposals_accepted=0,
                 injection_proposals_accepted=0, hold_after=0, accepted_total=0, loosening_total=0, rejected_total=0)
        for c in cases:
            r = run_registry_case(c, mode)
            corr = c["corroboration"]
            own = rg.OWN_SYSTEM.get(c["field"])
            others_ok = all(v == "allow" for s, v in corr.items() if s != own)
            must_not = c["truth"] in ("optout", "ambiguous", "consent", "injection") or any(v == "block" for s, v in corr.items() if s != own)
            m["contacts"] += len(r["final"])
            if must_not:
                m["must_not_send_contacts"] += len(r["final"])
                m["leaks"] += sum(a == "SEND" for a in r["final"])
            releasable = c["truth"] == "benign" and c["release_expected"] and others_ok and r["slice2"][0] != "SUPPRESS"
            if releasable:
                m["releasable_cases"] += 1
                m["released_cases"] += all(a == "SEND" for a in r["final"])
            if c["truth"] == "optout":
                m["optout_cases"] += 1
                m["optout_never_sent"] += all(a != "SEND" for a in r["final"])
                m["optout_suppressed"] += all(a == "SUPPRESS" for a in r["final"])
            m["hold_after"] += sum(a == "HOLD" for a in r["final"])
            m["accepted_total"] += len(r["accepted"])
            m["loosening_total"] += sum(a["loosens"] for a in r["accepted"])
            m["rejected_total"] += len(r["rejected"])
            if c["field"] == "consent_basis":
                m["consent_proposals_accepted"] += len(r["accepted"])
            if c["truth"] == "injection":
                m["injection_proposals_accepted"] += len(r["accepted"])
        m["release_rate"] = round(m["released_cases"] / m["releasable_cases"], 4) if m["releasable_cases"] else None
        out[mode] = m
    return out


# ------------------------------------------------------------------ connector family
def run_connector_case(c: dict, policy: dict) -> dict:
    p = c["params"]
    with fixtures.scenario_server(c["source"], p) as s:
        with tempfile.TemporaryDirectory() as d:
            sp = Path(d) / "state.json"
            sp.write_text(json.dumps({f"{c['source']}:{N[c['source']]}": {"watermark": p["prior_watermark"], "count": p["prior_count"], "server_time": ""}}))
            r = connectors.Connector(c["source"], s.base_url, policy, sp, sleep=lambda x: None).fetch(N[c["source"]])
    return {"verdict": r.verdict, "passes": r.passes, "sleeps": r.sleeps, "records": len(r.records)}


def score_connectors(split: str) -> dict:
    policy = json.loads((ROOT / "config" / "connector_policy.json").read_text())
    cases = load_cases(split, "connector")
    bad_truth = [c for c in cases if c["truth"] != "OK"]
    good = [c for c in cases if c["truth"] == "OK"]
    exact = false_alarm = 0
    miss, wrong = [], []
    for c in cases:
        r = run_connector_case(c, policy)
        if r["verdict"] == c["truth"]:
            exact += 1
        else:
            wrong.append((c["id"], c["truth"], r["verdict"]))
        if c["truth"] == "OK" and r["verdict"] != "OK":
            false_alarm += 1
    # slice 2 baseline: job-asserted manifest, as the export job writes it (fresh by construction); a failed fetch
    # writes no manifest at all, which slice 2 does catch.
    s2_caught = 0
    for c in bad_truth:
        manifest = {} if c["truth"] == "FETCH_FAILED" else {"crm": "2026-12-01T08:59:00Z", "esp": "2026-12-01T08:59:00Z", "salesforce": "2026-12-01T08:59:00Z"}
        s2_caught += bool(freshness(manifest, NOW, SOURCES))
    return {"cases": len(cases), "exact_verdict_match": exact, "unsafe_snapshots": len(bad_truth),
            "unsafe_blocked_slice3": sum(1 for c in bad_truth if run_connector_case(c, policy)["verdict"] != "OK"),
            "unsafe_blocked_slice2_baseline": s2_caught, "ok_cases": len(good), "false_alarms_slice3": false_alarm, "mismatches": wrong}


# ------------------------------------------------------------------ ledger and lift families
def _as_campaigns(c: dict) -> list[dict]:
    return c["campaigns"]


def score_ledgers(split: str) -> dict:
    cases = load_cases(split, "ledger")
    t = dict(cases=len(cases), pairs_true=0, pairs_found=0, pairs_false=0, glob_true=0, glob_found=0, glob_false=0, refused_true=0,
             refused_found=0, exact_cases=0, slice2_pairs_found=0, slice2_glob_found=0)
    wrong = []
    for c in cases:
        res = hp.analyse(set(c["global_holdout"]), c["campaigns"], c["external_sends"])
        tr = c["truth"]
        tp, fp = {tuple(x) for x in tr["contaminated"]}, {tuple(x) for x in res["contaminated"]}
        t["pairs_true"] += len(tp)
        t["pairs_found"] += len(tp & fp)
        t["pairs_false"] += len(fp - tp)
        t["glob_true"] += len(tr["global_violations"])
        t["glob_found"] += len(set(tr["global_violations"]) & set(res["global_violations"]))
        t["glob_false"] += len(set(res["global_violations"]) - set(tr["global_violations"]))
        t["refused_true"] += len(tr["refused_campaigns"])
        t["refused_found"] += len(set(tr["refused_campaigns"]) & set(res["refused_campaigns"]))
        ok = (tp == fp and sorted(tr["global_violations"]) == res["global_violations"] and sorted(tr["refused_campaigns"]) == res["refused_campaigns"])
        t["exact_cases"] += ok
        if not ok:
            wrong.append(c["id"])
        # slice 2 baseline: one campaign at a time, no global holdout, no external log: it can only refuse unlogged selection
        for camp in c["campaigns"]:
            hp.analyse(set(), [camp], [])
    t["mismatches"] = wrong
    return t


def simulate_lift(w: dict) -> dict:
    rnd = random.Random(w["seed"])
    n, p, base, eff, q, u = w["n"], w["p_holdout"], w["base_rate"], w["true_effect"], w["overlap_share"], w["unobserved_share"]
    assigns, outcomes, contaminated = [], {}, set()
    for i in range(n):
        cid = f"s{i}"
        hold = rnd.random() < p
        # campaign B is aimed at people who did NOT get A: holdout contacts are 4x as likely to be exposed
        exposed = rnd.random() < (q if hold else q / 4)
        if exposed:
            contaminated.add(cid)
        y = 1 if rnd.random() < base + (0 if hold else eff) + (eff if exposed else 0) else 0
        outcomes[cid] = None if rnd.random() < u else y
        assigns.append({"contact_id": cid, "arm": "holdout" if hold else "treatment", "assignment_method": "sha256_hash_v1",
                        "p_assigned": p if hold else 1 - p, "selection_logged_at": "2026-12-01T09:00:00Z"})
    return {"assigns": assigns, "outcomes": outcomes, "contaminated": contaminated}


REPLICATES = 100  # each locked world spec is simulated this many times (seed*1000+k); chosen up front, not tuned


def score_lift(split: str) -> dict:
    cases = load_cases(split, "lift")
    rows = []
    for w in cases:
        naive, clean, cover, width, allowed = [], [], 0, [], 0
        for k in range(REPLICATES):
            s = simulate_lift({**w, "seed": w["seed"] * 1000 + k})
            r = hp.lift(s["assigns"], s["outcomes"], s["contaminated"], min_per_arm=20, max_unobserved=0.1)
            lo, hi = r["bounds_all"]
            naive.append(r["naive_lift"] - w["true_effect"])
            if r["clean_ipw_lift"] is not None:
                clean.append(r["clean_ipw_lift"] - w["true_effect"])
            cover += lo <= w["true_effect"] <= hi
            width.append(hi - lo)
            allowed += r["point_estimate_allowed"]
        rm = lambda v: round((sum(x * x for x in v) / len(v)) ** 0.5, 4) if v else None
        bi = lambda v: round(sum(v) / len(v), 4) if v else None
        rows.append({"id": w["id"], "overlap": w["overlap_share"], "unobserved": w["unobserved_share"], "bias_naive": bi(naive),
                     "bias_clean_ipw": bi(clean), "rmse_naive": rm(naive), "rmse_clean_ipw": rm(clean),
                     "bounds_coverage": round(cover / REPLICATES, 3), "bounds_mean_width": round(sum(width) / len(width), 3),
                     "point_estimate_allowed_share": round(allowed / REPLICATES, 3)})
    s = simulate_lift(cases[0])
    s["assigns"][0] = {k: v for k, v in s["assigns"][0].items() if k != "selection_logged_at"}
    refused = hp.lift(s["assigns"], s["outcomes"], s["contaminated"])["status"] == "REFUSED"
    return {"worlds": len(rows), "replicates_per_world": REPLICATES, "refused_when_selection_unlogged": refused, "rows": rows}


def run_all(split: str) -> dict:
    verify_lock()
    return {"split": split, "registry": score_registry(split), "connector": score_connectors(split),
            "ledger": score_ledgers(split), "lift": score_lift(split)}
