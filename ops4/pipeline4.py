"""One world shape for the demo, the CLI and the evals (SYNTHETIC DATA), plus the steps that read it.

World4 keys: t0, t1, list_id, contacts (slice 2-shaped HubSpot rows plus hs_id and joined_after_t0), subscriptions,
suppression, esp, sf (Salesforce Lead and Contact records at T0, each with "object"), sf_changes_t1 (opt-out edits
made in Salesforce between approval and send), memberships (HubSpot inclusion-segment record ids).
  s2_world      the slice 2 inputs at T0 or T1. sf_objects=("Contact",) reproduces what slice 3's connector exports.
  api_records   what each fixture API returns at T0 or T1 (late joiners appear only at T1)
  read_coverage the four accepted-or-not connector reads against local fixture servers
"""
from __future__ import annotations

import tempfile
from datetime import datetime, timedelta, timezone
from pathlib import Path

from . import ROOT
from . import connectors4 as cn, fixtures4 as fx
from cpo.util import read_csv  # noqa: E402

FMT = "%Y-%m-%dT%H:%M:%SZ"


def dt(s: str) -> datetime:
    return datetime.strptime(s, FMT).replace(tzinfo=timezone.utc)


def from_case(case: dict) -> dict:
    W = {"t0": case["t0"], "t1": case["t1"], "list_id": case["inclusion_list_id"], "contacts": [], "subscriptions": [], "suppression": [],
         "esp": [], "sf": [], "sf_changes_t1": [], "memberships": []}
    for c in case["contacts"]:
        W["contacts"].append({**{k: v for k, v in c["hs"].items() if k != "created_from"}, "joined_after_t0": c["joins_after_t0"]})
        W["subscriptions"].append(c["subscription"])
        W["esp"].append(c["esp"])
        W["sf"] += [dict(r) for r in c["sf"]]
        W["sf_changes_t1"] += [{"Id": c["sf"][ch["index"]]["Id"], "HasOptedOutOfEmail": ch["HasOptedOutOfEmail"],
                                "SystemModstamp": ch["SystemModstamp"]} for ch in c["t1_changes"]]
        if c["in_segment"]:
            W["memberships"].append({"recordId": c["hs"]["hs_id"], "membershipTimestamp": "2026-11-15T10:00:00Z"})
    return W


def _b(v) -> bool:
    return str(v).strip().lower() in ("true", "1", "yes")


def from_samples(root: Path = ROOT, t0: str = "2026-12-12T09:00:00Z", t1: str = "2026-12-12T15:00:00Z") -> dict:
    W = {"t0": t0, "t1": t1, "list_id": "77", "contacts": [], "subscriptions": read_csv(root / "sample_subscriptions.csv"),
         "suppression": read_csv(root / "sample_suppression.csv"), "esp": read_csv(root / "sample_esp_status.csv"), "sf": [],
         "sf_changes_t1": [], "memberships": []}
    for r in read_csv(root / "sample_contacts.csv"):
        W["contacts"].append({**r, "joined_after_t0": _b(r.pop("joined_after_approval", "false"))})
    for r in read_csv(root / "sample_salesforce_contacts.csv"):
        W["sf"].append({"object": "Contact", "Id": r["Id"], "Email": r["Email"], "HasOptedOutOfEmail": _b(r["HasOptedOutOfEmail"]),
                        "SystemModstamp": r["SystemModstamp"]})
    for r in read_csv(root / "sample_salesforce_leads.csv"):
        W["sf"].append({"object": "Lead", "Id": r["Id"], "Email": r["Email"], "HasOptedOutOfEmail": _b(r["HasOptedOutOfEmail"]),
                        "IsConverted": _b(r["IsConverted"]), "SystemModstamp": r["SystemModstamp"]})
    for r in read_csv(root / "sample_send_time_changes.csv"):
        W["sf_changes_t1"].append({"Id": r["Id"], "HasOptedOutOfEmail": _b(r["HasOptedOutOfEmail"]), "SystemModstamp": r["SystemModstamp"]})
    W["memberships"] = [{"recordId": r["recordId"], "membershipTimestamp": r["membershipTimestamp"]} for r in read_csv(root / "sample_inclusion_members.csv")]
    return W


def _sf_at(W: dict, at: str) -> list[dict]:
    recs = {r["Id"]: dict(r) for r in W["sf"]}
    if at == "t1":
        for ch in W["sf_changes_t1"]:
            recs[ch["Id"]].update(HasOptedOutOfEmail=ch["HasOptedOutOfEmail"], SystemModstamp=ch["SystemModstamp"])
    return list(recs.values())


def s2_world(W: dict, at: str, sf_objects=("Contact",), include_late: bool = False) -> dict:
    late = {c["contact_id"] for c in W["contacts"] if c["joined_after_t0"]}
    keep = lambda cid: include_late or cid not in late  # noqa: E731
    contacts = [{k: v for k, v in c.items() if k not in ("hs_id", "joined_after_t0")} for c in W["contacts"] if keep(c["contact_id"])]
    sf = [{"email": r["Email"], "email_opt_out": "true" if r["HasOptedOutOfEmail"] else "false", "updated_at": r["SystemModstamp"]}
          for r in _sf_at(W, at) if r["object"] in sf_objects]
    t = dt(W["t0"] if at == "t0" else W["t1"]) - timedelta(minutes=10)
    sync = {k: t.strftime(FMT) for k in ("crm", "esp", "salesforce")}
    return {"contacts": contacts, "subscriptions": [s for s in W["subscriptions"] if keep(s["contact_id"])], "suppression": W["suppression"],
            "esp": W["esp"], "salesforce": sf, "sync": sync}


def api_records(W: dict, at: str) -> dict:
    late = {c["contact_id"] for c in W["contacts"] if c["joined_after_t0"]}
    sf_c, sf_l = [], []
    for r in _sf_at(W, at):
        rec = {"attributes": {"type": r["object"]}, "Id": r["Id"], "Email": r["Email"], "HasOptedOutOfEmail": r["HasOptedOutOfEmail"],
               "SystemModstamp": r["SystemModstamp"]}
        if r["object"] == "Lead":
            rec["IsConverted"] = r.get("IsConverted", False)
            sf_l.append(rec)
        else:
            sf_c.append(rec)
    hs = [{"id": c["hs_id"], "properties": {"email": c["email"], "hs_email_optout": "true" if str(c.get("global_unsubscribe", "")).strip().lower() in ("yes", "true") else ""},
           "updatedAt": c["updated_at"] if "T" in c["updated_at"] else c["updated_at"] + "T00:00:00Z"}
          for c in W["contacts"] if at == "t1" or c["contact_id"] not in late]
    return {"sf_contact": sf_c, "sf_lead": sf_l, "hs_memberships": list(W["memberships"]), "hs_contacts": hs}


def read_coverage(W: dict, at: str, policy: dict, faults: dict | None = None, run_dir=None, crash: dict | None = None, sleep=None) -> dict:
    recs = api_records(W, at)
    now = W["t0"] if at == "t0" else W["t1"]
    w = fx.World(now, recs["sf_contact"], recs["sf_lead"], recs["hs_memberships"], recs["hs_contacts"], faults=faults or {}, list_id=W["list_id"])
    with fx.Server(w) as s:
        if run_dir is None:
            with tempfile.TemporaryDirectory() as d:
                return cn.read_all(s.url, policy["connector"], dt(now), d, W["list_id"], sleep=sleep, crash=crash)
        return cn.read_all(s.url, policy["connector"], dt(now), run_dir, W["list_id"], sleep=sleep, crash=crash)
