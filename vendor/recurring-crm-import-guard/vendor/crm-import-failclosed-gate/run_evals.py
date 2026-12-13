"""Run both splits, write evals/results.json and evals/report.md. python run_evals.py [--no-rollback]

The held-out split is hash-checked against evals/cases_v2.lock.json before it is scored. Every held-out scoring run is
recorded in evals/heldout_runs.md by hand with the commit state; do not tune on it.
"""
import json
import sys

from evals.harness import run_split
from evals.report import render

if __name__ == "__main__":
    rb = "--no-rollback" not in sys.argv
    res = {"dev": run_split("dev", rb), "heldout": run_split("heldout", rb)}
    for s in res.values():
        s["per_case"] = s["per_case"]
    from pathlib import Path
    Path("evals/results.json").write_text(json.dumps(res, indent=1, sort_keys=True) + "\n")
    text = render(res)
    Path("evals/report.md").write_text(text)
    print(text)
