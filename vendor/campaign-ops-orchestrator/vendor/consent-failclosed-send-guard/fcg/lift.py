"""Attribution that refuses or bounds lift instead of guessing.

Rules, all deterministic:
  - Lift is computed only from a logged holdout. If any audience row lacks arm, assignment_method, p_assigned or
    selection_logged_at, or the method is not an allowed random method, or selection was logged after the send,
    the report REFUSES a lift figure and shows descriptive counts only.
  - A holdout contact that appears in the send log is contamination: REFUSE.
  - Unobserved outcomes (blank, or no outcome row) are unobserved, never "did not convert". The report always gives
    bounds (every unobserved row as 0, then as 1, inverse-probability weighted by p_assigned), plus an approximate
    95% interval that widens those bounds by 1.96 standard errors for sampling noise (normal approximation). A point estimate
    (weighted, observed rows only, which assumes missing-at-random) is shown only when the unobserved share in each
    arm is at or below max_unobserved_share_for_point_estimate; otherwise the status is bounded_only.
naive_lift() is what a dashboard usually does (unobserved counted as 0, no weights, no checks). It is here only as
the comparison in the evaluation.
"""
from __future__ import annotations

from cpo.util import parse_dt

REQUIRED = ("arm", "assignment_method", "p_assigned", "selection_logged_at")


def _y(v):
    s = "" if v is None else str(v).strip().lower()
    if s in ("1", "true", "yes", "registered", "converted"):
        return 1
    if s in ("0", "false", "no", "not_registered"):
        return 0
    return None  # blank or anything else: unobserved


def estimate(rows: list[dict], outcomes: dict, sent_ids: set, send_time: str, cfg: dict) -> dict:
    reasons = []
    st = parse_dt(send_time)
    for r in rows:
        missing = [f for f in REQUIRED if not str(r.get(f) or "").strip()]
        if missing:
            reasons.append(f"SELECTION_NOT_LOGGED: {r.get('contact_id')} missing {','.join(missing)}")
            continue
        if r["arm"] not in ("treatment", "holdout"):
            reasons.append(f"ARM_INVALID: {r['contact_id']} arm={r['arm']!r}")
        if r["assignment_method"] not in cfg["allowed_methods"]:
            reasons.append(f"METHOD_NOT_RANDOM: {r['contact_id']} method={r['assignment_method']!r}")
        try:
            p = float(r["p_assigned"])
            if not 0 < p < 1:
                raise ValueError
        except ValueError:
            reasons.append(f"P_ASSIGNED_INVALID: {r['contact_id']} p={r['p_assigned']!r}")
        t = parse_dt(r["selection_logged_at"])
        if t is None or st is None or t > st:
            reasons.append(f"LOGGED_AFTER_SEND: {r['contact_id']} selection_logged_at={r['selection_logged_at']!r}")
    contaminated = sorted(r["contact_id"] for r in rows if r.get("arm") == "holdout" and r["contact_id"] in sent_ids)
    if contaminated:
        reasons.append(f"CONTAMINATION: {len(contaminated)} holdout contacts were sent")
    desc = _describe(rows, outcomes)
    if reasons:
        uniq = sorted({x.split(":")[0] for x in reasons})
        return {"status": "refused", "reason_codes": uniq, "reasons": reasons[:20], "descriptive": desc, "lift": None, "bounds": None}
    arms = {}
    for arm in ("treatment", "holdout"):
        rs = [r for r in rows if r["arm"] == arm]
        w_all = sum(1 / float(r["p_assigned"]) for r in rs)
        obs = [(r, _y(outcomes.get(r["contact_id"]))) for r in rs]
        w_obs = sum(1 / float(r["p_assigned"]) for r, y in obs if y is not None)
        w_conv = sum(1 / float(r["p_assigned"]) for r, y in obs if y == 1)
        w_unobs = w_all - w_obs
        n_obs = sum(1 for _, y in obs if y is not None)
        w2 = sum((1 / float(r["p_assigned"])) ** 2 for r, y in obs if y is not None)
        rate = w_conv / w_obs if w_obs else 0.0
        n_eff = (w_obs ** 2 / w2) if w2 else 0.0
        arms[arm] = {"n": len(rs), "observed": n_obs, "unobserved": len(rs) - n_obs,
                     "converted": sum(1 for _, y in obs if y == 1),
                     "unobserved_share": round((len(rs) - n_obs) / len(rs), 4) if rs else None,
                     "rate_observed_weighted": round(w_conv / w_obs, 4) if w_obs else None,
                     "rate_low": round(w_conv / w_all, 4) if w_all else None,
                     "rate_high": round((w_conv + w_unobs) / w_all, 4) if w_all else None,
                     "_var": (rate * (1 - rate) / n_eff) if n_eff else 0.0}
    t, h = arms["treatment"], arms["holdout"]
    if min(t["observed"], h["observed"]) < cfg["min_per_arm"]:
        return {"status": "refused", "reason_codes": ["TOO_FEW_OBSERVED"], "reasons": [f"fewer than {cfg['min_per_arm']} observed rows in an arm"],
                "descriptive": desc, "lift": None, "bounds": None, "arms": arms}
    bounds = [round(t["rate_low"] - h["rate_high"], 4), round(t["rate_high"] - h["rate_low"], 4)]
    se = (t.pop("_var") + h.pop("_var")) ** 0.5
    interval = [round(bounds[0] - 1.96 * se, 4), round(bounds[1] + 1.96 * se, 4)]
    thr = cfg["max_unobserved_share_for_point_estimate"]
    if max(t["unobserved_share"], h["unobserved_share"]) <= thr:
        return {"status": "estimate", "lift": round(t["rate_observed_weighted"] - h["rate_observed_weighted"], 4), "bounds": bounds, "interval_95": interval,
                "assumption": "point estimate uses observed rows only (missing at random); bounds make no assumption", "arms": arms,
                "descriptive": desc}
    return {"status": "bounded_only", "lift": None, "bounds": bounds, "interval_95": interval, "arms": arms, "descriptive": desc,
            "reason_codes": ["UNOBSERVED_SHARE_HIGH"]}


def _describe(rows, outcomes):
    obs = [_y(outcomes.get(r["contact_id"])) for r in rows]
    return {"audience_rows": len(rows), "observed": sum(1 for y in obs if y is not None),
            "converted": sum(1 for y in obs if y == 1), "unobserved": sum(1 for y in obs if y is None)}


def naive_lift(rows: list[dict], outcomes: dict) -> float | None:
    def rate(arm):
        rs = [r for r in rows if r.get("arm") == arm]
        return sum((_y(outcomes.get(r["contact_id"])) or 0) for r in rs) / len(rs) if rs else None
    t, h = rate("treatment"), rate("holdout")
    return None if t is None or h is None else round(t - h, 4)
