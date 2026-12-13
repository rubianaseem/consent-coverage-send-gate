"""Cross-campaign holdout programme: a persistent global holdout, contamination detection, logged selection, and
IPW / bounds lift that refuses when selection was not logged.

Slice 2 held out a random slice PER CAMPAIGN and refused lift without logged selection. Real programmes run several
campaigns at once, and a person held out of campaign A can be treated by campaign B inside A's measurement window, which
silently shrinks A's measured lift. This module adds:
  - a persistent GLOBAL holdout: contacts assigned once (hash of salt|contact) and never sent by any campaign
  - a hash-chained ledger of every selection decision (both arms, with p_assigned, method, logged_at)
  - contamination detection from planned sends AND external send logs: contact held out of X, sent by Y != X inside X's window
  - plan filtering: global holdout contacts are removed; (policy) contacts held out of an open campaign are held from others
  - lift per campaign: IPW (Hajek) on the clean subpopulation, Manski-style bounds with contaminated or unobserved
    outcomes set to [0, 1]; refused when selection is unlogged, arms are too small, or p_assigned is invalid
Nothing sends. The ledger is a local JSONL file.
"""
from __future__ import annotations

import hashlib
import json
from datetime import date
from pathlib import Path

from . import ROOT  # noqa: F401
from cpo.audit import AuditLog, verify  # noqa: E402
from cpo.util import canonical_json, sha256_bytes  # noqa: E402

REQUIRED_ASSIGNMENT = ("contact_id", "arm", "assignment_method", "p_assigned", "selection_logged_at")


def _d(s: str) -> date:
    return date.fromisoformat(str(s)[:10])


def _u(salt: str, scope: str, cid: str) -> float:
    return int(hashlib.sha256(f"{salt}|{scope}|{cid}".encode()).hexdigest()[:15], 16) / 16 ** 15


class Ledger:
    """Append-only, hash-chained. State is rebuilt by reading it; nothing is edited in place."""

    def __init__(self, path, clock=None):
        self.path = Path(path)
        self.log = AuditLog(self.path, clock=clock)

    def events(self) -> list[dict]:
        if not self.path.exists():
            return []
        return [json.loads(x) for x in self.path.read_text().splitlines() if x.strip()]

    def verify(self):
        return verify(self.path)

    # ---- global holdout (persistent, each contact decided once)
    def global_state(self) -> dict[str, dict]:
        out = {}
        for e in self.events():
            if e["event"] == "global_selection":
                for r in e["rows"]:
                    out.setdefault(r["contact_id"], r)
        return out

    def select_global(self, cfg: dict, contact_ids: list[str]) -> list[dict]:
        known = self.global_state()
        new = []
        p = float(cfg["global_holdout_share"])
        for cid in sorted(set(contact_ids) - set(known)):
            arm = "global_holdout" if _u(cfg["global_salt"], "global", cid) < p else "eligible"
            new.append({"contact_id": cid, "arm": arm, "assignment_method": cfg["assignment_method"],
                        "p_assigned": round(p if arm == "global_holdout" else 1 - p, 6)})
        if new:
            self.log.append({"event": "global_selection", "programme_id": cfg["programme_id"], "rows": new})
        return new

    def is_global_holdout(self, cid: str) -> bool:
        return self.global_state().get(cid, {}).get("arm") == "global_holdout"

    # ---- campaigns
    def register_campaign(self, campaign_id: str, window: list[str], assignments: list[dict], sent: list[str], send_date: str):
        self.log.append({"event": "campaign", "campaign_id": campaign_id, "window": list(window), "assignments": assignments,
                         "sent": sorted(sent), "send_date": send_date})

    def register_external_sends(self, rows: list[dict]):
        """Sends we did not plan (from an ESP or sales-tool log): [{contact, campaign_id, date}]."""
        self.log.append({"event": "external_sends", "rows": rows})

    def campaigns(self) -> dict[str, dict]:
        return {e["campaign_id"]: e for e in self.events() if e["event"] == "campaign"}

    def external(self) -> list[dict]:
        return [r for e in self.events() if e["event"] == "external_sends" for r in e["rows"]]


def selection_logged(assignments: list[dict]) -> tuple[bool, str]:
    if not assignments:
        return False, "no assignment rows"
    for r in assignments:
        miss = [f for f in REQUIRED_ASSIGNMENT if str(r.get(f, "")).strip() == ""]
        if miss:
            return False, f"missing {','.join(miss)}"
        try:
            pa = float(r["p_assigned"])
        except ValueError:
            return False, "p_assigned is not a number"
        if not 0 < pa < 1:
            return False, "p_assigned outside (0, 1)"
    return True, ""


def analyse(global_holdout: set[str], campaigns: list[dict], external: list[dict]) -> dict:
    """campaigns: [{campaign_id, window, arm: {contact: arm}, sent: [..], send_date, selection_logged}].
    Returns contaminated pairs [contact, holdout_campaign, treating_campaign], global violations, refused campaigns."""
    sends = []  # (contact, campaign, date)
    for c in campaigns:
        for cid in c["sent"]:
            sends.append((cid, c["campaign_id"], _d(c["send_date"])))
    for r in external:
        sends.append((r["contact"], r["campaign_id"], _d(r["date"])))
    pairs = set()
    for c in campaigns:
        lo, hi = _d(c["window"][0]), _d(c["window"][1])
        held = {k for k, v in c["arm"].items() if v == "holdout"}
        for contact, camp, d in sends:
            if contact in held and camp != c["campaign_id"] and lo <= d <= hi:
                pairs.add((contact, c["campaign_id"], camp))
    viol = sorted({contact for contact, _, _ in sends if contact in global_holdout})
    refused = sorted(c["campaign_id"] for c in campaigns if not c.get("selection_logged", True))
    return {"contaminated": sorted([list(p) for p in pairs]), "global_violations": viol, "refused_campaigns": refused}


def exposed_contacts(campaign: dict, campaigns: list[dict], external: list[dict]) -> set[str]:
    """Contacts (either arm) sent by ANOTHER campaign inside this campaign's window."""
    lo, hi = _d(campaign["window"][0]), _d(campaign["window"][1])
    out = set()
    for c in campaigns:
        if c["campaign_id"] != campaign["campaign_id"] and lo <= _d(c["send_date"]) <= hi:
            out |= set(c["sent"])
    for r in external:
        if r["campaign_id"] != campaign["campaign_id"] and lo <= _d(r["date"]) <= hi:
            out.add(r["contact"])
    return out


def filter_plan(ledger: Ledger, cfg: dict, campaign_id: str, window: list[str], contact_ids: list[str]) -> dict:
    """Which contacts may enter this campaign. Removes global holdout contacts; with protect_prior_holdouts also
    removes contacts held out of another campaign whose window overlaps this one (they would contaminate it)."""
    removed = {}
    prot = {}
    if cfg.get("protect_prior_holdouts"):
        lo, hi = _d(window[0]), _d(window[1])
        for c in ledger.campaigns().values():
            if c["campaign_id"] == campaign_id:
                continue
            clo, chi = _d(c["window"][0]), _d(c["window"][1])
            if clo <= hi and lo <= chi:
                for a in c["assignments"]:
                    if a["arm"] == "holdout":
                        prot[a["contact_id"]] = c["campaign_id"]
    keep = []
    gstate = ledger.global_state()  # read the ledger once, not once per contact
    for cid in contact_ids:
        if gstate.get(cid, {}).get("arm") == "global_holdout":
            removed[cid] = "GLOBAL_HOLDOUT"
        elif cid in prot:
            removed[cid] = f"HELD_OUT_OF_{prot[cid]}"
        else:
            keep.append(cid)
    return {"keep": keep, "removed": removed}


def lift(assignments: list[dict], outcomes: dict[str, int | None], contaminated: set[str], min_per_arm: int = 20,
         max_unobserved: float = 0.1) -> dict:
    """assignments: logged rows (arm treatment|holdout, p_assigned). outcomes: contact -> 1 / 0 / None (unobserved).
    contaminated: contacts exposed to another campaign inside the window (either arm).
    Returns REFUSED with reasons, or {point (clean IPW), bounds_all, naive}. Bounds treat unobserved AND contaminated
    holdout outcomes as unknown in [0, 1]."""
    ok, why = selection_logged(assignments)
    if not ok:
        return {"status": "REFUSED", "reasons": ["SELECTION_NOT_LOGGED: " + why]}
    arms = {"treatment": [], "holdout": []}
    for a in assignments:
        if a["arm"] in arms:
            arms[a["arm"]].append(a)
    for name, rows in arms.items():
        if len(rows) < min_per_arm:
            return {"status": "REFUSED", "reasons": [f"TOO_FEW_IN_ARM: {name} has {len(rows)}, need {min_per_arm}"]}

    def ipw(rows, fill=None, drop=None):
        """Hajek mean with weights 1/p_assigned. fill: value for unobserved (0 or 1) or None to drop them."""
        num = den = 0.0
        for a in rows:
            c = a["contact_id"]
            if drop and c in drop:
                continue
            y = outcomes.get(c)
            if y is None:
                if fill is None:
                    continue
                y = fill
            w = 1.0 / float(a["p_assigned"])
            num += w * y
            den += w
        return num / den if den else float("nan")

    def naive(rows):
        ys = [outcomes.get(a["contact_id"]) for a in rows]
        ys = [y for y in ys if y is not None]
        return sum(ys) / len(ys) if ys else float("nan")

    obs_share = sum(outcomes.get(a["contact_id"]) is None for a in assignments) / len(assignments)
    t, h = arms["treatment"], arms["holdout"]
    clean_t = [a for a in t if a["contact_id"] not in contaminated]
    clean_h = [a for a in h if a["contact_id"] not in contaminated]
    out = {"status": "OK", "unobserved_share": round(obs_share, 4), "contaminated_in_holdout": sum(a["contact_id"] in contaminated for a in h),
           "contaminated_in_treatment": sum(a["contact_id"] in contaminated for a in t),
           "naive_lift": round(naive(t) - naive(h), 4)}
    if len(clean_t) >= min_per_arm and len(clean_h) >= min_per_arm:
        out["clean_ipw_lift"] = round(ipw(clean_t) - ipw(clean_h), 4)
    else:
        out["clean_ipw_lift"] = None
    # bounds on the all-contacts effect: contaminated holdout and unobserved outcomes are unknown
    def unknown_h(a):
        return a["contact_id"] in contaminated or outcomes.get(a["contact_id"]) is None
    lo_t, hi_t = ipw(t, 0), ipw(t, 1)
    lo_h = hi_h = None
    num_lo = num_hi = den = 0.0
    for a in h:
        w = 1.0 / float(a["p_assigned"])
        if unknown_h(a):
            num_lo += 0
            num_hi += w
        else:
            y = outcomes[a["contact_id"]]
            num_lo += w * y
            num_hi += w * y
        den += w
    lo_h, hi_h = num_lo / den, num_hi / den
    out["bounds_all"] = [round(lo_t - hi_h, 4), round(hi_t - lo_h, 4)]
    out["point_estimate_allowed"] = obs_share <= max_unobserved and out["clean_ipw_lift"] is not None
    if not out["point_estimate_allowed"]:
        out["note"] = "unobserved share too high or clean arms too small for a point estimate; report bounds only"
    return out
