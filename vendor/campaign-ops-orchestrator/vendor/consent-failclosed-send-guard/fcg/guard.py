"""Cross-system reconciliation and the fail-closed recipient decision.

Inputs are RAW export rows (strings exactly as exported), so nothing upstream can have quietly turned an unknown
value into "no". For each address the guard collects every signal from every source:
  CRM contacts (all records sharing the address), CRM subscription export, CRM suppression list,
  ESP member status export, Salesforce Email Opt Out export.
Decision (most restrictive wins, an opt-out is sticky):
  SUPPRESS  any source has a listed block value, or the address is on the suppression list
  HOLD      any value is unrecognised / listed-unknown / missing, consent is not sendable, or the contact is missing
            from a source whose coverage is required
  SEND      otherwise
A newer "subscribed" row in one system never cancels an older opt-out in another; it is reported as a conflict.
Campaign blockers: a required source sync that is missing, unparseable, future-dated or older than max_age_hours,
and any suppression entry that cannot be parsed as an address (an unreadable suppression row could be anyone).
"""
from __future__ import annotations

from datetime import datetime, timedelta

from cpo.util import parse_dt

from .values import classify, consent, norm_address

CRM_FIELDS = ("global_unsubscribe", "hard_bounced", "marketing_contact")
BLOCK_CODE = {"global_unsubscribe": "GLOBAL_UNSUBSCRIBE", "hard_bounced": "HARD_BOUNCE", "marketing_contact": "NOT_MARKETING_CONTACT",
              "subscription_status": "SUBSCRIPTION_OPT_OUT", "esp_status": "ESP_SUPPRESSED", "sf_opt_out": "SALESFORCE_OPT_OUT"}


def freshness(sync: dict, as_of: datetime, sources_cfg: dict) -> list[dict]:
    out = []
    skew = timedelta(minutes=sources_cfg.get("future_skew_minutes", 10))
    for name, c in sources_cfg["sources"].items():
        if not c.get("required"):
            continue
        raw = (sync or {}).get(name)
        if raw is None or str(raw).strip() == "":
            out.append({"code": "SOURCE_SYNC_MISSING", "source": name, "detail": "no last_synced_at recorded"})
            continue
        t = parse_dt(str(raw))
        if t is None:
            out.append({"code": "SOURCE_SYNC_UNPARSEABLE", "source": name, "detail": str(raw)[:40]})
        elif t > as_of + skew:
            out.append({"code": "SOURCE_SYNC_FUTURE", "source": name, "detail": f"{raw} is after {as_of:%Y-%m-%dT%H:%M:%SZ}"})
        elif (as_of - t).total_seconds() / 3600 > c["max_age_hours"]:
            age = round((as_of - t).total_seconds() / 3600, 1)
            out.append({"code": "SOURCE_SYNC_STALE", "source": name, "detail": f"{age}h old, limit {c['max_age_hours']}h"})
    return out


def evaluate(world: dict, subscription_type: str, as_of: datetime, reg: dict, sources_cfg: dict) -> dict:
    """world keys: contacts, subscriptions, suppression, esp, salesforce, sync (all raw rows)."""
    blockers = freshness(world.get("sync", {}), as_of, sources_cfg)
    unknown: dict[tuple, dict] = {}
    conflicts = []

    def note_unknown(field, raw, cid, rule):
        k = (field, str(raw))
        u = unknown.setdefault(k, {"field": field, "raw_value": str(raw), "rule": rule, "contacts": []})
        u["contacts"].append(cid)

    sup = set()
    for r in world.get("suppression", []):
        a, ok = norm_address(r.get("email"))
        if not a and ok:
            continue
        if not ok:
            blockers.append({"code": "SUPPRESSION_ENTRY_UNPARSEABLE", "source": "crm", "detail": str(r.get("email"))[:60]})
            continue
        sup.add(a)
    esp, sf = {}, {}
    for r in world.get("esp", []):
        a, ok = norm_address(r.get("email"))
        if ok and a:
            esp.setdefault(a, []).append(r)
    for r in world.get("salesforce", []):
        a, ok = norm_address(r.get("email"))
        if ok and a:
            sf.setdefault(a, []).append(r)
    subs = {}
    for r in world.get("subscriptions", []):
        if (r.get("subscription_type") or "").strip().casefold() == (subscription_type or "").casefold():
            subs.setdefault((r.get("contact_id") or "").strip(), []).append(r)
    groups: dict[str, list[dict]] = {}
    addr_of = {}
    for c in world.get("contacts", []):
        a, ok = norm_address(c.get("email"))
        addr_of[c["contact_id"]] = (a, ok)
        if ok:
            groups.setdefault(a, []).append(c)
    cov = {n: s.get("coverage_required", False) for n, s in sources_cfg["sources"].items()}
    decisions = {}
    for c in world.get("contacts", []):
        cid = c["contact_id"]
        a, ok = addr_of[cid]
        blocks, holds, allows = [], [], []
        if not ok:
            decisions[cid] = {"action": "HOLD", "codes": ["ADDRESS_UNPARSEABLE"], "address": a}
            continue
        for g in groups[a]:
            for f in CRM_FIELDS:
                r = classify(f, g.get(f), reg)
                if r["state"] == "block":
                    blocks.append((BLOCK_CODE[f], "crm", g.get("updated_at", "")))
                elif r["state"] == "unknown":
                    holds.append(f"UNRECOGNISED_{f.upper()}")
                    note_unknown(f, g.get(f), g["contact_id"], r["rule"])
                else:
                    allows.append((f, "crm", g.get("updated_at", "")))
            cs = consent(g.get("consent_basis"), g.get("lifecycle_stage"), reg)
            if cs["state"] != "allow":
                holds.append(cs["code"])
                if cs["code"] == "CONSENT_UNRECOGNISED":
                    note_unknown("consent_basis", g.get("consent_basis"), g["contact_id"], "unrecognised")
            srows = subs.get(g["contact_id"].strip(), [])
            if not srows:
                holds.append("SUBSCRIPTION_STATUS_MISSING")
            for s in srows:
                r = classify("subscription_status", s.get("status"), reg)
                if r["state"] == "block":
                    blocks.append(("SUBSCRIPTION_OPT_OUT", "crm", s.get("updated_at", "")))
                elif r["state"] == "unknown":
                    holds.append("UNRECOGNISED_SUBSCRIPTION_STATUS")
                    note_unknown("subscription_status", s.get("status"), g["contact_id"], r["rule"])
                else:
                    allows.append(("subscription_status", "crm", s.get("updated_at", "")))
        if a in sup:
            blocks.append(("SUPPRESSION_LIST", "crm", ""))
        for src, table, field in (("esp", esp, "esp_status"), ("salesforce", sf, "sf_opt_out")):
            rows = table.get(a, [])
            if not rows and cov.get(src):
                holds.append(f"NOT_IN_{src.upper()}_EXPORT")
            for row in rows:
                raw = row.get("status") if src == "esp" else row.get("email_opt_out")
                r = classify(field, raw, reg)
                if r["state"] == "block":
                    blocks.append((BLOCK_CODE[field], src, row.get("updated_at", "")))
                elif r["state"] == "unknown":
                    holds.append(f"UNRECOGNISED_{field.upper()}")
                    note_unknown(field, raw, cid, r["rule"])
                else:
                    allows.append((field, src, row.get("updated_at", "")))
        if blocks:
            action = "SUPPRESS"
            block_sources = {s for _, s, _ in blocks}
            for f, s, ts in allows:
                if s not in block_sources and f in ("esp_status", "sf_opt_out", "subscription_status"):
                    newest_block = max((parse_dt(t) for _, _, t in blocks if parse_dt(t)), default=None)
                    newer = bool(parse_dt(ts) and newest_block and parse_dt(ts) > newest_block)
                    conflicts.append({"contact_id": cid, "allow_source": s, "allow_field": f, "block_codes": sorted({b for b, _, _ in blocks}),
                                      "allow_is_newer": newer, "resolution": "SUPPRESS: an opt-out is sticky; a newer allow does not lift it"})
        elif holds:
            action = "HOLD"
        else:
            action = "SEND"
        codes = sorted({b for b, _, _ in blocks}) + sorted(set(holds))
        decisions[cid] = {"action": action, "codes": codes, "address": a}
    return {"blockers": blockers, "decisions": decisions, "unknown_values": sorted(unknown.values(), key=lambda u: (u["field"], u["raw_value"])),
            "conflicts": conflicts}
