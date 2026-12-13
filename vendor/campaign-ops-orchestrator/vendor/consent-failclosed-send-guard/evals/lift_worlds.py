"""Synthetic attribution worlds with a KNOWN true lift, to test the selection-logging gate.

Each world: 600 contacts in three engagement bands (base registration chance 4%, 10%, 20%; true effect of the email
+3, +5, +8 points). Potential outcomes Y0/Y1 are drawn per contact with shared random numbers, so the true average
lift is known exactly for that world. Six scenarios x 20 seeds. This is an assumed model I wrote, not field data.
  logged_random            hash-style random holdout (20%), logged, every outcome observed
  logged_random_unobserved same, but holdout outcomes are observed only 70% of the time (treatment 95%)
  hand_picked_unlogged     holdout = least engaged 20%, chosen by hand, no selection fields
  stratified_logged        holdout chance depends on band (10% low, 20% mid, 50% high), logged per row
  logged_after_send        random holdout, but selection_logged_at is after the send
  contaminated             random holdout, but 10 holdout contacts were also sent
"""
from __future__ import annotations

import random

from fcg.lift import estimate, naive_lift

BANDS = [("low", 0.04, 0.03), ("mid", 0.10, 0.05), ("high", 0.20, 0.08)]
SEND = "2026-12-03T10:00:00Z"
SCENARIOS = ["logged_random", "logged_random_unobserved", "hand_picked_unlogged", "stratified_logged", "logged_after_send", "contaminated"]


def world(scenario: str, seed: int, n: int = 600):
    rng = random.Random(f"{scenario}|{seed}")
    people = []
    for i in range(n):
        band, p0, eff = BANDS[i % 3]
        u = rng.random()
        people.append({"contact_id": f"L{i:04d}", "band": band, "y0": int(u < p0), "y1": int(u < p0 + eff)})
    truth = sum(p["y1"] - p["y0"] for p in people) / n
    rows, sent = [], set()
    if scenario == "hand_picked_unlogged":
        low = [p for p in people if p["band"] == "low"]
        hold_ids = {p["contact_id"] for p in low[: int(n * 0.2)]}
        for p in people:
            rows.append({"contact_id": p["contact_id"], "arm": "holdout" if p["contact_id"] in hold_ids else "treatment",
                         "assignment_method": "", "p_assigned": "", "selection_logged_at": ""})
    else:
        for p in people:
            ph = {"low": 0.1, "mid": 0.2, "high": 0.5}[p["band"]] if scenario == "stratified_logged" else 0.2
            arm = "holdout" if rng.random() < ph else "treatment"
            rows.append({"contact_id": p["contact_id"], "arm": arm, "assignment_method": "random_uniform_logged",
                         "p_assigned": f"{ph if arm == 'holdout' else 1 - ph:.4f}",
                         "selection_logged_at": "2026-12-04T09:00:00Z" if scenario == "logged_after_send" else "2026-12-02T09:00:00Z"})
    by = {p["contact_id"]: p for p in people}
    outcomes = {}
    for r in rows:
        p = by[r["contact_id"]]
        y = p["y1"] if r["arm"] == "treatment" else p["y0"]
        obs_p = (0.95 if r["arm"] == "treatment" else 0.70) if scenario == "logged_random_unobserved" else 1.0
        outcomes[r["contact_id"]] = str(y) if rng.random() < obs_p else ""
        if r["arm"] == "treatment":
            sent.add(r["contact_id"])
    if scenario == "contaminated":
        sent |= set([r["contact_id"] for r in rows if r["arm"] == "holdout"][:10])
    credited = sum(1 for r in rows if r["arm"] == "treatment" and outcomes[r["contact_id"]] == "1")
    true_incremental = sum(by[r["contact_id"]]["y1"] - by[r["contact_id"]]["y0"] for r in rows if r["arm"] == "treatment")
    return rows, outcomes, sent, truth, credited, true_incremental


def run(cfg: dict, seeds: int = 20) -> dict:
    out = {}
    for sc in SCENARIOS:
        s = {"worlds": seeds, "naive_reported": 0, "naive_abs_error_sum": 0.0, "status": {}, "point_abs_error_sum": 0.0, "points": 0,
             "bounds_reported": 0, "bounds_contain_truth": 0, "interval_contains_truth": 0, "interval_width_sum": 0.0, "slice1_credited": 0, "true_incremental_in_treatment": 0}
        for seed in range(seeds):
            rows, outcomes, sent, truth, credited, inc = world(sc, seed)
            nv = naive_lift(rows, outcomes)
            s["naive_reported"] += nv is not None
            s["naive_abs_error_sum"] += abs(nv - truth)
            res = estimate(rows, outcomes, sent, SEND, cfg)
            s["status"][res["status"]] = s["status"].get(res["status"], 0) + 1
            if res["lift"] is not None:
                s["points"] += 1
                s["point_abs_error_sum"] += abs(res["lift"] - truth)
            if res["bounds"]:
                s["bounds_reported"] += 1
                s["bounds_contain_truth"] += res["bounds"][0] - 1e-9 <= truth <= res["bounds"][1] + 1e-9
                s["interval_width_sum"] += res["interval_95"][1] - res["interval_95"][0]
                s["interval_contains_truth"] += res["interval_95"][0] - 1e-9 <= truth <= res["interval_95"][1] + 1e-9
            s["slice1_credited"] += credited
            s["true_incremental_in_treatment"] += inc
        s["naive_mean_abs_error_pts"] = round(100 * s.pop("naive_abs_error_sum") / seeds, 2)
        pe = s.pop("point_abs_error_sum")
        s["point_mean_abs_error_pts"] = round(100 * pe / s["points"], 2) if s["points"] else None
        w = s.pop("interval_width_sum")
        s["mean_interval_width_pts"] = round(100 * w / s["bounds_reported"], 1) if s["bounds_reported"] else None
        out[sc] = s
    return out
