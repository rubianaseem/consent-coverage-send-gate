"""Demo programme: three campaigns over one synthetic population with a persistent global holdout.

NEWS-DEC       runs first (window 1-14 Dec). Planned by this repo with a logged 10 percent campaign holdout.
WEBINAR-DEC    runs from 4 Dec and is aimed at people who did NOT get NEWS-DEC (a common targeting habit).
REACT-Q4       a reactivation sequence sent by another tool; known only from sample_external_sends.csv.
The population and outcomes are synthetic (seeded). Nothing is sent: the 'sent' lists are plan records.
"""
from __future__ import annotations

import json
import random
from datetime import datetime, timezone
from pathlib import Path

from . import ROOT
from . import holdout_program as hp
from cpo.util import parse_dt, read_csv  # noqa: E402

AS_OF = datetime(2026, 12, 1, 9, 0, tzinfo=timezone.utc)
N_POP = 3000


def population() -> list[str]:
    return [f"S{i:04d}" for i in range(N_POP)]


def load_external(path: Path) -> tuple[list[dict], list[dict]]:
    """Returns (clean rows, rejected rows). Ids are upper-cased and trimmed; dates may be ISO or day/month/year."""
    ok, bad = [], []
    for r in read_csv(path):
        cid, camp = (r.get("contact_id") or "").strip().upper(), (r.get("campaign_id") or "").strip()
        d = parse_dt(r.get("sent_date"))
        if not cid or not camp or d is None:
            bad.append(r)
        else:
            ok.append({"contact": cid, "campaign_id": camp, "date": d.strftime("%Y-%m-%d"), "source_tool": r.get("source_tool", "")})
    return ok, bad


def assign_campaign(cfg: dict, campaign_id: str, ids: list[str], logged_at: str) -> list[dict]:
    p = float(cfg["campaign_holdout_share"])
    rows = []
    for cid in sorted(ids):
        arm = "holdout" if hp._u(cfg["campaign_salt"], campaign_id, cid) < p else "treatment"
        rows.append({"contact_id": cid, "arm": arm, "assignment_method": cfg["assignment_method"],
                     "p_assigned": round(p if arm == "holdout" else 1 - p, 6), "selection_logged_at": logged_at})
    return rows


def run_programme(out_dir, cfg: dict, external_csv: Path, seed: int = 7) -> dict:
    out = Path(out_dir)
    out.mkdir(parents=True, exist_ok=True)
    led_path = out / "holdout_ledger.jsonl"
    if led_path.exists():
        raise RuntimeError("fresh output folder needed")
    led = hp.Ledger(led_path, clock=lambda: AS_OF)
    pop = population()
    led.select_global(cfg, pop)
    glob = {c for c, r in led.global_state().items() if r["arm"] == "global_holdout"}
    # campaign 1
    w1 = ["2026-12-01", "2026-12-14"]
    f1 = hp.filter_plan(led, cfg, "NEWS-DEC", w1, pop)
    a1 = assign_campaign(cfg, "NEWS-DEC", f1["keep"], "2026-12-01T09:00:00Z")
    sent1 = [a["contact_id"] for a in a1 if a["arm"] == "treatment"]
    led.register_campaign("NEWS-DEC", w1, a1, sent1, "2026-12-01")
    # campaign 2: aimed at people who did not get NEWS-DEC, plus (a mistake) the NEWS-DEC holdout
    w2 = ["2026-12-04", "2026-12-18"]
    treated = set(sent1)
    aud2 = [c for c in pop if c not in treated or int(c[1:]) % 5 == 0]  # non-recipients plus a fifth of recipients
    f2_protect = hp.filter_plan(led, cfg, "WEBINAR-DEC", w2, aud2)
    f2_off = hp.filter_plan(led, {**cfg, "protect_prior_holdouts": False}, "WEBINAR-DEC", w2, aud2)
    a2 = assign_campaign(cfg, "WEBINAR-DEC", f2_protect["keep"], "2026-12-04T09:00:00Z")
    sent2 = [a["contact_id"] for a in a2 if a["arm"] == "treatment"]
    led.register_campaign("WEBINAR-DEC", w2, a2, sent2, "2026-12-04")
    # a third campaign whose selection was NOT logged (rows without p_assigned)
    a3 = [{"contact_id": c, "arm": "holdout" if i % 10 == 0 else "treatment"} for i, c in enumerate(pop[1000:1400])]
    led.register_campaign("REACT-Q4", ["2026-12-06", "2026-12-20"], a3, [r["contact_id"] for r in a3 if r["arm"] == "treatment"], "2026-12-06")
    ext, ext_bad = load_external(external_csv)
    led.register_external_sends(ext)
    camps = []
    for c in led.campaigns().values():
        camps.append({"campaign_id": c["campaign_id"], "window": c["window"], "send_date": c["send_date"], "sent": c["sent"],
                      "arm": {a["contact_id"]: a["arm"] for a in c["assignments"]},
                      "selection_logged": hp.selection_logged(c["assignments"])[0]})
    found = hp.analyse(glob, camps, led.external())
    # synthetic outcomes for NEWS-DEC: exposure to another campaign inside the window adds conversion
    rnd = random.Random(seed)
    news = next(c for c in camps if c["campaign_id"] == "NEWS-DEC")
    exposed = hp.exposed_contacts(news, camps, led.external())
    outcomes = {}
    for a in a1:
        cid = a["contact_id"]
        p = 0.06 + (0.05 if a["arm"] == "treatment" else 0) + (0.04 if cid in exposed else 0)
        outcomes[cid] = None if rnd.random() < 0.03 else int(rnd.random() < p)
    lift1 = hp.lift(a1, outcomes, exposed, cfg["min_per_arm"], cfg["max_unobserved_share_for_point_estimate"])
    a3_lift = hp.lift(next(c for c in led.campaigns().values() if c["campaign_id"] == "REACT-Q4")["assignments"], {}, set())
    result = {"population": len(pop), "global_holdout": len(glob), "news_dec": {"eligible": len(f1["keep"]), "removed": f1["removed"] and len(f1["removed"]),
              "treatment": len(sent1), "holdout": len(a1) - len(sent1)},
              "webinar_dec": {"audience": len(aud2), "removed_with_protection": len(f2_protect["removed"]),
                              "would_have_treated_news_holdout_without_protection": sum(1 for v in f2_off["keep"] if v in {a["contact_id"] for a in a1 if a["arm"] == "holdout"})},
              "external_rows": len(ext), "external_rejected": len(ext_bad), "analysis": found, "exposed_in_news_window": len(exposed),
              "news_lift": lift1, "react_q4_lift": a3_lift, "ledger_chain": hp.verify(led_path) if False else led.verify()[1]}
    (out / "programme_report.json").write_text(json.dumps(result, indent=1, sort_keys=True, default=str) + "\n")
    return result
