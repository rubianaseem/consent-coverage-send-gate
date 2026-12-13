"""Event/campaign attribution join, in SQL over the mock send log and the post-send activity export.

Rules (deliberately narrow, so every number is explainable):
  - Only recipient rows the mock ESP accepted count as sent. Seeds never count.
  - A click counts only if it looks human. The machine-click rules (scanner user agents, a click within seconds of
    delivery, a burst of distinct links) are reused from my email-marketing-agent. Opens are not used at all.
  - A registration for the promoted event is attributed only if the person was sent this email and registered
    within policy.attribution.window_days of their scheduled send. Anything else is reported, never credited.
All metrics come from the SQL below; summary.py may only state numbers that appear in these results.
"""
from __future__ import annotations

import json
from collections import defaultdict
from datetime import timedelta
from pathlib import Path

from .util import iso, parse_dt, read_csv
from .warehouse import Warehouse

SQL = {
    "by_variant": """
SELECT s.variant,
       COUNT(*) AS sent,
       SUM(CASE WHEN EXISTS (SELECT 1 FROM activity a WHERE a.contact_id = s.contact_id AND a.activity_type = 'bounce') THEN 1 ELSE 0 END) AS bounced,
       SUM(CASE WHEN EXISTS (SELECT 1 FROM activity a WHERE a.contact_id = s.contact_id AND a.activity_type = 'click'
                AND a.is_machine = 0 AND a.occurred_at >= s.sent_at AND a.occurred_at < s.window_end) THEN 1 ELSE 0 END) AS human_clickers,
       SUM(CASE WHEN EXISTS (SELECT 1 FROM activity a WHERE a.contact_id = s.contact_id AND a.activity_type = 'registration'
                AND a.event_id = ? AND a.occurred_at >= s.sent_at AND a.occurred_at < s.window_end) THEN 1 ELSE 0 END) AS registrations
FROM sends s
GROUP BY s.variant
ORDER BY s.variant""",
    "machine_clicks_excluded": """
SELECT COUNT(*) FROM activity a JOIN sends s ON s.contact_id = a.contact_id
WHERE a.activity_type = 'click' AND a.is_machine = 1""",
    "registrations_outside_window": """
SELECT COUNT(DISTINCT a.contact_id) FROM activity a JOIN sends s ON s.contact_id = a.contact_id
WHERE a.activity_type = 'registration' AND a.event_id = ? AND (a.occurred_at < s.sent_at OR a.occurred_at >= s.window_end)""",
    "registrations_not_sent": """
SELECT COUNT(DISTINCT a.contact_id) FROM activity a
WHERE a.activity_type = 'registration' AND a.event_id = ?
  AND NOT EXISTS (SELECT 1 FROM sends s WHERE s.contact_id = a.contact_id)""",
}


def classify_clicks(activity: list[dict], sends: dict, eng: dict) -> list[dict]:
    """Adds is_machine/machine_reason to click rows. Delivery time = scheduled send time."""
    out = []
    clicks = defaultdict(list)
    for a in activity:
        a = dict(a, is_machine=0, machine_reason="")
        if a["activity_type"] == "click":
            ua = (a.get("user_agent") or "").lower()
            sent = sends.get(a["contact_id"])
            if any(m in ua for m in eng["scanner_user_agent_markers"]):
                a.update(is_machine=1, machine_reason="scanner_user_agent")
            elif sent and 0 <= (a["_ts"] - sent).total_seconds() <= eng["bot_click_seconds_after_delivery"]:
                a.update(is_machine=1, machine_reason="click_seconds_after_delivery")
            clicks[a["contact_id"]].append(a)
        out.append(a)
    for cs in clicks.values():
        cs.sort(key=lambda x: x["_ts"])
        for c in cs:
            window = [x for x in cs if 0 <= (x["_ts"] - c["_ts"]).total_seconds() <= eng["bot_click_burst_seconds"]]
            if len({x["url"] for x in window}) >= eng["bot_click_burst_links"]:
                for x in window:
                    if not x["is_machine"]:
                        x.update(is_machine=1, machine_reason="link_burst")
    return out


def load_inputs(run_dir: Path, activity_path: Path, policy: dict) -> tuple[list[dict], list[dict], list[dict]]:
    log = [json.loads(x) for x in (Path(run_dir) / "send_log.jsonl").read_text().splitlines() if x.strip()]
    win = timedelta(days=policy["attribution"]["window_days"])
    sends, seen = [], set()
    for r in log:
        if r["row_type"] != "recipient" or r["contact_id"] in seen:
            continue
        seen.add(r["contact_id"])
        t = parse_dt(r["scheduled_utc"])
        sends.append({"contact_id": r["contact_id"], "variant": r["variant"], "sent_at": iso(t), "window_end": iso(t + win), "_ts": t})
    raw, bad = [], []
    for a in read_csv(activity_path):
        t = parse_dt(a.get("occurred_at"))
        if t is None:
            bad.append({"contact_id": a.get("contact_id", ""), "issue": "occurred_at_unparseable"})
            continue
        raw.append({"contact_id": a["contact_id"].strip(), "activity_type": a["activity_type"].strip().lower(),
                    "occurred_at": iso(t), "_ts": t, "user_agent": a.get("user_agent", ""), "url": a.get("url", ""),
                    "event_id": (a.get("event_id") or "").strip()})
    acts = classify_clicks(raw, {s["contact_id"]: s["_ts"] for s in sends}, policy["engagement"])
    return sends, acts, bad


def attribute(run_dir, activity_path, event_id: str, policy: dict, engine: str | None = None) -> dict:
    sends, acts, bad = load_inputs(Path(run_dir), Path(activity_path), policy)
    wh = Warehouse(engine)
    wh.create("sends", ["contact_id TEXT", "variant TEXT", "sent_at TEXT", "window_end TEXT"], sends)
    wh.create("activity", ["contact_id TEXT", "activity_type TEXT", "occurred_at TEXT", "is_machine INTEGER", "event_id TEXT"], acts)
    by_variant = {}
    for v, sent, bounced, clickers, regs in wh.query(SQL["by_variant"], [event_id]):
        sent, bounced, clickers, regs = int(sent), int(bounced), int(clickers), int(regs)
        by_variant[v] = {"sent": sent, "bounced": bounced, "delivered": sent - bounced, "human_clickers": clickers,
                         "registrations": regs}
    tot = {k: sum(x[k] for x in by_variant.values()) for k in ("sent", "bounced", "delivered", "human_clickers", "registrations")}
    tot["machine_clicks_excluded"] = int(wh.query(SQL["machine_clicks_excluded"])[0][0])
    tot["registrations_outside_window"] = int(wh.query(SQL["registrations_outside_window"], [event_id])[0][0])
    tot["registrations_not_sent"] = int(wh.query(SQL["registrations_not_sent"], [event_id])[0][0])
    for d in [tot, *by_variant.values()]:
        d["human_click_rate_pct"] = round(100.0 * d["human_clickers"] / d["delivered"], 1) if d["delivered"] else 0.0
        d["registration_rate_pct"] = round(100.0 * d["registrations"] / d["delivered"], 1) if d["delivered"] else 0.0
    return {"engine": wh.engine, "event_id": event_id, "window_days": policy["attribution"]["window_days"],
            "totals": tot, "by_variant": by_variant, "sql": SQL, "data_quality": bad,
            "click_rows": [{k: a[k] for k in ("contact_id", "occurred_at", "is_machine", "machine_reason")}
                           for a in acts if a["activity_type"] == "click"]}


def recompute_python(run_dir, activity_path, event_id: str, policy: dict) -> dict:
    """Independent plain-Python recomputation of the totals, used by evals to check the SQL."""
    sends, acts, _ = load_inputs(Path(run_dir), Path(activity_path), policy)
    s = {x["contact_id"]: x for x in sends}
    win = timedelta(days=policy["attribution"]["window_days"])
    bounced = {a["contact_id"] for a in acts if a["activity_type"] == "bounce" and a["contact_id"] in s}
    clickers = {a["contact_id"] for a in acts if a["activity_type"] == "click" and not a["is_machine"] and a["contact_id"] in s
                and s[a["contact_id"]]["_ts"] <= a["_ts"] < s[a["contact_id"]]["_ts"] + win}
    regs = {a["contact_id"] for a in acts if a["activity_type"] == "registration" and a["event_id"] == event_id
            and a["contact_id"] in s and s[a["contact_id"]]["_ts"] <= a["_ts"] < s[a["contact_id"]]["_ts"] + win}
    return {"sent": len(s), "bounced": len(bounced), "delivered": len(s) - len(bounced), "human_clickers": len(clickers),
            "registrations": len(regs)}
