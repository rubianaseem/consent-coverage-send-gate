"""Send-time Salesforce coverage gate. Calls my F2 slice 3 rig/coverage.check (vendored, unchanged) and adapts it.

HubSpot documents that a contact who is not syncing (for example outside the Salesforce inclusion segment) does not
get Salesforce's email opt-out "until the contact syncs for the first time", and that contacts created in HubSpot from
new Salesforce leads get no further updates either way unless they are in the segment. rig/coverage.py models that
for imports. Slice 4 uses it at send time with three changes made around it, not inside it:
  1. inputs   Salesforce Lead AND Contact records (both reads must be accepted), HubSpot inclusion-list memberships and
              HubSpot's own opt-out property, all from accepted connector reads. Any read not accepted -> inputs=None,
              which makes rig return COVERAGE_UNVERIFIED for every row: the whole release is HELD.
  2. emails   normalised with slice 2's norm_address (mailto:, <addr>, trailing ; , .) before rig's own trim+casefold.
  3. actions  import-time "info" findings become send-time suppressions:
                COVERAGE_OPTOUT_NOT_SYNCED  -> SUPPRESS  (Salesforce opted out, HubSpot never told)
                COVERAGE_SYNC_PENDING       -> SUPPRESS  (Salesforce opted out, the sync has not landed yet)
                COVERAGE_UNVERIFIED         -> HOLD      (fail closed)
                COVERAGE_HS_OPTOUT_NOT_IN_SF -> no change here (slice 2 already suppresses on HubSpot's own value);
                                              written to sync_gap_report.csv for the Salesforce owner
Most restrictive wins against slice 2's decision: SUPPRESS > HOLD > SEND. Nothing here writes to any system.
"""
from __future__ import annotations

from fcg.values import norm_address  # noqa: E402
from rig import coverage as rigcov  # noqa: E402  (vendored, unchanged)

from .connectors4 import ACCEPTED, READS

PROP = "hs_email_optout"
RANK = {"SEND": 0, "HOLD": 1, "SUPPRESS": 2}


def _n(e) -> str:
    a, ok = norm_address(e)
    return a if ok else (e or "").strip().casefold()


def inputs_from_reads(reads: dict, required=READS, normalise: bool = True) -> tuple[dict | None, str]:
    bad = [f"{k}={reads[k].verdict}" if k in reads else f"{k}=not_read" for k in required if k not in reads or reads[k].verdict not in ACCEPTED]
    if bad:
        return None, "coverage reads not accepted: " + ", ".join(bad)
    n = _n if normalise else (lambda e: e or "")
    hs = [{"id": str(c["id"]), "properties": {"email": n(c["properties"].get("email")), PROP: c["properties"].get(PROP, "")}}
          for c in reads["hs_contacts"].data]
    sf = []
    for k in ("sf_contact", "sf_lead"):
        if k in reads:
            sf += [{**r, "Email": n(r.get("Email"))} for r in reads[k].data]
    return {"hs_contacts": hs, "memberships": list(reads["hs_memberships"].data), "sf_records": sf}, ""


def evaluate(contacts: list[dict], inputs: dict | None, unverified_reason: str = "", policy: dict | None = None,
             normalise: bool = True, sync_pending_suppresses: bool = True) -> dict:
    """contacts: slice 2-shaped HubSpot rows (contact_id, email). Returns per-contact coverage actions + a gap report."""
    policy = policy or {}
    n = _n if normalise else (lambda e: e or "")
    rows = [[n(c.get("email")), ""] for c in contacts]
    mapping = [{"target": "email", "index": 0, "status": "mapped"}, {"target": PROP, "index": 1, "status": "mapped"}]
    records = {}
    syncing = {}
    if inputs is not None:
        members = {str(m["recordId"]) for m in inputs["memberships"]}
        for h in inputs["hs_contacts"]:
            e = h["properties"]["email"]
            records[e] = {PROP: "true" if str(h["properties"].get(PROP, "")).lower() == "true" else "false"}
            syncing[e] = h["id"] in members
        for i, c in enumerate(contacts):
            rows[i][1] = "true" if records.get(rows[i][0], {}).get(PROP) == "true" else ""
    res = rigcov.check(["email", PROP], rows, mapping, records, inputs, PROP, unverified_reason)
    out = {c["contact_id"]: {"action": "SEND", "codes": [], "syncing": syncing.get(rows[i][0])} for i, c in enumerate(contacts)}
    gaps = []
    act = {"COVERAGE_OPTOUT_NOT_SYNCED": policy.get("optout_not_synced_action", "SUPPRESS"),
           "COVERAGE_SYNC_PENDING": policy.get("sync_pending_action", "SUPPRESS") if sync_pending_suppresses else "SEND",
           "COVERAGE_UNVERIFIED": policy.get("unverified_action", "HOLD")}
    for f in res["findings"]:
        c = contacts[f["row"] - 1]
        d = out[c["contact_id"]]
        a = act.get(f["code"], "SEND")
        if RANK[a] > RANK[d["action"]]:
            d["action"] = a
        d["codes"].append(f["code"])
        if f["code"] in ("COVERAGE_OPTOUT_NOT_SYNCED", "COVERAGE_HS_OPTOUT_NOT_IN_SF", "COVERAGE_SYNC_PENDING"):
            gaps.append({"contact_id": c["contact_id"], "code": f["code"], "severity": f["severity"], "detail": f["detail"],
                         "fix": {"COVERAGE_OPTOUT_NOT_SYNCED": "add to the inclusion segment or set the HubSpot opt-out by hand after review",
                                 "COVERAGE_HS_OPTOUT_NOT_IN_SF": "tell the Salesforce owner; reps emailing from Salesforce would not see it",
                                 "COVERAGE_SYNC_PENDING": "wait for the sync, then re-run the plan"}[f["code"]]})
    return {"decisions": out, "gaps": gaps, "stats": res["stats"], "verified": inputs is not None, "reason": unverified_reason}


def combine(s2_action: str, cov_action: str) -> str:
    return s2_action if RANK[s2_action] >= RANK[cov_action] else cov_action
