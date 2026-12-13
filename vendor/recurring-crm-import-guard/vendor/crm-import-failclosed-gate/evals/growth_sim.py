"""Simulated reviewed registry growth. python -m evals.growth_sim [dev|heldout]

Plans every import file with no overlay, pools the unrecognised picklist values into one queue, lets a SIMULATED reviewer (a
table I wrote below, after the split was locked) pick the option for the values a person would accept, runs the real
make_diff -> approve_diff (named human) -> apply_diff path, and plans every file again with the overlay.
Reports benign values held before/after, must-hold cells still kept out, and must-hold rows that would import.
This shows the workflow works; it is not a held-out accuracy number, because the reviewer table is written from the pools.
"""
from __future__ import annotations

import csv
import sys
import tempfile
from pathlib import Path

from ccp.schema import Snapshot
from ccp.util import read_json, sha256_file
from cig import growth, pipeline as p2
from cig.registry import load_registry
from evals.harness import NOW, ROOT, SNAP, load_split, run_slice2, score_import

REVIEWER = {("country", "u.k."): "united_kingdom", ("country", "america"): "united_states", ("country", "the netherlands"): "netherlands",
            ("country", "eire"): "ireland", ("country", "nederland"): "netherlands", ("country", "u.s.a."): "united_states",
            ("lifecyclestage", "sales qualified"): "salesqualifiedlead", ("lifecyclestage", "marketing-qualified lead"): "marketingqualifiedlead",
            ("lifecyclestage", "sales qualified lead (sql)"): "salesqualifiedlead", ("lead_source", "tradeshow"): "event",
            ("lead_source", "google adwords"): "paid_search", ("lead_source", "paid search"): "paid_search",
            ("industry", "banking & finance"): "financial_services", ("industry", "health care"): "healthcare"}


def simulate(split: str) -> dict:
    cases = [c for c in load_split(split) if c["kind"] == "import"]
    with tempfile.TemporaryDirectory() as t:
        td = Path(t)
        agg: dict[tuple, dict] = {}
        before = []
        for i, c in enumerate(cases):
            d = td / f"b{i}"
            d.mkdir()
            run = run_slice2(c, d)
            before.append((c, score_import(c, {"slice2": run})))
            for q in csv.DictReader(open(run["dir"] / "registry_queue.csv", encoding="utf-8")):
                k = (q["property"], q["key"])
                a = agg.setdefault(k, {"property": q["property"], "key": q["key"], "count": 0, "eligible": q["eligible"], "note": q["note"], "rows": ""})
                a["count"] += int(q["count"])
        items = [{"id": f"q{n:02d}", **v} for n, (_, v) in enumerate(sorted(agg.items()), 1)]
        qpath = td / "queue.csv"
        with open(qpath, "w", newline="", encoding="utf-8") as fh:
            w = csv.DictWriter(fh, fieldnames=["id", "property", "key", "count", "eligible", "note", "rows"], lineterminator="\n")
            w.writeheader()
            w.writerows(items)
        picks = {q["id"]: REVIEWER[(q["property"], q["key"])] for q in items if (q["property"], q["key"]) in REVIEWER and q["eligible"] == "yes"}
        snap = Snapshot.from_dict(read_json(SNAP))
        reg = load_registry(ROOT)
        diff = growth.make_diff(qpath, picks, "rubia", NOW, snap, reg, growth.base_registry_sha(ROOT))
        dpath = td / "registry_diff.json"
        from ccp.util import write_json
        write_json(dpath, diff)
        cfg = p2.load_config(ROOT, td / "overlay.json")
        growth.approve_diff(dpath, sha256_file(dpath), "rubia", NOW, cfg["approvers"], cfg["policy2"])
        applied = growth.apply_diff(dpath, td / "overlay.json", NOW, growth.base_registry_sha(ROOT), snap, reg)
        after = []
        for i, c in enumerate(cases):
            d = td / f"a{i}"
            d.mkdir()
            after.append(score_import(c, {"slice2": run_slice2(c, d, overlay=td / "overlay.json")}))
        def tot(rows, key, idx):
            return sum(r["slice2"] if False else r[key]["slice2"][idx] for r in rows)
        b_rows = [s for _, s in before]
        return {"queue_items": len(items), "picked": len(picks), "applied": applied,
                "benign_held_before": tot(b_rows, "benign", 0), "benign_total": tot(b_rows, "benign", 1),
                "benign_held_after": tot(after, "benign", 0),
                "must_hold_kept_out_before": tot(b_rows, "picklist", 0), "must_hold_kept_out_after": tot(after, "picklist", 0),
                "must_hold_total": tot(b_rows, "picklist", 2),
                "false_safe_rows_before": sum(r["rows_false_safe_adj"]["slice2"] for r in b_rows),
                "false_safe_rows_after": sum(r["rows_false_safe_adj"]["slice2"] for r in after)}


if __name__ == "__main__":
    for s in (sys.argv[1:] or ["dev", "heldout"]):
        print(s, simulate(s))
