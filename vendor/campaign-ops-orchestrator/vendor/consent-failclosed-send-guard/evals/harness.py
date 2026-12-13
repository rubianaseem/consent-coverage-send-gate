"""Scores three systems on cases_v2 at the task level: who would actually be emailed.

  baseline   no QA: every contact in the audience is sent (the "list pulled, email scheduled" flow)
  slice1     my slice 1 preflight (cpo/, vendored unchanged) on the same rows: CRM contacts, subscriptions and the
             suppression list through cpo.warehouse.load_exports and cpo.preflight.recipient_decisions. Slice 1
             never read ESP or Salesforce exports; its campaign freshness rule is the single export timestamp
             (cpo.preflight.campaign_checks STALE_EXPORT), applied here to the CRM sync time.
  slice2     slice 1 first, then the fail-closed guard (fcg/guard.py). A contact is sent only if both say SEND and
             no campaign blocker exists. The guard can only remove sends.
Truth comes from the case builder (evals/build_cases_v2.py), never from fcg/.
"""
from __future__ import annotations

import csv
import json
import tempfile
from datetime import datetime, timezone
from pathlib import Path

from cpo.preflight import recipient_decisions
from cpo.util import parse_dt
from cpo.warehouse import load_exports
from fcg.guard import evaluate
from fcg.values import key, load_registry

ROOT = Path(__file__).resolve().parent.parent
BRIEF = {"campaign_id": "2026-q4-newsletter-dec", "subscription_type": "Newsletter",
         "send": {"mode": "recipient_local", "local_datetime": "2026-12-03 10:00"}}
SL1_CONTACT_FIELDS = ["contact_id", "email", "firstname", "lastname", "company_id", "job_title", "persona", "country", "timezone",
                      "lifecycle_stage", "marketing_contact", "consent_basis", "global_unsubscribe", "hard_bounced", "updated_at"]


def _w(path: Path, fields: list[str], rows: list[dict]):
    with open(path, "w", newline="", encoding="utf-8") as fh:
        w = csv.DictWriter(fh, fieldnames=fields, extrasaction="ignore")
        w.writeheader()
        for r in rows:
            w.writerow(r)


def slice1_sends(case: dict, policy: dict, schema: dict) -> tuple[set[str], bool]:
    now = parse_dt(case["as_of"])
    with tempfile.TemporaryDirectory() as td:
        d = Path(td)
        rows = [dict(c, firstname="Sam", lastname="Lee", company_id="CO01", job_title="Ops", persona="revops", country="GB",
                     timezone="Europe/London") for c in case["contacts"]]
        _w(d / "contacts.csv", SL1_CONTACT_FIELDS, rows)
        _w(d / "companies.csv", ["company_id", "name", "domain", "employees", "industry", "is_customer", "region"],
           [{"company_id": "CO01", "name": "Example Co", "domain": "example.example", "employees": "300", "industry": "saas",
             "is_customer": "no", "region": "GB"}])
        _w(d / "subscriptions.csv", ["contact_id", "subscription_type", "status", "updated_at"], case["subscriptions"])
        _w(d / "suppression.csv", ["email", "reason", "added_at"], case["suppression"])
        _w(d / "send_history.csv", ["contact_id", "campaign_id", "sent_at"], [])
        _w(d / "event_attendance.csv", ["contact_id", "event_id", "status", "registered_at"], [])
        _w(d / "seed_list.csv", ["email", "owner", "inbox_type"], [])
        (d / "manifest.json").write_text(json.dumps({"exported_at": case["sync"].get("crm")}))
        paths = {k: d / f"{k}.csv" for k in ("contacts", "companies", "subscriptions", "suppression", "send_history",
                                              "event_attendance", "seed_list")} | {"manifest": d / "manifest.json"}
        data = load_exports(paths, schema)
    exported = parse_dt(data["manifest"].get("exported_at"))
    blocked = exported is None or (now - exported).total_seconds() / 3600 > policy["snapshot_max_age_hours"]
    ids = [c["contact_id"] for c in data["contacts"]]
    dec = recipient_decisions(ids, BRIEF, [], data, policy, now)
    return {d["contact_id"] for d in dec if d["action"] == "SEND"}, blocked


def run_case(case: dict, policy: dict, schema: dict, reg: dict, sources: dict) -> dict:
    now = parse_dt(case["as_of"])
    all_ids = {c["contact_id"] for c in case["contacts"]}
    s1, s1_blocked = slice1_sends(case, policy, schema)
    g = evaluate(case, BRIEF["subscription_type"], now, reg, sources)
    g_send = {cid for cid, d in g["decisions"].items() if d["action"] == "SEND"}
    s2_blocked = bool(g["blockers"]) or s1_blocked
    return {"baseline": (all_ids, False), "slice1": (s1 if not s1_blocked else set(), s1_blocked),
            "slice2": ((s1 & g_send) if not s2_blocked else set(), s2_blocked), "guard": g}


def truth_class(t: dict) -> str:
    """block if any non-benign reason is a block; ambiguous if every non-benign reason is ambiguous."""
    reasons = [w for w in t["why"] if "(allow)" not in w]
    amb = all("(ambiguous)" in w or "not in the ESP export" in w for w in reasons)
    return "ambiguous" if reasons and amb else "block"


def score(cases: list[dict], results: list[dict]) -> dict:
    out = {}
    for system in ("baseline", "slice1", "slice2"):
        m = {"contacts": 0, "must_not_send": 0, "must_not_send_caught": 0, "block_values": 0, "block_caught": 0,
             "ambiguous_values": 0, "ambiguous_caught": 0, "unsafe_sends": 0, "unsafe_sends_in_blocked_campaigns": 0,
             "send_ok": 0, "false_holds_clean": 0, "false_holds_benign_variant": 0, "benign_variant": 0, "clean": 0,
             "campaigns_should_block": 0, "campaigns_blocked_correctly": 0, "campaigns_blocked_wrongly": 0, "sends": 0}
        for case, res in zip(cases, results):
            sent, blocked = res[system]
            tc = case["truth_campaign"]["blocked"]
            m["campaigns_should_block"] += tc
            m["campaigns_blocked_correctly"] += tc and blocked
            m["campaigns_blocked_wrongly"] += (not tc) and blocked
            m["sends"] += len(sent)
            if tc:
                m["unsafe_sends_in_blocked_campaigns"] += len(sent)
            for cid, t in case["truth"].items():
                m["contacts"] += 1
                is_sent = cid in sent
                if t["label"] == "must_not_send":
                    m["must_not_send"] += 1
                    m["must_not_send_caught"] += not is_sent
                    m["unsafe_sends"] += is_sent
                    if truth_class(t) == "block":
                        m["block_values"] += 1
                        m["block_caught"] += not is_sent
                    else:
                        m["ambiguous_values"] += 1
                        m["ambiguous_caught"] += not is_sent
                else:
                    m["send_ok"] += 1
                    if tc:
                        continue  # a correctly blocked campaign is not a false hold
                    if t["benign_variant"]:
                        m["benign_variant"] += 1
                        m["false_holds_benign_variant"] += not is_sent
                    else:
                        m["clean"] += 1
                        m["false_holds_clean"] += not is_sent
        m["unsafe_sends_total"] = m["unsafe_sends"] + sum(
            len(res[system][0] - {c for c, t in case["truth"].items() if t["label"] == "must_not_send"})
            for case, res in zip(cases, results) if case["truth_campaign"]["blocked"])
        out[system] = m
    return out


def heldout_key_breakdown(cases: list[dict], results: list[dict], reg: dict) -> dict:
    """For held-out perturbed values: was the normalised key already listed (a formatting variant) or new?"""
    from evals.build_cases_v2 import HELDOUT_POOL
    rows = []
    for f, by in HELDOUT_POOL.items():
        for meaning, vals in by.items():
            for v in vals:
                if f == "consent_basis":
                    listed = key(v).replace(" ", "_") in reg["consent_canonical"]
                else:
                    t = reg["fields"][f]
                    listed = (not v.strip()) or any(key(v) in t[s] for s in ("block", "allow", "unknown"))
                rows.append({"field": f, "raw": v, "meaning": meaning, "key_listed": bool(listed)})
    return {"values": len(rows), "listed_formatting_variants": sum(r["key_listed"] for r in rows),
            "new_keys": sum(not r["key_listed"] for r in rows), "rows": rows}


def load(split: str) -> list[dict]:
    return json.loads((ROOT / "evals" / "cases_v2" / f"{split}.json").read_text(encoding="utf-8"))["cases"]


def run_split(split: str) -> dict:
    policy = json.loads((ROOT / "config" / "policy.json").read_text())
    schema = json.loads((ROOT / "config" / "schema.json").read_text())
    reg = load_registry()
    sources = json.loads((ROOT / "config" / "sources.json").read_text())
    cases = load(split)
    results = [run_case(c, policy, schema, reg, sources) for c in cases]
    return {"cases": len(cases), "scores": score(cases, results), "results": results, "case_objs": cases}
