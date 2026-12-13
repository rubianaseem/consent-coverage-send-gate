"""Planning pipeline: brief -> spec -> SQL segment -> drafts -> preflight -> review queue + send-plan bundle.

Stages write checkpoints (checkpoints/<stage>.json, keyed by an input fingerprint). A crashed run resumes from
the last finished stage, so a model-proposed spec is reused instead of being requested again, and the bundle
hash comes out identical. `replay` re-runs a finished plan from its recorded inputs and compares hashes.
Every stage writes a structured line to trace.jsonl; decisions.jsonl is hash-chained and pseudonymised.
Nothing in this module sends, schedules or writes to a CRM.
"""
from __future__ import annotations

import json
import os
import time
from datetime import datetime, timedelta
from pathlib import Path

from .util import read_plain_csv
from . import approval
from .audit import AuditLog
from .drafts import build_variants
from .esp_mock import SimulatedCrash
from .planner import plan_audience
from .preflight import assign_variants, campaign_checks, preview, recipient_decisions
from .spec import compile_spec, spec_hash
from .untrusted import screen
from .util import canonical_json, iso, parse_dt, pseudonym, sha256_bytes, sha256_file, write_csv
from .warehouse import build_warehouse, default_paths, load_exports  # noqa: F401  (default_paths re-exported)

STAGES = ["plan_audience", "segment", "drafts", "preflight"]
PLAN_FIELDS = ["row_type", "contact_id", "email", "variant", "scheduled_utc", "local_send", "notes"]
REVIEW_FIELDS = ["item_type", "ref", "code", "detail", "suggested_action"]
SUGGEST = {
    "HOLD": "Check the record in your CRM; fix the field or leave the contact out. The agent never changes it.",
    "BLOCKER": "Fix the brief, copy, link or export, then re-run the planner. Blocked plans can't be approved.",
    "REVIEW": "Read before approving.",
}


class PipelineError(Exception):
    pass


def load_config(cfg_dir) -> dict:
    d = Path(cfg_dir)
    return {k: json.loads((d / f"{k}.json").read_text()) for k in ("policy", "approvers", "schema", "vocabulary")}


def _fingerprint(brief_path: Path, paths: dict, cfg_dir: Path, as_of: str, engine: str | None) -> dict:
    files = {"brief": sha256_file(brief_path)}
    for k, p in sorted(paths.items()):
        if k != "post_send_activity":
            files[k] = sha256_file(p)
    for f in sorted(Path(cfg_dir).glob("*.json")):
        files["config/" + f.name] = sha256_file(f)
    return {"files": files, "as_of": as_of, "engine": engine or ""}


def _ledger_counts(state_dir: Path | None, nominal: datetime | None, window_days: int) -> dict:
    if not state_dir or not nominal:
        return {}
    p = Path(state_dir) / "plan_ledger.json"
    if not p.exists():
        return {}
    counts: dict[str, int] = {}
    for e in json.loads(p.read_text())["rows"]:
        t = parse_dt(e["scheduled_utc"])
        if t and abs((t - nominal).total_seconds()) < window_days * 86400:
            counts[e["email"]] = counts.get(e["email"], 0) + 1
    return counts


def record_release_in_ledger(run_dir: Path, state_dir: Path):
    """After release, remember the planned sends so the next plan's frequency cap counts them."""
    state_dir = Path(state_dir)
    state_dir.mkdir(parents=True, exist_ok=True)
    p = state_dir / "plan_ledger.json"
    led = json.loads(p.read_text()) if p.exists() else {"rows": [], "runs": []}
    m = approval.manifest(run_dir)
    if m["run_id"] in led["runs"]:
        return led
    rows = read_plain_csv(Path(run_dir) / "released" / "send_plan_proposed.csv")
    led["rows"] += [{"email": r["email"], "scheduled_utc": r["scheduled_utc"], "run_id": m["run_id"]}
                    for r in rows if r["row_type"] == "recipient"]
    led["runs"].append(m["run_id"])
    p.write_text(json.dumps(led, indent=1))
    return led


def plan(brief_path, paths: dict, out_dir, cfg_dir, as_of: str, client=None, engine: str | None = None,
         state_dir=None, crash_after: str | None = None, sleep=time.sleep) -> dict:
    brief_path, out_dir, cfg_dir = Path(brief_path), Path(out_dir), Path(cfg_dir)
    cfg = load_config(cfg_dir)
    policy = dict(cfg["policy"], _sleep=sleep)
    schema, vocab = cfg["schema"], cfg["vocabulary"]
    now = parse_dt(as_of)
    if now is None:
        raise PipelineError(f"bad --as-of {as_of!r}")
    if (out_dir / "manifest.json").exists():
        raise PipelineError(f"{out_dir} already holds a finished plan; use a new --out (or `replay` to check it)")
    from .warehouse import _duckdb_available
    engine = engine or ("duckdb" if _duckdb_available() else "sqlite")
    fp = _fingerprint(brief_path, paths, cfg_dir, as_of, engine)
    fp_hash = sha256_bytes(canonical_json(fp).encode())
    run_id = "run_" + fp_hash[:12]
    out_dir.mkdir(parents=True, exist_ok=True)
    ck_dir = out_dir / "checkpoints"
    ck_dir.mkdir(exist_ok=True)
    trace = AuditLog(out_dir / "trace.jsonl", clock=lambda: now)
    salt = os.environ.get("CPO_TRACE_SALT", "demo-salt-not-secret")
    brief = json.loads(brief_path.read_text())
    data = load_exports(paths, schema)
    wh = build_warehouse(data, engine)
    log_events: list[dict] = []

    def ck(stage, fn):
        p = ck_dir / f"{stage}.json"
        if p.exists():
            saved = json.loads(p.read_text())
            if saved.get("fingerprint") == fp_hash:
                trace.append({"stage": stage, "status": "resumed_from_checkpoint", "run_id": run_id})
                return saved["value"]
        t0 = time.perf_counter()
        value = fn()
        p.write_text(json.dumps({"fingerprint": fp_hash, "value": value}, sort_keys=True))
        trace.append({"stage": stage, "status": "done", "run_id": run_id, "ms": round((time.perf_counter() - t0) * 1000, 1),
                      "summary": _stage_summary(stage, value)})
        if crash_after == stage:
            raise SimulatedCrash(f"injected crash after stage {stage}")
        return value

    notes_screen = screen(brief.get("notes", ""))

    planned = ck("plan_audience", lambda: plan_audience(brief, schema, vocab, policy, client=client, log=log_events.append))

    def seg():
        if planned["spec"] is None:
            return {"ids": [], "sql": "", "params": [], "spec_sha256": ""}
        sql, params = compile_spec(planned["spec"], schema)
        ids = [r[0] for r in wh.query(sql, params)]
        return {"ids": ids, "sql": sql, "params": params, "spec_sha256": spec_hash(planned["spec"]), "engine": wh.engine}
    segment = ck("segment", seg)
    variants = ck("drafts", lambda: build_variants(brief, schema, policy, client=client, log=log_events.append))

    def pre():
        blockers, seeds = campaign_checks(brief, variants, data, schema, policy, now)
        if planned["status"] == "quarantined":
            blockers.append({"code": "BRIEF_AUDIENCE_QUARANTINED", "detail": "audience request reads like instructions; rewrite it"})
        elif planned["status"] != "ok":
            blockers.append({"code": "AUDIENCE_SPEC_INVALID", "detail": "; ".join(planned["notes"])[:200]})
        nominal = None
        try:
            from zoneinfo import ZoneInfo
            from .preflight import send_time_for
            nominal = send_time_for(brief, ZoneInfo(policy["account_timezone"]))
        except Exception:
            nominal = None
        ledger = _ledger_counts(state_dir, nominal, policy["frequency_cap"]["window_days"])
        decisions = recipient_decisions(segment["ids"], brief, variants, data, policy, now, planned_sends=ledger)
        sendable = [d for d in decisions if d["action"] == "SEND"]
        passed = [d["contact_id"] for d in sendable if d["send_utc"] and parse_dt(d["send_utc"]) <= now]
        if passed:
            blockers.append({"code": "SEND_TIME_PASSED", "detail": f"{len(passed)} recipients' local send time has already passed"})
        if planned["spec"] is not None and not sendable:
            blockers.append({"code": "EMPTY_SEND_LIST", "detail": "no recipient passed preflight"})
        return {"blockers": blockers, "decisions": decisions, "seeds": seeds}
    pf = ck("preflight", pre)
    return _package(out_dir, run_id, fp, brief, data, planned, segment, variants, pf, notes_screen, now, policy, salt,
                    trace, log_events)


def _stage_summary(stage, v) -> dict:
    if stage == "plan_audience":
        return {"status": v["status"], "source": (v["spec"] or {}).get("source", "")}
    if stage == "segment":
        return {"rows": len(v["ids"]), "engine": v.get("engine", "")}
    if stage == "drafts":
        return {"variants": [x["id"] + ":" + x["source"] for x in v]}
    if stage == "preflight":
        acts: dict[str, int] = {}
        for d in v["decisions"]:
            acts[d["action"]] = acts.get(d["action"], 0) + 1
        return {"blockers": len(v["blockers"]), "actions": acts}
    return {}


def _package(out_dir, run_id, fp, brief, data, planned, segment, variants, pf, notes_screen, now, policy, salt, trace, log_events):
    contacts = {c["contact_id"]: c for c in data["contacts"]}
    companies = {c["company_id"]: c for c in data["companies"]}
    cid = brief.get("campaign_id", "")
    blockers = pf["blockers"]
    sends = [d for d in pf["decisions"] if d["action"] == "SEND"]
    rows = []
    vmap = assign_variants(cid, [d["contact_id"] for d in sends], variants)
    if sends:
        first = min(parse_dt(d["send_utc"]) for d in sends)
        seed_time = iso(first - timedelta(hours=1))
        rows += [{"row_type": "seed", "contact_id": "", "email": s["email"], "variant": v["id"], "scheduled_utc": seed_time,
                  "local_send": "", "notes": f"seed {s['inbox_type']}"} for s in pf["seeds"] for v in variants]
    for d in sends:
        rows.append({"row_type": "recipient", "contact_id": d["contact_id"], "email": d["email"],
                     "variant": vmap[d["contact_id"]], "scheduled_utc": d["send_utc"],
                     "local_send": d["local_send"], "notes": ";".join(d["notes"])})
    write_csv(out_dir / "send_plan_proposed.csv", rows, PLAN_FIELDS)
    (out_dir / "audience_spec.json").write_text(json.dumps({"spec": planned["spec"], "status": planned["status"],
                                                             "notes": planned["notes"], "spec_sha256": segment["spec_sha256"]}, indent=2, sort_keys=True) + "\n")
    (out_dir / "segment.sql").write_text(f"-- compiled from audience_spec.json (spec_sha256 {segment['spec_sha256']})\n"
                                         f"-- params: {json.dumps(segment['params'])}\n{segment['sql']}\n")
    previews = []
    for d in sends[:3]:
        c = contacts[d["contact_id"]]
        v = next(x for x in variants if x["id"] == vmap[d["contact_id"]])
        previews.append({"contact_id": d["contact_id"], "variant": v["id"], **preview(v, c, companies.get(c["company_id"]))})
    (out_dir / "drafts.json").write_text(json.dumps({"variants": variants, "previews": previews}, indent=2, sort_keys=True) + "\n")
    review = []
    for b in blockers:
        review.append({"item_type": "blocker", "ref": b.get("variant", "") or b.get("link", "")[:80], "code": b["code"],
                       "detail": b.get("detail", ""), "suggested_action": SUGGEST["BLOCKER"]})
    for d in pf["decisions"]:
        if d["action"] == "HOLD":
            review.append({"item_type": "recipient_hold", "ref": d["contact_id"], "code": d["code"], "detail": ",".join(d["all_codes"]),
                           "suggested_action": SUGGEST["HOLD"]})
    for r in planned["review"]:
        review.append({"item_type": "review_flag", "ref": "audience_spec.json", "code": r["code"], "detail": r["detail"],
                       "suggested_action": SUGGEST["REVIEW"]})
    if notes_screen["status"] == "quarantined":
        review.append({"item_type": "review_flag", "ref": "brief.notes", "code": "NOTES_QUARANTINED",
                       "detail": "brief notes contained instruction-like text; they were not used anywhere", "suggested_action": SUGGEST["REVIEW"]})
    fb = sum(1 for d in sends if any(n.startswith("TOKEN_FALLBACK") for n in d["notes"]))
    tzf = sum(1 for d in sends if "TZ_FALLBACK_ACCOUNT" in d["notes"])
    if fb:
        review.append({"item_type": "review_flag", "ref": "drafts.json", "code": "TOKEN_FALLBACK_USED", "detail": f"{fb} recipients get a fallback value",
                       "suggested_action": SUGGEST["REVIEW"]})
    if tzf:
        review.append({"item_type": "review_flag", "ref": "send_plan_proposed.csv", "code": "TZ_FALLBACK_ACCOUNT",
                       "detail": f"{tzf} recipients have no time zone and use {policy['account_timezone']}", "suggested_action": SUGGEST["REVIEW"]})
    for q in data["dq"]:
        review.append({"item_type": "data_quality", "ref": f"{q['table']}:{q['id']}", "code": q["issue"].upper(), "detail": "",
                       "suggested_action": "Fix at source if it matters for this send."})
    write_csv(out_dir / "review_queue.csv", review, REVIEW_FIELDS)
    actions: dict[str, int] = {}
    codes: dict[str, int] = {}
    for d in pf["decisions"]:
        actions[d["action"]] = actions.get(d["action"], 0) + 1
        codes[d["code"]] = codes.get(d["code"], 0) + 1
    report = {"campaign_id": cid, "run_id": run_id, "as_of": iso(now), "segment_rows": len(segment["ids"]),
              "engine": segment.get("engine", ""), "blockers": blockers, "actions": actions, "codes": codes,
              "seeds": len(pf["seeds"]), "decisions": [{k: d[k] for k in ("contact_id", "action", "code", "all_codes", "notes",
                                                                          "send_utc", "local_send", "recent_sends")} for d in pf["decisions"]]}
    (out_dir / "preflight_report.json").write_text(json.dumps(report, indent=2, sort_keys=True) + "\n")
    dl = AuditLog(out_dir / "decisions.jsonl", clock=lambda: now)
    for d in pf["decisions"]:
        dl.append({"run_id": run_id, "contact": pseudonym(d["email"], salt), "contact_id": d["contact_id"], "action": d["action"],
                   "code": d["code"], "all_codes": d["all_codes"]})
    for e in log_events:
        trace.append({"stage": "model", **e})
    comps = ["send_plan_proposed.csv", "preflight_report.json", "drafts.json", "review_queue.csv", "audience_spec.json", "segment.sql"]
    bundle = {"campaign_id": cid, "run_id": run_id, "subscription_type": brief.get("subscription_type"),
              "promoted_event_id": brief.get("promoted_event_id", ""), "blockers": len(blockers),
              "recipients": len(sends), "seed_rows": sum(1 for r in rows if r["row_type"] == "seed"),
              "components": {c: sha256_file(out_dir / c) for c in comps}}
    (out_dir / approval.BUNDLE).write_text(json.dumps(bundle, indent=2, sort_keys=True) + "\n")
    art = {"sha256": sha256_file(out_dir / approval.BUNDLE), "approvable": not blockers}
    if blockers:
        art["reason"] = f"{len(blockers)} preflight blocker(s): " + ", ".join(sorted({b['code'] for b in blockers}))
    m = {"run_id": run_id, "campaign_id": cid, "as_of": iso(now), "exported_at": data["manifest"].get("exported_at"),
         "inputs": fp, "artifacts": {approval.BUNDLE: art}}
    (out_dir / "manifest.json").write_text(json.dumps(m, indent=2) + "\n")
    trace.append({"stage": "package", "status": "done", "run_id": run_id, "summary": {"recipients": len(sends), "blockers": len(blockers)}})
    return {"run_dir": str(out_dir), "run_id": run_id, "blockers": blockers, "actions": actions, "codes": codes,
            "segment": segment["ids"], "decisions": pf["decisions"], "bundle_sha256": art["sha256"], "approvable": not blockers,
            "spec": planned["spec"], "variants": variants}
