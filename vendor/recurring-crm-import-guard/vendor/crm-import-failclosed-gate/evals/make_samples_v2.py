"""Builds sample_portal_snapshot.json and sample_sandbox_crm.json for this repo from slice 1's synthetic samples.

Differences from slice 1: one added property, hs_email_optout ('Unsubscribed from all email', a HubSpot-style opt-out flag
that slice 1's policy does not know about), consent-withdrawn records carry hs_email_optout=true, and the export time is
moved to 2026-11-29 so the 24h snapshot rule can be demonstrated. Run: python evals/make_samples_v2.py
"""
import json
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
S1 = ROOT / "slice1"
PROP = {"field_type": "booleancheckbox", "label": "Unsubscribed from all email", "name": "hs_email_optout", "type": "enumeration",
        "options": [{"label": "True", "value": "true"}, {"label": "False", "value": "false"}]}


def main(src=S1):
    snap = json.loads((src / "sample_portal_snapshot.json").read_text())
    box = json.loads((src / "sample_sandbox_crm.json").read_text())
    for obj in (snap, box):
        obj["properties"] = [p for p in obj["properties"] if p["name"] != "hs_email_optout"] + [PROP]
    snap["exported_at"] = "2026-11-29T09:00:00Z"
    snap["dependencies"].append({"id": "wf-105", "name": "Global opt-out suppression", "type": "workflow",
                                 "references": [{"property": "hs_email_optout", "values": ["true"]}]})
    for r in box["records"].values():
        r["hs_email_optout"] = "true" if r.get("marketing_consent") == "withdrawn" else "false"
    box["_synthetic"] = "SYNTHETIC DATA. Local mock CRM. The agent only ever writes to a copy of this file."
    (ROOT / "sample_portal_snapshot.json").write_text(json.dumps(snap, indent=2, sort_keys=True) + "\n")
    (ROOT / "sample_sandbox_crm.json").write_text(json.dumps(box, indent=2, sort_keys=True) + "\n")


if __name__ == "__main__":
    main()
