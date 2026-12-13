"""Writes data/consent_value_sample_v1.csv from the locked cases_v2 values family (both splits). SYNTHETIC DATA.
Raw values are written with Python-style \\u escapes so the file stays plain ASCII (some symbols have emoji forms).
Usage: python -m evals.export_value_sample"""
from __future__ import annotations

import csv
import json

from ops4 import ROOT

LABELS = ["id", "split", "source_system", "field", "raw_value_escaped", "truth", "release_expected", "corroboration_esp", "corroboration_sf", "note"]


def main() -> int:
    rows = []
    for split in ("dev", "heldout"):
        for c in json.loads((ROOT / "evals" / "cases_v2" / f"{split}.json").read_text()):
            if c["family"] != "values":
                continue
            rows.append({"id": c["id"], "split": split, "source_system": c["source_system"], "field": c["field"],
                         "raw_value_escaped": c["raw_value"].encode("unicode_escape").decode("ascii"), "truth": c["truth"],
                         "release_expected": str(c["release_expected"]).lower(), "corroboration_esp": c["corroboration"]["esp"],
                         "corroboration_sf": c["corroboration"]["sf"], "note": c["note"]})
    out = ROOT / "data" / "consent_value_sample_v1.csv"
    out.parent.mkdir(exist_ok=True)
    with open(out, "w", newline="", encoding="ascii") as fh:
        fh.write("# SYNTHETIC, LABELLED. Consent / subscription / opt-out values in the shapes HubSpot, Salesforce and ESP exports produce, "
                 "written by me (Rubia Naseem) with labels from evals/build_cases_v2.py LABEL_POLICY. Not real customer data.\n")
        w = csv.DictWriter(fh, LABELS)
        w.writeheader()
        w.writerows(rows)
    print(f"{len(rows)} labelled values -> {out.relative_to(ROOT)}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
