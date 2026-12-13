"""Run the cases_v3 evaluation (dev and held-out). Synthetic data, no API key, no network beyond a local fixture server.

  python run_evals.py            print the report
  python run_evals.py --write    also write evals3/report.md and evals3/results.json
  python run_evals.py --split dev
"""
from __future__ import annotations

import sys
import time

import rig  # noqa: F401
from evals3 import harness3, report3


def main(argv):
    lock = harness3.check_lock()
    splits = ["dev", "heldout"]
    if "--split" in argv:
        splits = [argv[argv.index("--split") + 1]]
    results = {}
    for s in splits:
        t = time.time()
        results[s] = harness3.run_split(s)
        print(f"[{s}] scored in {time.time() - t:.1f}s", file=sys.stderr)
    if "--write" in argv:
        report3.write(results, lock)
        print("wrote evals3/report.md and evals3/results.json", file=sys.stderr)
    print(_plain(results))
    return 0


def _plain(results):
    out = []
    for s, r in results.items():
        w = r["sequences"]["weeks_2_to_4"]
        out.append(f"{s}: review items weeks 2-4 slice2 {w['slice2']['review']} / global {w['slice2_global']['review']} / slice3 {w['slice3']['review']}; "
                   f"false-safe {w['slice2']['false_safe']} / {w['slice2_global']['false_safe']} / {w['slice3']['false_safe']} of {w['slice3']['must_hold']}; "
                   f"benign held {w['slice2']['benign_held']} / {w['slice2_global']['benign_held']} / {w['slice3']['benign_held']} of {w['slice3']['benign']}")
        c = r["connectors"]["summary"]
        out.append(f"{s}: connectors exact {c['exact']}/{c['cases']}, unsafe blocked slice3 {c['slice3_blocked_unsafe']}/{c['unsafe']} "
                   f"vs job-written file {c['slice2_blocked_unsafe']}/{c['unsafe']}, false alarms {c['slice3_false_alarm']}/{c['safe']}")
        v = r["coverage"]["summary"]
        out.append(f"{s}: coverage must-hold held slice3 {v['slice3']['caught']}/{v['slice3']['must_hold']} vs slice2 {v['slice2']['caught']}/{v['slice2']['must_hold']}, "
                   f"false holds {v['slice3']['false_holds']}/{v['slice3']['ok_rows']}")
    return "\n".join(out)


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
