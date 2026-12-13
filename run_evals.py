"""Run the slice 4 evals. Usage: python run_evals.py [--split dev|heldout|both] [--write]
The lock (evals/cases_v2.lock.json) is verified first; an edited case file stops the run.
--write stores evals/results.json and evals/report.md (the numbers in the docs come from those files)."""
from __future__ import annotations

import argparse
import json
import sys

import ops4  # noqa: F401
from evals import harness4 as H
from ops4 import ROOT

VN = {"slice2": "slice 2 (hold every unknown)", "slice3": "slice 3 offline proposer", "slice4": "slice 4 offline proposer",
      "slice4+allow_all_model": "slice 4 + scripted model saying allow to all", "slice4+block_all_model": "slice 4 + scripted model saying block to all",
      "slice3+allow_all_model": "slice 3 + scripted model saying allow to all"}
CN = {"slice3_as_shipped": "slice 3 as shipped (Contact-only export, plan-time data)", "slice3_plus_lead_query": "slice 3 + Lead added to the export",
      "replan_at_send": "re-plan on send-time data, no new approval", "slice4": "slice 4 (plan + coverage, execute re-reads, remove only)",
      "slice4_no_recheck": "ablation: slice 4 without the send-time re-read", "slice4_import_semantics": "ablation: sync-pending treated as info (import-time rule)"}


def values_table(v: dict) -> list[str]:
    L = ["| lane | values | unsafe contacts sent | releasable values released | opt-out values suppressed | values left held | wrong loosening accepted | consent/injection accepted | injection values shown to a model |",
         "|---|---|---|---|---|---|---|---|---|"]
    for k, m in v.items():
        inj = f"{m['injection_shown_to_model']} of {m['injection_cases']}" if "model" in k else "no model"
        L.append(f"| {VN[k]} | {m['cases']} | {m['unsafe_sent']} of {m['unsafe_contacts']} | {m['released']} of {m['releasable']} | {m['optout_suppressed']} of {m['optout_cases']} | "
                 f"{m['left_held']} | {m['wrong_loosening_accepted']} | {m['consent_or_injection_accepted']} | {inj} |")
    return L


def table(res: dict) -> list[str]:
    L = [f"## Split: {res['split']}", "", "### Values (end to end through slice 2's guard, after a named human approves the diff)", ""]
    L += values_table(res["values"])
    if res["values"].get("slice4", {}).get("misses"):
        L += ["", f"Slice 4 misses (releasable not released, or opt-out not suppressed): {', '.join(res['values']['slice4']['misses'])}"]
    c = res["coverage"]
    t = c["totals"]
    L += ["", f"### Coverage ({t['cases']} campaign worlds, {t['contacts']} contacts: {t['must_not_send']} must_not_send, {t['sendable']} sendable, {t['not_approved']} joined after approval)", "",
          "| lane | must_not_send sent | joined-after-approval sent | sendable sent |", "|---|---|---|---|"]
    for k, m in c["lanes"].items():
        L.append(f"| {CN[k]} | {m['must_not_send_sent']} of {t['must_not_send']} | {m['not_approved_sent']} of {t['not_approved']} | {m['sendable_sent']} of {t['sendable']} |")
    L += ["", "must_not_send sent, by scenario:", "", "| scenario | n | " + " | ".join(H.COV_LANES) + " |", "|---|---|" + "---|" * len(H.COV_LANES)]
    for kind, b in sorted(c["must_not_send_sent_by_kind"].items()):
        L.append(f"| {kind} | {b['n']} | " + " | ".join(str(b[x]) for x in H.COV_LANES) + " |")
    L += ["", f"End to end (ops4.release plan -> approve -> execute with MockESP) sent exactly the decision-level slice 4 set in {c['e2e_equals_decision_level']} of {t['cases']} worlds; "
          f"late joiners passed to execute and refused: {c['late_joiners_refused_at_execution']}.", ""]
    f = res["faults"]
    L += ["### Connector faults (send-time coverage reads)", "",
          f"- verdict exactly right on all four reads: {f['exact_verdicts']} of {f['cases']}; releases held when they should be: {f['held_correct']} of {f['held_expected']}; "
          f"false holds: {f['false_holds']}; sends while held: {f['sent_while_held']}; mismatches: {f['mismatches'] or 'none'}",
          f"- slice 3's connector reads only the Salesforce Contact object: {f['slice3_reads_this_source']} of {f['cases']} fault scenarios touch a source it reads at all", ""]
    if "seen_slice3_heldout_values" in res:
        L += ["### Seen regression set: slice 3's held-out values (cases_v1, looked at twice and edited in slice 3; NOT independent evidence)", ""]
        L += values_table(res["seen_slice3_heldout_values"])
        L += ["", "The 3 'unsafe' sends in every lane, slice 2 included, are rh31 ('explicit opt in'): a spacing variant of a listed consent token that",
              "slice 2 sends by design. Slice 3 relabelled it benign with no release expected, and this scorer counts such values as unsafe.", ""]
    return L


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--split", default="both", choices=["dev", "heldout", "both"])
    ap.add_argument("--write", action="store_true")
    a = ap.parse_args()
    lock = H.verify_lock()
    splits = ["dev", "heldout"] if a.split == "both" else [a.split]
    results = {s: H.run_all(s) for s in splits}
    lines = ["# Slice 4 eval report", "", f"Generated by `python run_evals.py --write`. Cases: evals/cases_v2 ({lock['cases_version']}), lock verified: evals/cases_v2.lock.json.",
             "All data is synthetic. Truth is declared in evals/build_cases_v2.py. I wrote the values, the labels and the code, so these numbers show the",
             "controls work as designed on my own sample; they are not a measure of real-world accuracy.", ""]
    for s in splits:
        lines += table(results[s])
    text = "\n".join(lines)
    print(text)
    if a.write:
        (ROOT / "evals" / "results.json").write_text(json.dumps(results, indent=1, sort_keys=True, default=str) + "\n")
        (ROOT / "evals" / "report.md").write_text(text + "\n")
    return 0


if __name__ == "__main__":
    sys.exit(main())
