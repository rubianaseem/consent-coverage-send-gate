"""Slice 2 pipeline: slice 1 plan -> fail-closed guard -> holdout assignment -> review artefacts -> bundle.

1. Slice 1 (cpo.pipeline.plan, vendored unchanged) builds its plan in <out>/slice1/: audience spec, SQL segment,
   drafts, preflight, its own blockers.
2. The guard re-reads the RAW exports (CRM contacts, subscriptions, suppression list, ESP status, Salesforce opt-out,
   sync manifest) and decides SEND / HOLD / SUPPRESS per contact. Final SEND needs slice 1 SEND and guard SEND.
3. Eligible contacts get a logged holdout arm; holdout rows never enter the send plan.
4. Unrecognised values go to the review queue; an optional model may propose mappings, never applied.
5. Everything the reviewer sees, plus the validator source, is hashed into review_bundle.json.
Nothing here sends, schedules or writes to a CRM.
"""
from __future__ import annotations

import json
from datetime import datetime
from pathlib import Path

from cpo.audit import AuditLog
from cpo.pipeline import PLAN_FIELDS, plan as slice1_plan
from cpo.util import canonical_json, parse_dt, pseudonym, read_csv, read_plain_csv, sha256_bytes, sha256_file, write_csv

from . import approval, holdout, proposals
from .guard import evaluate
from .values import load_registry

ROOT = Path(__file__).resolve().parent.parent
SLICE1_KEYS = ("contacts", "companies", "subscriptions", "suppression", "send_history", "event_attendance", "seed_list")


def default_inputs(root=ROOT) -> dict:
    root = Path(root)
    d = {k: root / f"sample_{k}.csv" for k in SLICE1_KEYS}
    d.update({"manifest": root / "sample_export_manifest.json", "esp": root / "sample_esp_status.csv",
              "salesforce": root / "sample_salesforce_optout.csv", "sync": root / "sample_sync_manifest.json"})
    return d


def load_world(inputs: dict) -> dict:
    return {"contacts": read_csv(inputs["contacts"]), "subscriptions": read_csv(inputs["subscriptions"]),
            "suppression": read_csv(inputs["suppression"]), "esp": read_csv(inputs["esp"]),
            "salesforce": read_csv(inputs["salesforce"]), "sync": json.loads(Path(inputs["sync"]).read_text())}


def run(brief_path, inputs: dict, out_dir, as_of: str, client=None, cfg_dir=ROOT / "config", sleep=None) -> dict:
    out = Path(out_dir)
    if (out / "manifest.json").exists():
        raise RuntimeError(f"{out} already holds a finished run; use a new --out (or `replay` to check it)")
    out.mkdir(parents=True, exist_ok=True)
    cfg_dir = Path(cfg_dir)
    now = parse_dt(as_of)
    s1 = slice1_plan(brief_path, {k: inputs[k] for k in (*SLICE1_KEYS, "manifest")}, out / "slice1", cfg_dir, as_of)
    brief = json.loads(Path(brief_path).read_text())
    reg = load_registry(cfg_dir / "flag_values.json")
    sources = json.loads((cfg_dir / "sources.json").read_text())
    hcfg = json.loads((cfg_dir / "holdout.json").read_text())
    world = load_world(inputs)
    g = evaluate(world, brief.get("subscription_type", ""), now, reg, sources)
    s1_dec = {d["contact_id"]: d for d in s1["decisions"]}
    blockers = [{"origin": "slice1", **b} for b in s1["blockers"]] + [{"origin": "guard", **b} for b in g["blockers"]]
    eligible = [cid for cid, d in s1_dec.items() if d["action"] == "SEND" and g["decisions"].get(cid, {}).get("action") == "SEND"]
    arms = holdout.assign(brief["campaign_id"], eligible, hcfg, as_of)
    arm_of = {r["contact_id"]: r["arm"] for r in arms}
    s1_rows = read_plain_csv(out / "slice1" / "send_plan_proposed.csv")
    rec = [r for r in s1_rows if r["row_type"] == "recipient" and arm_of.get(r["contact_id"]) == "treatment"]
    seeds = [r for r in s1_rows if r["row_type"] == "seed"] if rec else []
    if not rec and not blockers:
        blockers.append({"origin": "guard", "code": "EMPTY_SEND_LIST_AFTER_GUARD", "source": "", "detail": "no recipient passed both slices"})
    write_csv(out / "guarded_send_plan.csv", seeds + rec, PLAN_FIELDS)
    write_csv(out / "audience_assignment.csv", arms, holdout.FIELDS)
    decisions = []
    for cid in sorted(set(s1_dec) | set(g["decisions"])):
        sd, gd = s1_dec.get(cid), g["decisions"].get(cid)
        s1a = sd["action"] if sd else "NOT_IN_SEGMENT"
        ga = gd["action"] if gd else "NOT_EVALUATED"
        if s1a == "NOT_IN_SEGMENT":
            continue
        if s1a == "SEND" and ga == "SEND":
            final = "SEND" if arm_of.get(cid) == "treatment" else "HOLDOUT"
        elif "SUPPRESS" in (s1a, ga) or "EXCLUDE" in (s1a, ga):
            final = "SUPPRESS"
        elif s1a == "DEFER":
            final = "DEFER"
        else:
            final = "HOLD"
        decisions.append({"contact_id": cid, "slice1_action": s1a, "slice1_code": sd["code"] if sd else "",
                          "guard_action": ga, "guard_codes": gd["codes"] if gd else [], "final_action": final,
                          "caught_only_by_slice2": s1a == "SEND" and ga != "SEND"})
    counts: dict[str, int] = {}
    for d in decisions:
        counts[d["final_action"]] = counts.get(d["final_action"], 0) + 1
    held = counts.get("HOLD", 0)
    queue = proposals.build_queue(g["unknown_values"], reg)
    trace = AuditLog(out / "audit.jsonl", clock=lambda: now)
    props = proposals.propose(queue, client, log=lambda e: trace.append({"stage": "model", **e}), sleep=sleep)
    write_csv(out / "unknown_values.csv", proposals.public_queue(queue),
              ["id", "field", "raw_value", "contacts", "rule", "instruction_shaped", "model_eligible", "hint"])
    (out / "alias_proposals.json").write_text(json.dumps(props, indent=2, ensure_ascii=False, sort_keys=True) + "\n")
    write_csv(out / "reconciliation.csv", [dict(c, block_codes=";".join(c["block_codes"])) for c in g["conflicts"]],
              ["contact_id", "allow_source", "allow_field", "block_codes", "allow_is_newer", "resolution"])
    fp = {k: sha256_file(v) for k, v in sorted(inputs.items())} | {"brief": sha256_file(brief_path), "as_of": as_of,
                                                                     "slice1_run_id": s1["run_id"]}
    run_id = "fcg_" + sha256_bytes(canonical_json(fp).encode())[:12]
    report = {"campaign_id": brief["campaign_id"], "run_id": run_id, "as_of": as_of, "blockers": blockers, "final_counts": counts,
              "slice1_sends": sum(1 for d in s1_dec.values() if d["action"] == "SEND"),
              "caught_only_by_slice2": sum(d["caught_only_by_slice2"] for d in decisions), "unknown_values": len(queue),
              "conflicts": len(g["conflicts"]), "decisions": decisions}
    (out / "guard_report.json").write_text(json.dumps(report, indent=2, sort_keys=True) + "\n")
    salt = "demo-salt-not-secret"
    emails = {c["contact_id"]: c.get("email", "") for c in world["contacts"]}
    for d in decisions:
        trace.append({"stage": "decision", "run_id": run_id, "contact": pseudonym(emails.get(d["contact_id"], ""), salt),
                      "contact_id": d["contact_id"], "final_action": d["final_action"], "guard_codes": d["guard_codes"]})
    _packet(out, report, queue, props, g["conflicts"], arms, rec, seeds)
    summary = {"campaign_id": brief["campaign_id"], "run_id": run_id, "blockers": blockers, "held_contacts": held,
               "recipients": len(rec), "seed_rows": len(seeds), "holdout_rows": sum(1 for a in arms if a["arm"] == "holdout")}
    bsha = approval.build_bundle(out, summary)
    m = {"run_id": run_id, "campaign_id": brief["campaign_id"], "as_of": as_of, "inputs": fp, "bundle_sha256": bsha,
         "approvable": not blockers, "brief": str(brief_path)}
    (out / "manifest.json").write_text(json.dumps(m, indent=2) + "\n")
    trace.append({"stage": "package", "run_id": run_id, "bundle_sha256": bsha, "approvable": not blockers})
    return {"run_dir": str(out), "run_id": run_id, "bundle_sha256": bsha, "approvable": not blockers, "report": report,
            "proposals": props, "held": held, "recipients": len(rec), "holdout": summary["holdout_rows"]}


def _packet(out: Path, report, queue, props, conflicts, arms, rec, seeds):
    L = [f"# Review packet: {report['campaign_id']}", "", f"Run {report['run_id']}, as of {report['as_of']}. Synthetic data.", ""]
    if report["blockers"]:
        L += ["## Blockers (the bundle cannot be approved)", ""] + [f"- {b['origin']}: {b['code']} {b.get('source', '')} {b.get('detail', '')}".rstrip() for b in report["blockers"]] + [""]
    c = report["final_counts"]
    L += ["## Outcome", "", f"- Slice 1 would send {report['slice1_sends']} recipients.",
          f"- After the guard: SEND {c.get('SEND', 0)}, HOLDOUT {c.get('HOLDOUT', 0)}, HOLD {c.get('HOLD', 0)}, SUPPRESS {c.get('SUPPRESS', 0)}, DEFER {c.get('DEFER', 0)}.",
          f"- Caught only by slice 2: {report['caught_only_by_slice2']}.", f"- Plan rows: {len(rec)} recipients and {len(seeds)} seed rows.", "",
          "## Held and suppressed contacts", "", "| contact | slice 1 | guard | final |", "|---|---|---|---|"]
    for d in report["decisions"]:
        if d["final_action"] in ("HOLD", "SUPPRESS", "DEFER"):
            L.append(f"| {d['contact_id']} | {d['slice1_action']} {d['slice1_code']} | {d['guard_action']} {' '.join(d['guard_codes'])} | {d['final_action']} |")
    L += ["", "## Unrecognised values (fail closed, nothing applied)", ""]
    for q in queue:
        L.append(f"- {q['id']} {q['field']} = {q['raw_value']!r} on {q['contacts']} contact(s){' [instruction-shaped, hidden]' if q['instruction_shaped'] else ''}{'; ' + q['hint'] if q['hint'] else ''}")
    L += ["", f"Alias proposals: mode {props['mode']}, {len(props['proposals'])} proposed, {len(props['rejected'])} rejected. Proposals are never applied.", ""]
    if conflicts:
        L += ["## Cross-system conflicts (most restrictive wins)", ""] + [
            f"- {x['contact_id']}: {x['allow_source']} {x['allow_field']} says allow{' (newer)' if x['allow_is_newer'] else ''}; blocked by {', '.join(x['block_codes'])}" for x in conflicts] + [""]
    L += ["## Holdout", "", f"- {sum(1 for a in arms if a['arm'] == 'holdout')} of {len(arms)} eligible contacts are in the holdout (logged, never sent).", ""]
    (out / "review_packet.md").write_text("\n".join(L) + "\n")


def replay(run_dir, out_dir) -> dict:
    m = json.loads((Path(run_dir) / "manifest.json").read_text())
    inputs = default_inputs()
    r = run(m["brief"], inputs, out_dir, m["as_of"])
    same = {f: sha256_file(Path(run_dir) / f) == sha256_file(Path(out_dir) / f) for f in
            ("guarded_send_plan.csv", "audience_assignment.csv", "guard_report.json", "unknown_values.csv")}
    return {"identical": all(same.values()), "files": same, "bundle_original": m["bundle_sha256"], "bundle_replay": r["bundle_sha256"]}
