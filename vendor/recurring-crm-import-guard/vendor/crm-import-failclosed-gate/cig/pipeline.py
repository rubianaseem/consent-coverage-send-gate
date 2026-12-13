"""Slice 2 orchestration: slice 1's decoder, validators, dry-run, risk scorer and bundle writer, plus the gates in cig/.

plan_import / plan_request write one run folder (slice 1's files, plus mapping.json with sources, gate_report.json,
registry_queue.csv, proposals.json, review_packet.md and review_bundle.json). Apply and rollback only touch the local sandbox
file and the run folder; apply needs cig.approval.verify_approval() to pass.
"""
from __future__ import annotations

import csv
import json
from collections import Counter
from datetime import datetime
from pathlib import Path

from ccp import pipeline as p1
from ccp import sandbox
from ccp.audit import AuditLog
from ccp.crm_mock import DryRunIncomplete  # noqa: F401  (re-exported for tests)
from ccp.ops import import_ops, with_id
from ccp.risk import score
from ccp.schema import Snapshot
from ccp.util import decode_bytes, mask_email, parse_csv_text, read_json, sha256_bytes, sha256_file, write_json
from ccp.validators import validate_import

from . import approval, gate, growth, lifecycle, proposals
from .registry import alias_dict, load_registry
from .vocab import detect_style, load_vocab, map_headers_v2

ROOT = Path(__file__).resolve().parent.parent
QUEUE_FIELDS = ["id", "property", "key", "count", "eligible", "note", "rows"]
RANK = gate.RANK


def overlay_default(root: Path = ROOT) -> Path:
    return root / ".state" / "registry_overlay.json"


def load_config(root: Path = ROOT, overlay_path: Path | None = None) -> dict:
    s1 = p1.load_config(root / "slice1")
    overlay = overlay_path if overlay_path is not None else overlay_default(root)
    return {"root": root, "policy": s1["policy"], "synonyms": s1["synonyms"], "policy2": read_json(root / "config" / "policy_v2.json"),
            "approvers": read_json(root / "config" / "approvers.json"), "vocab": load_vocab(root),
            "semantics": read_json(root / "config" / "blank_semantics.json"), "registry": load_registry(root, overlay),
            "overlay_path": overlay, "aliases": {}}


def _safe_decision(d: dict) -> dict:
    """Quarantined (instruction-shaped) header text never reaches a reviewed file; only its hash prefix does."""
    if d.get("method") == "quarantined":
        return dict(d, header=f"[quarantined sha:{sha256_bytes(d['header'].encode())[:8]}]")
    return d


def _write_queue(run_dir: Path, queue: dict) -> list[dict]:
    items = []
    for i, (_, q) in enumerate(sorted(queue.items(), key=lambda kv: (kv[0][0], kv[0][1])), 1):
        items.append({"id": f"q{i:02d}", **q, "eligible": "yes" if q["eligible"] else "no", "rows": " ".join(map(str, q["rows"][:8]))})
    with open(run_dir / "registry_queue.csv", "w", newline="", encoding="utf-8") as fh:
        w = csv.DictWriter(fh, fieldnames=QUEUE_FIELDS, extrasaction="ignore", lineterminator="\n")
        w.writeheader()
        w.writerows(items)
    return items


def _packet(run_dir: Path, run_id: str, kind: str, risk: dict, report: dict, items: list[dict], review_n: int) -> None:
    lines = [f"# Review packet {run_id}", "", "SYNTHETIC DEMO DATA. No CRM writes by this tool.", "",
             f"Risk tier: **{risk['tier']}** (score {risk['score']}). Review items: {review_n}.", ""]
    if report.get("header_changes"):
        lines += ["## Header decisions that differ from slice 1", ""] + [
            f"- '{h['header']}': slice 1 {h['slice1']}, now {h['slice2']} ({h['source']})" for h in report["header_changes"]] + [""]
    if report.get("dropped"):
        lines += ["## Columns that will NOT be imported but look important", ""] + [f"- {d['code']}: {d['detail']}" for d in report["dropped"]] + [""]
    if items:
        lines += ["## Unrecognised picklist values (registry queue)", ""] + [
            f"- {q['id']} {q['property']}: '{q['key']}' x{q['count']} ({'eligible' if q['eligible'] == 'yes' else 'not eligible: ' + q['note']})" for q in items[:30]] + [""]
    if report.get("lifecycle"):
        lines += ["## Lifecycle", "", report["lifecycle"], ""]
    lines += ["## Stats", "", "```", json.dumps(report.get("stats", {}), sort_keys=True), "```", "",
              "A named person approves with the SHA-256 of review_bundle.json and states how many review items they read."]
    (run_dir / "review_packet.md").write_text("\n".join(lines) + "\n", encoding="utf-8")


def _review(run_id, findings, rowmap=None):
    rowmap = rowmap or {}
    return [{"change_id": run_id, "row": f["row"] or "", "record": rowmap.get(f["row"], {}).get("email", "") if f["row"] else "",
             "property": f["property"] or "", "code": f["code"], "severity": f["severity"], "detail": f["detail"]}
            for f in findings if RANK.get(f["severity"], 0) >= RANK["medium"]]


def plan_import(path, *, snapshot_path, sandbox_path, out_dir, now: datetime, cfg: dict, model=None, api_failures=None) -> dict:
    root = cfg["root"]
    data = Path(path).read_bytes()
    snap = Snapshot.from_dict(read_json(snapshot_path))
    p1.ensure_sandbox(sandbox_path, root / "sample_sandbox_crm.json")
    state = sandbox.load(sandbox_path)
    input_sha = sha256_bytes(data)
    reg_sig = sha256_file(cfg["overlay_path"]) if Path(cfg["overlay_path"]).exists() else "no-overlay"
    run_id = "imp2-" + sha256_bytes(data + snap.fingerprint.encode() + reg_sig.encode())[:10]
    run_dir = Path(out_dir) / run_id
    run_dir.mkdir(parents=True, exist_ok=True)
    log = AuditLog(run_dir / "trace.jsonl", clock=lambda: now).append
    log({"event": "run_started", "kind": "import", "input_sha256": input_sha, "model": getattr(model, "name", "none"), "registry": reg_sig[:12]})
    text, enc, file_findings = decode_bytes(data)
    headers, rows = parse_csv_text(text)
    cols = [[r[i] for r in rows] for i in range(len(headers))]
    log({"event": "decoded", "encoding": enc, "rows": len(rows), "columns": len(headers),
         "style": detect_style(headers, cfg["vocab"])})
    reg, p, p2 = cfg["registry"], cfg["policy"], cfg["policy2"]
    decisions, s1 = map_headers_v2(headers, cols, snap, cfg["synonyms"], reg, p, p2, cfg["vocab"], log=log)
    changes = [{"header": d["header"] if not d.get("method") == "quarantined" else "[quarantined]", "slice1": f"{a['status']} {a['target'] or ''}".strip(),
                "slice2": f"{d['status']} {d['target'] or ''}".strip(), "source": d["source"]}
               for d, a in zip(decisions, s1) if (d["status"], d["target"]) != (a["status"], a["target"])]
    log({"event": "mapped", "mapped": sum(d["status"] == "mapped" for d in decisions), "held": sum(d["status"] == "held" for d in decisions),
         "unmapped": sum(d["status"] == "unmapped" for d in decisions), "changed_from_slice1": len(changes)})
    prop_out = proposals.propose_headers(model, decisions, cols, snap, reg, p2, log=log)
    v = validate_import(headers, rows, decisions, snap, state["records"], p, alias_dict(reg), file_findings)
    g = gate.gate_rows(rows, decisions, snap, v, state["records"], p2, reg, cfg["semantics"]) if rows else {"findings": [], "queue": {}, "stats": {}}
    dfind, draw = gate.dropped_as_findings(headers, cols, decisions, snap, reg, p2)
    findings = p1._snapshot_findings(snap, state, now, p) + v["findings"] + g["findings"] + dfind + gate.vocab_held_findings(decisions)
    ops = import_ops(v["rows"], state["records"], run_id)
    dry, dfs = p1._dry_run(run_dir, snap, ops, cfg, api_failures, log)
    findings += dfs
    write_json(run_dir / "dry_run.json", dry)
    write_json(run_dir / "mapping.json", [_safe_decision(d) for d in decisions])
    items = _write_queue(run_dir, g["queue"])
    reg_prop = proposals.propose_registry(model, [dict(q, eligible=q["eligible"] == "yes") for q in items], snap, log=log)
    write_json(run_dir / "proposals.json", {"headers": prop_out, "registry": reg_prop})
    rowmap = {r["row"]: r for r in v["rows"]}
    review = _review(run_id, findings, rowmap)
    risk = score(findings, p)
    report = {"style": detect_style(headers, cfg["vocab"]), "header_changes": changes, "dropped": draw, "stats": g["stats"],
              "rows": len(rows), "rows_ready": sum(r["status"] == "ready" for r in v["rows"]), "queue_items": len(items)}
    write_json(run_dir / "gate_report.json", report)
    _packet(run_dir, run_id, "import", risk, report, items, len(review))
    log({"event": "gated", "codes": dict(Counter(f["code"] for f in findings if RANK.get(f["severity"], 0) >= 2)), "queue": len(items)})
    ready = report["rows_ready"]
    facts = {"rows": len(rows), "rows_ready": ready, "rows_held": len(rows) - ready,
             "creates": sum(o["kind"] == "create_record" for o in ops), "updates": sum(o["kind"] == "update_value" for o in ops),
             "columns_dropped": v["columns_dropped"],
             "top_findings": [f"{c} x{n}" for c, n in Counter(f["code"] for f in findings if RANK.get(f["severity"], 0) >= 2).most_common(5)],
             "impact": [], "quarantined": []}
    res = p1._finish(run_dir, run_id, "import", input_sha, snap, findings, ops, review, facts, now, model, log, p,
                     extra=["mapping.json"])
    approval.build_bundle(run_dir, root, cfg["overlay_path"])
    res.update(run_dir=str(run_dir), review_bundle_sha256=sha256_file(run_dir / approval.BUNDLE), review_items=len(review),
               rows_ready=ready, queue=len(items), dropped=[d["code"] for d in draw])
    return res


def plan_request(path, *, snapshot_path, sandbox_path, out_dir, now: datetime, cfg: dict, model=None, api_failures=None) -> dict:
    root = cfg["root"]
    data = Path(path).read_bytes()
    snap = Snapshot.from_dict(read_json(snapshot_path))
    p1.ensure_sandbox(sandbox_path, root / "sample_sandbox_crm.json")
    state = sandbox.load(sandbox_path)
    input_sha = sha256_bytes(data)
    run_id = "req2-" + sha256_bytes(data + snap.fingerprint.encode())[:10]
    run_dir = Path(out_dir) / run_id
    run_dir.mkdir(parents=True, exist_ok=True)
    log = AuditLog(run_dir / "trace.jsonl", clock=lambda: now).append
    log({"event": "run_started", "kind": "request", "input_sha256": input_sha, "model": getattr(model, "name", "none")})
    try:
        req = json.loads(data.decode("utf-8"))
        if not isinstance(req, dict):
            raise ValueError
    except (ValueError, UnicodeDecodeError):
        req = {"kind": "__invalid__"}
    ev = lifecycle.evaluate(req, snap, state["records"], cfg["policy"], cfg["policy2"])
    findings = p1._snapshot_findings(snap, state, now, cfg["policy"]) + ev["findings"]
    ops = [with_id(o, run_id) for o in ev["ops"]]
    dry, dfs = p1._dry_run(run_dir, snap, ops, cfg, api_failures, log)
    findings += dfs
    write_json(run_dir / "dry_run.json", dry)
    review = _review(run_id, findings)
    risk = score(findings, cfg["policy"])
    lc = ""
    if ev.get("proposed_order"):
        lc = "Proposed lifecycle order: " + " > ".join(ev["proposed_order"])
    report = {"header_changes": [], "dropped": [], "stats": {}, "lifecycle": lc}
    write_json(run_dir / "gate_report.json", report)
    write_json(run_dir / "mapping.json", [])
    (run_dir / "registry_queue.csv").write_text(",".join(QUEUE_FIELDS) + "\n", encoding="utf-8")
    write_json(run_dir / "proposals.json", {"headers": {"mode": "not_applicable"}, "registry": {"mode": "not_applicable"}})
    _packet(run_dir, run_id, "request", risk, report, [], len(review))
    from .gate import RANK as R
    summary = ev["summary"] if not p1.screen(ev["summary"]) else "[quarantined]"
    facts = {"summary": summary, "impact": ev["impact"][:8], "top_findings": [f["code"] for f in findings if R.get(f["severity"], 0) >= 2][:5],
             "quarantined": ev["quarantined"]}
    res = p1._finish(run_dir, run_id, "request", input_sha, snap, findings, ops, review, facts, now, model, log, cfg["policy"], extra=["mapping.json"])
    approval.build_bundle(run_dir, root, cfg["overlay_path"])
    res.update(run_dir=str(run_dir), review_bundle_sha256=sha256_file(run_dir / approval.BUNDLE), review_items=len(review))
    return res


def approve_run(run_dir, sha256, approver, now, cfg, ack_items):
    return approval.approve(run_dir, sha256, approver, now, cfg["approvers"], cfg["policy2"], ack_items, cfg["root"])


def apply_run(run_dir, sandbox_path, now: datetime, cfg: dict, crash_after=None) -> dict:
    run_dir = Path(run_dir)
    log = AuditLog(run_dir / "trace.jsonl", clock=lambda: now).append
    try:
        appr = approval.verify_approval(run_dir, now, cfg["root"])
    except approval.ApprovalError as exc:
        log({"event": "apply_refused", "reason": str(exc)[:120]})
        raise
    m = read_json(run_dir / "manifest.json")
    ops = read_json(run_dir / "diff.json")["ops"]
    log({"event": "apply_started", "approved_by": appr["approver"], "ops": len(ops)})
    try:
        return sandbox.apply(run_dir, sandbox_path, ops, m, m["bundle_sha256"], log, crash_after=crash_after)
    except sandbox.SandboxError as exc:
        log({"event": "apply_refused", "reason": str(exc)[:120]})
        raise


def rollback_run(run_dir, sandbox_path, now: datetime) -> dict:
    log = AuditLog(Path(run_dir) / "trace.jsonl", clock=lambda: now).append
    return sandbox.rollback(run_dir, sandbox_path, log)


def show(run_dir) -> str:
    run_dir = Path(run_dir)
    m, risk = read_json(run_dir / "manifest.json"), read_json(run_dir / "risk.json")
    b = read_json(run_dir / approval.BUNDLE)
    lines = [f"run {m['run_id']} ({m['kind']})", f"risk tier: {risk['tier']}  score: {risk['score']}",
             "findings: " + (", ".join(f"{k} {v}" for k, v in risk["by_code"].items()) or "none"),
             f"review items: {b['review_items']}", f"review bundle sha256: {sha256_file(run_dir / approval.BUNDLE)}"]
    if risk["tier"] == "blocked":
        lines.append("next: blocked. Fix the blockers in findings.json and re-plan; nobody can approve this plan.")
    else:
        lines.append(f"next: read review_packet.md and review_queue.csv, then: python agent.py approve {run_dir} --approver <your-id> "
                     f"--sha256 <review bundle sha256> --ack-items {b['review_items']}")
    return "\n".join(lines)
