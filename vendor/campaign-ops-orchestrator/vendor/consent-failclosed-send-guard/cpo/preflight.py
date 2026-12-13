"""Preflight QA: every check that must pass before a send plan can be approved.

Two levels:
  - Campaign blockers (any one blocks approval of the whole plan): stale export, unknown subscription type,
    token problems, missing unsubscribe link, link/UTM problems, seed list too small, send time in the past,
    outside the send window or on a weekend, empty send list, quarantined audience request.
  - Recipient decisions, first matching gate wins (all matches are recorded):
      EXCLUDE  INVALID_EMAIL
      SUPPRESS SUPPRESSION_LIST, GLOBAL_UNSUBSCRIBE, HARD_BOUNCE, SUBSCRIPTION_OPT_OUT
      EXCLUDE  NOT_MARKETING_CONTACT, DUPLICATE_EMAIL
      HOLD     ROLE_ADDRESS, CONSENT_UNKNOWN, CONSENT_LEGITIMATE_INTEREST, CONSENT_SOFT_OPT_IN_NOT_CUSTOMER, TZ_INVALID
      DEFER    FREQUENCY_CAP, SEND_WINDOW (fixed-UTC sends only)
      SEND
Duplicate records that share an email are merged most-restrictive-first: if any copy is unsubscribed, bounced or
not a marketing contact, every copy is.
Gate order and consent rules mirror my email-marketing-agent; the policy values are not legal advice.
"""
from __future__ import annotations

import re
from datetime import datetime, timedelta, timezone
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from .drafts import render, token_issues, tokens_used
from .links import extract_links, link_issues
from .util import parse_dt
from .warehouse import EMAIL_RE

SUPPRESS_CODES = ("SUPPRESSION_LIST", "GLOBAL_UNSUBSCRIBE", "HARD_BOUNCE", "SUBSCRIPTION_OPT_OUT")
CONSENT_CODES = ("NOT_MARKETING_CONTACT", "CONSENT_UNKNOWN", "CONSENT_LEGITIMATE_INTEREST", "CONSENT_SOFT_OPT_IN_NOT_CUSTOMER")
ACTION = {"INVALID_EMAIL": "EXCLUDE", "NOT_MARKETING_CONTACT": "EXCLUDE", "DUPLICATE_EMAIL": "EXCLUDE",
          **{c: "SUPPRESS" for c in SUPPRESS_CODES}, "ROLE_ADDRESS": "HOLD", "CONSENT_UNKNOWN": "HOLD",
          "CONSENT_LEGITIMATE_INTEREST": "HOLD", "CONSENT_SOFT_OPT_IN_NOT_CUSTOMER": "HOLD", "TZ_INVALID": "HOLD",
          "FREQUENCY_CAP": "DEFER", "SEND_WINDOW": "DEFER", "SEND": "SEND"}
GATE_ORDER = ["INVALID_EMAIL", *SUPPRESS_CODES, "NOT_MARKETING_CONTACT", "DUPLICATE_EMAIL", "ROLE_ADDRESS",
              "CONSENT_UNKNOWN", "CONSENT_LEGITIMATE_INTEREST", "CONSENT_SOFT_OPT_IN_NOT_CUSTOMER", "TZ_INVALID",
              "FREQUENCY_CAP", "SEND_WINDOW"]


def _hm(s: str) -> tuple[int, int]:
    h, m = s.split(":")
    return int(h), int(m)


def _in_window(local: datetime, policy: dict) -> tuple[bool, str]:
    w = policy["send_window"]
    if w.get("weekdays_only") and local.weekday() >= 5:
        return False, "weekend"
    start, end = _hm(w["start"]), _hm(w["end"])
    if not (start <= (local.hour, local.minute) < end):
        return False, f"local time {local:%H:%M} outside {w['start']}-{w['end']}"
    return True, ""


def resolve_tz(value: str, policy: dict) -> tuple[ZoneInfo | None, str]:
    """Blank -> account time zone (what HubSpot does for recipient-time-zone sends). Invalid -> None (hold)."""
    v = (value or "").strip()
    if not v:
        return ZoneInfo(policy["account_timezone"]), "TZ_FALLBACK_ACCOUNT"
    if "/" not in v:  # abbreviations and offsets like BST or GMT+1 are ambiguous; ZoneInfo would accept some
        return None, "TZ_INVALID"
    try:
        return ZoneInfo(v), ""
    except (ZoneInfoNotFoundError, ValueError):
        return None, "TZ_INVALID"


def send_time_for(brief: dict, tz: ZoneInfo) -> datetime | None:
    s = brief.get("send", {})
    if s.get("mode") == "fixed_utc":
        return parse_dt(s.get("utc_datetime"))
    try:
        local = datetime.strptime(s.get("local_datetime", ""), "%Y-%m-%d %H:%M").replace(tzinfo=tz)
    except ValueError:
        return None
    return local.astimezone(timezone.utc)


def campaign_checks(brief: dict, variants: list[dict], data: dict, schema: dict, policy: dict, now: datetime) -> tuple[list[dict], list[dict]]:
    """Returns (blockers, seed_rows)."""
    b = []
    cid = brief.get("campaign_id", "")
    if not re.match(policy["utm"]["campaign_pattern"], cid or ""):
        b.append({"code": "CAMPAIGN_ID_PATTERN", "detail": cid})
    exported = parse_dt(data["manifest"].get("exported_at"))
    if exported is None or (now - exported).total_seconds() / 3600 > policy["snapshot_max_age_hours"]:
        b.append({"code": "STALE_EXPORT", "detail": f"exported_at {data['manifest'].get('exported_at')}"})
    if brief.get("subscription_type") not in schema["subscription_types"]:
        b.append({"code": "SUBSCRIPTION_TYPE_UNKNOWN", "detail": str(brief.get("subscription_type"))})
    if brief.get("promoted_event_id") and brief["promoted_event_id"] not in schema["events"]:
        b.append({"code": "EVENT_UNKNOWN", "detail": brief["promoted_event_id"]})
    for v in variants:
        for i in token_issues(v.get("subject", "") + "\n" + v.get("body", ""), schema):
            b.append({**i, "variant": v["id"]})
        if "{{unsubscribe_link}}" not in v.get("body", ""):
            b.append({"code": "UNSUBSCRIBE_MISSING", "variant": v["id"]})
    for url in extract_links(brief, variants):
        b += link_issues(url, cid, policy)
    s = brief.get("send", {})
    acct = ZoneInfo(policy["account_timezone"])
    if s.get("mode") == "recipient_local":
        try:
            local = datetime.strptime(s.get("local_datetime", ""), "%Y-%m-%d %H:%M")
        except ValueError:
            b.append({"code": "SEND_TIME_INVALID", "detail": str(s.get("local_datetime"))})
        else:
            ok, why = _in_window(local, policy)
            if not ok:
                b.append({"code": "SEND_ON_WEEKEND" if why == "weekend" else "SEND_OUTSIDE_WINDOW", "detail": why})
            # per-recipient zones are checked again after decisions (pipeline.package)
            if local.replace(tzinfo=acct).astimezone(timezone.utc) <= now:
                b.append({"code": "SEND_TIME_PASSED", "detail": "local send time already passed in the account time zone"})
    elif s.get("mode") == "fixed_utc":
        t = parse_dt(s.get("utc_datetime"))
        if t is None:
            b.append({"code": "SEND_TIME_INVALID", "detail": str(s.get("utc_datetime"))})
        elif t <= now:
            b.append({"code": "SEND_TIME_PASSED", "detail": s.get("utc_datetime")})
    else:
        b.append({"code": "SEND_MODE_UNKNOWN", "detail": str(s.get("mode"))})
    sup = {r["email"] for r in data["suppression"]}
    sp = policy["seed_list"]
    seeds = [x for x in data["seeds"] if EMAIL_RE.match(x["email"]) and x["email"].split("@")[1] in sp["internal_domains"]
             and x["email"] not in sup]
    if len(seeds) < sp["min_seeds"]:
        b.append({"code": "SEED_LIST_TOO_SMALL", "detail": f"{len(seeds)} valid internal seeds, need {sp['min_seeds']}"})
    return b, seeds


def recipient_decisions(segment: list[str], brief: dict, variants: list[dict], data: dict, policy: dict, now: datetime,
                        planned_sends: dict | None = None) -> list[dict]:
    contacts = {c["contact_id"]: c for c in data["contacts"]}
    companies = {c["company_id"]: c for c in data["companies"]}
    sup = {r["email"] for r in data["suppression"]}
    st = brief.get("subscription_type")
    sub_status = {(r["contact_id"], r["subscription_type"]): r["status"] for r in data["subscriptions"]}
    roles = set(policy["role_local_parts"])
    cons = policy["consent"]
    cap = policy["frequency_cap"]
    planned_sends = planned_sends or {}
    # most-restrictive merge across records that share an email
    by_email: dict[str, list[dict]] = {}
    for c in data["contacts"]:
        by_email.setdefault(c["email"], []).append(c)
    hist: dict[str, list] = {}
    for h in data["send_history"]:
        hist.setdefault(h["contact_id"], []).append(parse_dt(h["sent_at"]) if h["sent_at"] else None)
    seen_emails: set[str] = set()
    tokens = [t for v in variants for t in tokens_used(v.get("subject", "") + v.get("body", ""))]
    out = []
    for cid in sorted(segment):
        c = contacts[cid]
        e = c["email"]
        group = by_email.get(e, [c])
        codes, notes = [], []
        if not EMAIL_RE.match(e):
            codes.append("INVALID_EMAIL")
        if e in sup:
            codes.append("SUPPRESSION_LIST")
        if any(g["global_unsubscribe"] for g in group):
            codes.append("GLOBAL_UNSUBSCRIBE")
        if any(g["hard_bounced"] for g in group):
            codes.append("HARD_BOUNCE")
        if any(sub_status.get((g["contact_id"], st)) == "unsubscribed" for g in group):
            codes.append("SUBSCRIPTION_OPT_OUT")
        if any(not g["marketing_contact"] for g in group):
            codes.append("NOT_MARKETING_CONTACT")
        if e in seen_emails:
            codes.append("DUPLICATE_EMAIL")
        seen_emails.add(e)
        local_part = e.split("@")[0] if "@" in e else ""
        if local_part in roles:
            codes.append("ROLE_ADDRESS")
        basis = c["consent_basis"]
        if not basis:
            codes.append("CONSENT_UNKNOWN")
        elif basis in cons["hold_for_review"]:
            codes.append("CONSENT_LEGITIMATE_INTEREST")
        elif basis == "soft_opt_in" and c["lifecycle_stage"] not in cons["soft_opt_in_lifecycle"]:
            codes.append("CONSENT_SOFT_OPT_IN_NOT_CUSTOMER")
        tz, tznote = resolve_tz(c["timezone"], policy)
        send_utc = local_str = None
        if tz is None:
            codes.append("TZ_INVALID")
        else:
            if tznote:
                notes.append(tznote)
            send_utc = send_time_for(brief, tz)
            if send_utc is not None:
                local = send_utc.astimezone(tz)
                local_str = local.strftime("%Y-%m-%d %H:%M %Z")
                if brief.get("send", {}).get("mode") == "fixed_utc" and not _in_window(local, policy)[0]:
                    codes.append("SEND_WINDOW")
        ref = send_utc or now
        lo = ref - timedelta(days=cap["window_days"])
        recent = sum(1 for g in group for t in hist.get(g["contact_id"], []) if t is None or lo <= t < ref)
        recent += planned_sends.get(e, 0)
        if recent >= cap["max_marketing_emails"]:
            codes.append("FREQUENCY_CAP")
        company = companies.get(c["company_id"])
        fb = sorted({f"{o}.{p}" for o, p, _ in tokens
                     if not str((c if o == "contact" else (company or {})).get(p) or "").strip()})
        if fb:
            notes.append("TOKEN_FALLBACK:" + ",".join(fb))
        codes = [x for x in GATE_ORDER if x in codes]
        code = codes[0] if codes else "SEND"
        out.append({"contact_id": cid, "email": e, "action": ACTION[code], "code": code, "all_codes": codes,
                    "notes": notes, "send_utc": send_utc.strftime("%Y-%m-%dT%H:%M:%SZ") if send_utc else "",
                    "local_send": local_str or "", "recent_sends": recent})
    return out


def assign_variants(campaign_id: str, contact_ids: list[str], variants: list[dict]) -> dict[str, str]:
    """Balanced, deterministic split: order recipients by a hash of campaign and contact, then alternate."""
    import hashlib
    order = sorted(contact_ids, key=lambda c: hashlib.sha256(f"{campaign_id}|{c}".encode()).hexdigest())
    return {c: variants[i % len(variants)]["id"] for i, c in enumerate(order)}


def preview(variant: dict, contact: dict, company: dict | None) -> dict:
    s, f1 = render(variant["subject"], contact, company)
    b, f2 = render(variant["body"], contact, company)
    return {"subject": s, "body": b, "fallbacks": sorted(set(f1 + f2))}
