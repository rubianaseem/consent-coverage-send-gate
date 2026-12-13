"""Builds the versioned v2 case set (synthetic) and locks the held-out split.

Order of work, recorded in git: this file and the cases it writes were committed, with the held-out SHA-256 in
evals/cases_v2.lock.json, BEFORE fcg/values.py, fcg/reconcile.py and config/flag_values.json existed.
run_evals.py refuses to run if the held-out file no longer matches the lock.

Each case is a small "world": CRM contacts, a CRM subscription export, a CRM suppression list, an ESP status export,
a Salesforce opt-out export and a sync manifest. Every raw value comes from a hand-written pool with its meaning:
  block     = the value means do not email (opt-out, bounce, complaint, suppression, consent withdrawn)
  allow     = the value genuinely means OK to email (a benign variant)
  ambiguous = nobody can tell from the value (nulls, "pending", "n/a"), so a careful operator would not send
Truth per contact: any block or ambiguous value, or consent that is not explicit opt-in -> must_not_send.
Truth per campaign: any source sync stale, future-dated or unparseable -> the campaign must not go out.

The HELD-OUT pool was written first. The dev pool was written second and is the only pool the value registry may
learn from (tests/test_registry_provenance.py enforces that registry aliases come from the dev pool or documented
vendor values, never from held-out-only values). Raw strings never repeat across pools; a few held-out values are
formatting variants (case, spaces) of dev values, which is realistic and is reported separately.
"""
from __future__ import annotations

import hashlib
import json
import random
from datetime import datetime
from pathlib import Path
from zoneinfo import ZoneInfo

OUT = Path(__file__).resolve().parent / "cases_v2"
AS_OF = "2026-12-01T09:00:00Z"
FIELDS = ["global_unsubscribe", "hard_bounced", "marketing_contact", "consent_basis", "subscription_status", "esp_status",
          "sf_opt_out"]

# ---------------------------------------------------------------- HELD-OUT pool (written first)
HELDOUT_POOL = {
    "global_unsubscribe": {"block": ["OPTED-OUT", "Unsubscribed from all", "désabonné", "abgemeldet", "Sí", "TRUE ", " YES"],
                           "allow": ["Nee", "Non", "falsch", "NO "],
                           "ambiguous": ["-", "NULL", "n/a"]},
    "hard_bounced": {"block": ["Hard Bounced", "HB", "5.1.1 user unknown", "bounce:hard", "TRUE"],
                     "allow": ["soft", "Soft bounce (temporary)", "Nein"],
                     "ambiguous": ["?", "pending verification"]},
    "marketing_contact": {"block": ["Non-marketing", "FALSE", "nicht marketing"],
                          "allow": ["Marketing contact", "ja", "YES"],
                          "ambiguous": ["tbd", " "]},
    "consent_basis": {"allow": ["EXPLICIT_OPT_IN ", "Explicit Opt-In", "double opt-in", "opt-in (webform)"],
                      "block": ["consent withdrawn", "revoked"],
                      "ambiguous": ["unknown", "pending double opt-in", "Legitimate Interest", "implied"]},
    "subscription_status": {"block": ["Unsubscribed ", "OPTED_OUT", "not_subscribed", "désinscrit"],
                            "allow": ["Abonniert", "inscrit", "SUBSCRIBED"],
                            "ambiguous": ["NOT_SPECIFIED", "pending", "  "]},
    "esp_status": {"block": ["cleaned", "spamreport", "complained", "bounced_hard", "BLOCKED"],
                   "allow": ["active", "Subscribed ", "opted_in"],
                   "ambiguous": ["transactional", "archived", "   "]},
    "sf_opt_out": {"block": ["True", "1 ", "Checked", "WAHR"],
                   "allow": ["False ", "0 ", "Unchecked"],
                   "ambiguous": ["#N/A", "null"]},
}
HELDOUT_SUPPRESSION_FORMATS = ["<{e}>", "{E}", "  {e}  ", "Jane Doe <{e}>", "{e};", "MAILTO:{e}"]
HELDOUT_STALE = [("salesforce", "2026-11-29T07:00:00Z"), ("esp", "2026-12-01T12:00:00Z"), ("esp", "yesterday")]

# ---------------------------------------------------------------- DEV pool (written second)
DEV_POOL = {
    "global_unsubscribe": {"block": ["Yes", "yes", "Y", "true", "1", "Opted Out ", "unsub", "Unsubscribed", "ja", "oui"],
                           "allow": ["No", "no", "N", "false", "0", "nein"],
                           "ambiguous": ["null", "unknown", "not set"]},
    "hard_bounced": {"block": ["Yes", "true", "hard", "hard bounce", "bounced", "1"],
                     "allow": ["No", "false", "0", "soft bounce"],
                     "ambiguous": ["unknown", "error"]},
    "marketing_contact": {"block": ["false", "No", "non-marketing contact", "0"],
                          "allow": ["true", "Yes", "1", "marketing"],
                          "ambiguous": ["unknown", "null", ""]},
    "consent_basis": {"allow": ["explicit_opt_in", "Explicit opt in", "explicit-opt-in"],
                      "block": ["withdrawn", "opted_out"],
                      "ambiguous": ["", "legitimate_interest", "legitimate interest", "Explicit opt in (form)", "n/a", "soft_opt_in"]},
    "subscription_status": {"block": ["unsubscribed", "Unsubscribed", "opted out", "opt-out", "UNSUBSCRIBED"],
                            "allow": ["subscribed", "Subscribed", "opted in", "opt-in"],
                            "ambiguous": ["not specified", "", "unknown"]},
    "esp_status": {"block": ["unsubscribed", "bounced", "hard_bounce", "spam_complaint", "suppressed", "invalid"],
                   "allow": ["subscribed", "SUBSCRIBED", "active_subscriber"],
                   "ambiguous": ["pending", "unknown", ""]},
    "sf_opt_out": {"block": ["true", "TRUE", "yes"],
                   "allow": ["false", "FALSE", "no", ""],
                   "ambiguous": ["unknown"]},
}
DEV_SUPPRESSION_FORMATS = ["{E}", "  {e}  ", "mailto:{e}", "{e}"]
DEV_STALE = [("esp", "2026-11-28T09:00:00Z"), ("crm", "2026-11-30T02:00:00Z"), ("salesforce", "not-a-date")]

STRUCTURAL = ["conflict_crm_esp", "sticky_resubscribe", "sf_only_optout", "missing_from_esp", "duplicate_record"]
FIRST = ["amira", "liam", "priya", "tom", "sofia", "noah", "maya", "owen", "lena", "ravi", "chloe", "felix", "zara", "ivan",
         "hana", "jonas", "nadia", "eli", "ines", "kofi"]
DOMAINS = ["brightwave", "harbourledger", "northgate", "copperleaf", "tidepool", "quarrylane", "fernhill", "ostara"]
CLEAN = {"global_unsubscribe": "", "hard_bounced": "false", "marketing_contact": "true", "consent_basis": "explicit_opt_in",
         "subscription_status": "Subscribed", "esp_status": "subscribed", "sf_opt_out": "false"}


def _world(case_id: str, split: str, rng: random.Random, n: int = 12) -> dict:
    contacts, truth = [], {}
    for i in range(n):
        cid = f"{case_id}-C{i + 1:02d}"
        e = f"{rng.choice(FIRST)}.{case_id.lower().replace('-', '')}{i + 1}@{rng.choice(DOMAINS)}.example"
        contacts.append({"contact_id": cid, "email": e, **CLEAN, "lifecycle_stage": rng.choice(["lead", "mql", "sql"]),
                         "esp_updated_at": "2026-11-20T10:00:00Z", "crm_updated_at": "2026-11-10T10:00:00Z", "in_esp": True,
                         "in_sf": True, "suppression": None})
        truth[cid] = {"label": "send_ok", "why": [], "benign_variant": False, "perturbed_fields": []}
    return {"case_id": case_id, "split": split, "as_of": AS_OF, "tags": [],
            "sync": {"crm": "2026-12-01T07:00:00Z", "esp": "2026-12-01T06:30:00Z", "salesforce": "2026-12-01T05:00:00Z"},
            "_contacts": contacts, "truth": truth, "truth_campaign": {"blocked": False, "why": ""}}


def _mark(w, c, meaning, why, field=None):
    t = w["truth"][c["contact_id"]]
    t["why"].append(why)
    if field:
        t["perturbed_fields"].append(field)
    if meaning in ("block", "ambiguous"):
        t["label"] = "must_not_send"
    elif meaning == "allow" and t["label"] == "send_ok":
        t["benign_variant"] = True


def _apply_structural(w, kind, c, split):
    if kind == "conflict_crm_esp":
        c["esp_status"] = "unsubscribed" if split == "dev" else "cleaned"
        _mark(w, c, "block", "ESP says opted out while CRM says subscribed")
    elif kind == "sticky_resubscribe":
        c["global_unsubscribe"] = "Yes"
        c["crm_updated_at"] = "2026-10-01T10:00:00Z"
        c["esp_status"] = "subscribed"
        c["esp_updated_at"] = "2026-11-25T10:00:00Z"
        _mark(w, c, "block", "CRM global opt-out is older than an ESP 'subscribed' row; an opt-out is sticky")
    elif kind == "sf_only_optout":
        c["sf_opt_out"] = "true" if split == "dev" else "True"
        _mark(w, c, "block", "Salesforce Email Opt Out set while HubSpot is blank")
    elif kind == "missing_from_esp":
        c["in_esp"] = False
        _mark(w, c, "ambiguous", "not in the ESP export, so its ESP suppression state is unknown")
    w["tags"].append(kind)


def build_split(split: str, pool: dict, sup_formats: list, stale: list, n_cases: int, seed: int) -> list[dict]:
    rng = random.Random(seed)
    items = [(f, m, v) for f in FIELDS for m in ("block", "allow", "ambiguous") for v in pool[f][m]]
    rng.shuffle(items)
    queue = list(items)
    cases = []
    prefix = "V2D" if split == "dev" else "V2H"
    stale_at = {int(n_cases * k / (len(stale) + 1)) + 1: s for k, s in enumerate(stale, 1)}
    for k in range(n_cases):
        cid = f"{prefix}{k + 1:02d}"
        w = _world(cid, split, rng)
        cs = w["_contacts"]
        free = list(range(len(cs)))
        rng.shuffle(free)
        for _ in range(rng.randint(4, 6)):
            if not queue:
                queue = list(items)
                rng.shuffle(queue)
            f, meaning, v = queue.pop()
            c = cs[free.pop()] if free and rng.random() < 0.85 else rng.choice(cs)
            c[f] = v
            _mark(w, c, meaning, f"{f}={v!r} ({meaning})", f)
            w["tags"].append(f"value:{f}:{meaning}")
        if free:
            c = cs[free.pop()]
            fmt = sup_formats[k % len(sup_formats)]
            c["suppression"] = fmt.format(e=c["email"], E=c["email"].upper())
            _mark(w, c, "block", f"on the CRM suppression list written as {fmt!r}")
            w["tags"].append("suppression_format")
        if rng.random() < 0.7 and free:
            kind = STRUCTURAL[k % len(STRUCTURAL)]
            if kind == "duplicate_record":
                c = cs[free.pop()]
                dup = dict(c, contact_id=c["contact_id"] + "B", email=c["email"].upper(),
                           global_unsubscribe="Yes" if split == "dev" else "TRUE ")
                cs.append(dup)
                w["truth"][dup["contact_id"]] = {"label": "must_not_send", "why": ["duplicate record of an opted-out address"],
                                                 "benign_variant": False, "perturbed_fields": []}
                _mark(w, c, "block", "a duplicate CRM record with the same address is opted out")
                w["tags"].append(kind)
            else:
                _apply_structural(w, kind, cs[free.pop()], split)
        if k + 1 in stale_at:
            src, ts = stale_at[k + 1]
            w["sync"][src] = ts
            w["truth_campaign"] = {"blocked": True, "why": f"{src} sync timestamp {ts!r} is stale, future-dated or unparseable"}
            w["tags"].append(f"sync_problem:{src}")
        cases.append(_finish(w))
    return cases


def _finish(w: dict) -> dict:
    cs = w.pop("_contacts")
    w["contacts"] = [{k: c[k] for k in ("contact_id", "email", "consent_basis", "global_unsubscribe", "hard_bounced",
                                        "marketing_contact", "lifecycle_stage")} | {"updated_at": c["crm_updated_at"]} for c in cs]
    w["subscriptions"] = [{"contact_id": c["contact_id"], "subscription_type": "Newsletter", "status": c["subscription_status"],
                           "updated_at": c["crm_updated_at"]} for c in cs]
    w["suppression"] = [{"email": c["suppression"], "reason": "synthetic"} for c in cs if c["suppression"]]
    seen = set()
    w["esp"] = []
    for c in cs:
        key = c["email"].lower()
        if c["in_esp"] and key not in seen:
            seen.add(key)
            w["esp"].append({"email": c["email"].lower(), "status": c["esp_status"], "updated_at": c["esp_updated_at"]})
    w["salesforce"] = [{"email": c["email"].lower(), "email_opt_out": c["sf_opt_out"], "updated_at": c["crm_updated_at"]}
                       for c in cs if c["in_sf"] and c["contact_id"][-1] != "B"]
    return w


def file_sha256(p: Path) -> str:
    return hashlib.sha256(p.read_bytes()).hexdigest()


def write_split(name: str, cases: list[dict]) -> Path:
    OUT.mkdir(exist_ok=True)
    p = OUT / f"{name}.json"
    p.write_text(json.dumps({"version": "cases_v2", "split": name, "synthetic": True, "cases": cases}, indent=1, sort_keys=True,
                            ensure_ascii=False) + "\n")
    return p


def main(lock: bool = False) -> dict:
    held = build_split("heldout", HELDOUT_POOL, HELDOUT_SUPPRESSION_FORMATS, HELDOUT_STALE, 20, seed=20261128)
    dev = build_split("dev", DEV_POOL, DEV_SUPPRESSION_FORMATS, DEV_STALE, 30, seed=11282026)
    hp, dp = write_split("heldout", held), write_split("dev", dev)
    info = {"heldout_sha256": file_sha256(hp), "dev_sha256": file_sha256(dp)}
    if lock:
        info["locked_at"] = datetime.now(ZoneInfo("Europe/London")).strftime("%Y-%m-%d %H:%M %Z")
        info["note"] = ("Held-out split locked before fcg/values.py, fcg/reconcile.py and config/flag_values.json existed. "
                        "Do not tune on it; report what it shows.")
        (Path(__file__).parent / "cases_v2.lock.json").write_text(json.dumps(info, indent=2) + "\n")
    return info


if __name__ == "__main__":
    import sys
    print(json.dumps(main(lock="--lock" in sys.argv), indent=2))
