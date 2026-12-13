"""Sync-coverage check: an opt-out recorded in Salesforce does not reach HubSpot for a contact that is not syncing.

HubSpot documents that if a contact is not currently syncing (for example outside the Salesforce inclusion segment), "the
email opt-out status won't sync from either system until the contact syncs for the first time". So an import that creates
or updates such a contact in HubSpot produces a mailable record even though Salesforce says opted out.
This module uses a simplified model of that behaviour (documented in docs/ARCHITECTURE.md):
  syncing      = the HubSpot record id is a member of the inclusion list (read via the paged memberships connector)
  sf_opted_out = ANY Salesforce lead or contact with the same normalised email has HasOptedOutOfEmail true (fail safe)
Per import row:
  COVERAGE_OPTOUT_NOT_SYNCED    high, row held: Salesforce opted out, HubSpot not opted out (or new), not syncing,
                                and the row itself does not set the opt-out
  COVERAGE_HS_OPTOUT_NOT_IN_SF  medium, review only: HubSpot opted out, Salesforce record not opted out, not syncing
  COVERAGE_SYNC_PENDING         info: Salesforce opted out, syncing; the sync carries it
  COVERAGE_UNVERIFIED           high, every row held: any coverage connector was not accepted (fail closed)
Emails are compared after trimming and case folding; nothing here writes to either system.
"""
from __future__ import annotations

from cig.registry import norm_cell


def norm_email(e: str) -> str:
    return (e or "").strip().casefold()


def check(headers: list[str], rows: list[list[str]], mapping: list[dict], records: dict, inputs: dict | None, optout_prop: str,
          unverified_reason: str = "") -> dict:
    col = {d["target"]: d["index"] for d in mapping if d.get("status") == "mapped" and d.get("target")}
    ei, oi = col.get("email"), col.get(optout_prop)
    findings = []
    stats = {"rows": len(rows), "not_synced_optout": 0, "hs_optout_not_in_sf": 0, "sync_pending": 0, "unverified": 0}
    if inputs is None:
        for n in range(1, len(rows) + 1):
            findings.append({"code": "COVERAGE_UNVERIFIED", "severity": "high", "row": n, "property": optout_prop,
                             "detail": f"sync coverage could not be verified ({unverified_reason}); row held (fail closed)"})
        stats["unverified"] = len(rows)
        return {"findings": findings, "stats": stats}
    ids = {norm_email(c["properties"]["email"]): c["id"] for c in inputs["hs_contacts"]}
    members = {m["recordId"] for m in inputs["memberships"]}
    sf: dict[str, list[dict]] = {}
    for r in inputs["sf_records"]:
        sf.setdefault(norm_email(r.get("Email")), []).append(r)
    recs = {norm_email(k): v for k, v in records.items()}
    for n, r in enumerate(rows, 1):
        if ei is None or ei >= len(r):
            continue
        e = norm_email(r[ei])
        sfr = sf.get(e, [])
        sf_out = any(bool(x.get("HasOptedOutOfEmail")) for x in sfr)
        hs = recs.get(e)
        hs_out = bool(hs) and str(hs.get(optout_prop, "")).lower() == "true"
        syncing = ids.get(e) in members if e in ids else False
        sets_out = oi is not None and oi < len(r) and norm_cell(r[oi]) in ("true", "yes", "1")
        objs = ",".join(sorted({(x.get("attributes") or {}).get("type", "?") for x in sfr}))
        if sf_out and not hs_out and not syncing and not sets_out:
            stats["not_synced_optout"] += 1
            conflict = " (Salesforce records disagree; opted out wins)" if len({bool(x.get('HasOptedOutOfEmail')) for x in sfr}) > 1 else ""
            findings.append({"code": "COVERAGE_OPTOUT_NOT_SYNCED", "severity": "high", "row": n, "property": optout_prop,
                             "detail": f"Salesforce {objs} is opted out{conflict}; this contact is {'new to' if not hs else 'not syncing with'} "
                                       "HubSpot, so the opt-out will not arrive until first sync; row held"})
        elif hs_out and sfr and not sf_out and not syncing:
            stats["hs_optout_not_in_sf"] += 1
            findings.append({"code": "COVERAGE_HS_OPTOUT_NOT_IN_SF", "severity": "medium", "row": n, "property": optout_prop,
                             "detail": "HubSpot is opted out but the Salesforce record is not, and they are not syncing; tell the Salesforce owner"})
        elif sf_out and syncing and not hs_out:
            stats["sync_pending"] += 1
            findings.append({"code": "COVERAGE_SYNC_PENDING", "severity": "info", "row": n, "property": optout_prop,
                             "detail": "Salesforce opted out and the contact is syncing; the sync should carry it"})
    return {"findings": findings, "stats": stats}
