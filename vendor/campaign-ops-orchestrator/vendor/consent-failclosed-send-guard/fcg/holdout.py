"""Holdout assignment with mandatory selection logging.

Every eligible audience row (after slice 1 preflight AND the fail-closed guard) gets:
  arm                 treatment | holdout
  assignment_method   how the arm was chosen (sha256_hash_v1 here)
  p_assigned          probability of being assigned to the arm it got
  selection_logged_at when the assignment was written (plan time, before any send)
Assignment is a deterministic hash of salt|campaign|contact, so a re-run or a replay gives the same arms.
Holdout rows are written to audience_assignment.csv and are never in the send plan.
"""
from __future__ import annotations

import hashlib

FIELDS = ["contact_id", "arm", "assignment_method", "p_assigned", "selection_logged_at", "experiment_id"]


def assign(campaign_id: str, contact_ids: list[str], cfg: dict, logged_at: str) -> list[dict]:
    p = float(cfg["p_holdout"])
    rows = []
    for cid in sorted(contact_ids):
        h = hashlib.sha256(f"{cfg['salt']}|{campaign_id}|{cid}".encode()).hexdigest()
        u = int(h[:15], 16) / 16 ** 15
        arm = "holdout" if u < p else "treatment"
        rows.append({"contact_id": cid, "arm": arm, "assignment_method": cfg["assignment_method"],
                     "p_assigned": f"{p if arm == 'holdout' else 1 - p:.4f}", "selection_logged_at": logged_at,
                     "experiment_id": f"{campaign_id}:holdout:{cfg['assignment_method']}"})
    return rows
