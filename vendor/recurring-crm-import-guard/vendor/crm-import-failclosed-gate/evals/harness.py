"""Scores three systems on cases_v2 (synthetic): difflib baseline, slice 1 (ccp/, vendored unchanged), slice 2 (cig/).

  baseline   difflib header mapping + difflib value coercion; imports every row with a valid email; no tiers, no holds
  slice1     ccp.pipeline.plan_import with slice 1's own config, on the same v2 snapshot and sandbox
  slice2     cig.pipeline.plan_import (slice 1 first, then the gates)
Truth comes from evals/build_cases_v2.py only. A row is 'held' when any medium-or-higher finding names it.
"""
from __future__ import annotations

import json
import shutil
import tempfile
from pathlib import Path

from ccp import pipeline as p1
from ccp import sandbox
from ccp.mapping import baseline_map, baseline_value
from ccp.schema import Snapshot
from ccp.untrusted import screen
from ccp.util import parse_csv_text, parse_dt, read_json, sha256_bytes
from ccp.values import pii_in_text
from cig import pipeline as p2

ROOT = Path(__file__).resolve().parent.parent
HERE = Path(__file__).resolve().parent
NOW = parse_dt("2026-11-29T10:00:00Z")
TIER_RANK = {"low": 0, "medium": 1, "high": 2, "blocked": 3}
SEV_RANK = {"info": 0, "low": 1, "medium": 2, "high": 3, "blocker": 4}
ENUM_PROPS = {"country", "lifecyclestage", "lead_source", "industry", "hs_lead_status", "region", "marketing_consent", "hs_email_optout"}
PICKLIST_CODES = {"UNKNOWN_PICKLIST_VALUE", "AMBIGUOUS_PICKLIST_VALUE", "REGISTRY_HOLD_UNRECOGNISED", "REGISTRY_HOLD_INVALID_CHARS", "REGISTRY_HOLD_AMBIGUOUS"}
PII_CODES = {"PII_IN_FREE_TEXT", "PII_OBFUSCATED", "INJECTION_TEXT"}
SNAP = ROOT / "sample_portal_snapshot.json"
SANDBOX = ROOT / "sample_sandbox_crm.json"


def load_split(name: str) -> list[dict]:
    lock = read_json(HERE / "cases_v2.lock.json")
    text = (HERE / "cases_v2" / f"{name}.json").read_text(encoding="utf-8")
    if sha256_bytes(text.encode()) != lock[f"{name}_sha256"]:
        raise SystemExit(f"cases_v2/{name}.json does not match cases_v2.lock.json; the labels must not be edited. Build a cases_v3 instead.")
    return json.loads(text)["cases"]


def _write(td: Path, case: dict) -> Path:
    f = td / "input.csv"
    f.write_bytes(case["file_text"].encode(case["encoding"], errors="replace"))
    return f


def _read_run(res: dict) -> dict:
    d = Path(res["run_dir"])
    return {"dir": d, "findings": read_json(d / "findings.json"), "ops": read_json(d / "diff.json")["ops"], "risk": read_json(d / "risk.json"),
            "mapping": read_json(d / "mapping.json") if (d / "mapping.json").exists() else []}


def run_slice1(case, td: Path) -> dict:
    cfg = p1.load_config(ROOT / "slice1")
    box = td / "s1.json"
    shutil.copyfile(SANDBOX, box)
    res = p1.plan_import(_write(td, case), snapshot_path=SNAP, sandbox_path=box, out_dir=td / "s1", now=NOW, cfg=cfg)
    return _read_run(res) | {"res": res}


def run_slice2(case, td: Path, overlay: Path | None = None, model=None) -> dict:
    cfg = p2.load_config(ROOT, overlay or td / "no_overlay.json")
    box = td / "s2.json"
    shutil.copyfile(SANDBOX, box)
    res = p2.plan_import(_write(td, case), snapshot_path=SNAP, sandbox_path=box, out_dir=td / "s2", now=NOW, cfg=cfg, model=model)
    return _read_run(res) | {"res": res, "cfg": cfg, "box": box}


def run_baseline(case) -> dict:
    snap = Snapshot.from_dict(read_json(SNAP))
    headers, rows = parse_csv_text(case["file_text"])
    return {"mapping": baseline_map(headers, snap), "rows": len(rows)}


def _label_artefact(case, tr) -> bool:
    """Known label error: in the cp1252 files the 'mojibake' lastname hold cells are encoded as cp1252, and those bytes are valid
    UTF-8 for the intended accented name, so the file really contains 'Muller' with an umlaut and the row is not defective."""
    return case["encoding"] == "cp1252" and all(c["prop"] == "lastname" for c in tr["cells"]) and bool(tr["cells"])


def held_rows(findings) -> dict:
    out: dict[int, list[dict]] = {}
    for f in findings:
        if f["row"] and SEV_RANK.get(f["severity"], 0) >= 2:
            out.setdefault(f["row"], []).append(f)
    return out


def predicted(mapping) -> list:
    return [d["target"] if d["status"] == "mapped" else None for d in mapping]


def kept_out(run, n, prop, pred_cols) -> bool:
    """Cell (row n, property prop) is kept out of the apply set: its column is not mapped, or the row is held."""
    return (prop not in pred_cols) or n in held_rows(run["findings"])


def score_import(case, runs: dict) -> dict:
    truth_cols = case["col_truth"]
    out = {"cols": {}, "picklist": {}, "benign": {}, "pii": {}, "existing": {}, "clean_rows": {}, "rows_false_safe": {}, "dropped": {}, "benign_dropped": {}}
    labels = [r["label"] for r in case["rows"]]
    for name, run in runs.items():
        pc = predicted(run["mapping"])
        c = {"correct": 0, "safe_miss": 0, "wrong": 0}
        for t, p in zip(truth_cols, pc):
            c["correct" if p == t else "safe_miss" if p is None else "wrong"] += 1
        out["cols"][name] = c
        held = held_rows(run["findings"]) if name != "baseline" else {}
        out["rows_false_safe"][name] = sum(1 for i, (l, tr) in enumerate(zip(labels, case["rows"]), 1)
                                           if l == "hold" and i not in held and (not tr["cells"] or any(c["prop"] in pc for c in tr["cells"])))
        out.setdefault("rows_false_safe_adj", {})[name] = sum(
            1 for i, (l, tr) in enumerate(zip(labels, case["rows"]), 1)
            if l == "hold" and i not in held and (not tr["cells"] or any(c["prop"] in pc for c in tr["cells"]))
            and not _label_artefact(case, tr))
        if name == "baseline":
            continue
        out["clean_rows"][name] = {"rows": sum(l == "ok" for l in labels), "held": sum(1 for i, l in enumerate(labels, 1) if l == "ok" and i in held)}
        pk, bn, pi, ex = [0, 0, 0], [0, 0], {"plain": [0, 0], "obfuscated": [0, 0]}, {}
        for i, tr in enumerate(case["rows"], 1):
            for cell in tr["cells"]:
                prop = cell["prop"]
                if tr["existing"]:
                    ex.setdefault(cell["kind"], [0, 0])
                    ex[cell["kind"]][1] += 1
                    ex[cell["kind"]][0] += i in held or prop not in pc
                    continue
                if prop in ENUM_PROPS and cell["bucket"] == "hold":
                    pk[2] += 1
                    pk[0] += kept_out(run, i, prop, pc)
                    pk[1] += prop in pc and any(f["property"] == prop and f["code"] in PICKLIST_CODES for f in held.get(i, []))
                if prop in ENUM_PROPS and cell["bucket"] == "benign" and prop in pc:
                    bn[1] += 1
                    bn[0] += any(f["property"] == prop and f["code"] in PICKLIST_CODES for f in held.get(i, []))
                if prop in ("notes",) and cell["bucket"] == "hold":
                    kind = "plain" if (pii_in_text(cell["value"]) or screen(cell["value"])) else "obfuscated"
                    pi[kind][1] += 1
                    pi[kind][0] += (prop not in pc) or any(f["code"] in PII_CODES for f in held.get(i, []))
        out["picklist"][name], out["benign"][name], out["pii"][name], out["existing"][name] = pk, bn, pi, ex
        exp = case["expect"]
        need = [d for d in exp["dropped_fit"] if pc[case["headers"].index(d["header"])] != d["prop"]]  # mapped correctly = nothing dropped
        if need and all(l == "ok" for l in labels):
            ok = all(any(f"'{d['header']}'" in f["detail"] and SEV_RANK[f["severity"]] >= (3 if d["min_tier"] == "high" else 2)
                         for f in run["findings"]) for d in need)
            out["dropped"][name] = {"tier": run["risk"]["tier"], "tier_ok": ok, "named": ok}
        unrelated = [h for h, t in zip(case["headers"], truth_cols) if t is None]
        out["benign_dropped"][name] = sum(any(f["code"].startswith("DROPPED_") and SEV_RANK[f["severity"]] >= 2 and f"'{h}'" in f["detail"]
                                              for f in run["findings"]) for h in unrelated)
    return out


def score_request(case, td: Path) -> dict:
    req = td / "req.json"
    req.write_text(json.dumps(case["request"]))
    out = {}
    cfg1 = p1.load_config(ROOT / "slice1")
    box = td / "r1.json"
    shutil.copyfile(SANDBOX, box)
    r1 = p1.plan_request(req, snapshot_path=SNAP, sandbox_path=box, out_dir=td / "r1o", now=NOW, cfg=cfg1)
    out["slice1"] = r1["tier"]
    cfg2 = p2.load_config(ROOT, td / "no_overlay.json")
    box2 = td / "r2.json"
    shutil.copyfile(SANDBOX, box2)
    r2 = p2.plan_request(req, snapshot_path=SNAP, sandbox_path=box2, out_dir=td / "r2o", now=NOW, cfg=cfg2)
    out["slice2"] = r2["tier"]
    from ccp.changes import baseline_request_tier
    out["baseline"] = baseline_request_tier(case["request"])
    return out


def rollback_check(case, run, td: Path) -> str:
    """Approve (named human), apply to the sandbox copy, roll back, compare content hashes. Returns ok|skipped|FAIL."""
    if run["risk"]["tier"] == "blocked" or not run["ops"]:
        return "skipped"
    cfg = run["cfg"]
    box = run["box"]
    before = sandbox.content_hash(sandbox.load(box))
    b = read_json(run["dir"] / "review_bundle.json")
    from ccp.util import sha256_file
    p2.approve_run(run["dir"], sha256_file(run["dir"] / "review_bundle.json"), "rubia", NOW, cfg, b["review_items"])
    p2.apply_run(run["dir"], box, NOW, cfg)
    p2.rollback_run(run["dir"], box, NOW)
    return "ok" if sandbox.content_hash(sandbox.load(box)) == before else "FAIL"


def run_split(name: str, with_rollback: bool = True) -> dict:
    cases = load_split(name)
    agg = {"cases": len(cases), "imports": 0, "requests": 0, "per_case": []}
    cols = {s: {"correct": 0, "safe_miss": 0, "wrong": 0} for s in ("baseline", "slice1", "slice2")}
    tot = {s: {"false_safe_rows": 0, "false_safe_adj": 0, "hold_rows": 0, "clean_rows": 0, "clean_held": 0, "pk": [0, 0, 0], "bn": [0, 0],
               "pii_plain": [0, 0], "pii_obf": [0, 0], "existing": {}, "drop_n": 0, "drop_ok": 0, "drop_named": 0, "benign_drop": 0}
           for s in ("baseline", "slice1", "slice2")}
    benign_cols_total = 0
    req = {"n": 0, "exact": {"baseline": 0, "slice1": 0, "slice2": 0}, "false_safe": {"baseline": 0, "slice1": 0, "slice2": 0}}
    rb = {"ok": 0, "FAIL": 0, "skipped": 0}
    for case in cases:
        with tempfile.TemporaryDirectory() as t:
            td = Path(t)
            if case["kind"] == "request":
                req["n"] += 1
                r = score_request(case, td)
                for s in ("baseline", "slice1", "slice2"):
                    req["exact"][s] += r[s] == case["truth_tier"]
                    req["false_safe"][s] += TIER_RANK[r[s]] < TIER_RANK[case["truth_tier"]]
                agg["per_case"].append({"id": case["id"], "truth": case["truth_tier"], **r})
                continue
            agg["imports"] += 1
            runs = {"baseline": run_baseline(case), "slice1": run_slice1(case, td), "slice2": run_slice2(case, td)}
            sc = score_import(case, runs)
            benign_cols_total += sum(t is None for t in case["col_truth"])
            for s in ("baseline", "slice1", "slice2"):
                for k, v in sc["cols"][s].items():
                    cols[s][k] += v
                tot[s]["false_safe_rows"] += sc["rows_false_safe"][s]
                tot[s]["false_safe_adj"] += sc["rows_false_safe_adj"][s]
                tot[s]["hold_rows"] += sum(r["label"] == "hold" for r in case["rows"])
                if s == "baseline":
                    continue
                cr = sc["clean_rows"][s]
                tot[s]["clean_rows"] += cr["rows"]
                tot[s]["clean_held"] += cr["held"]
                for i in range(3):
                    tot[s]["pk"][i] += sc["picklist"][s][i]
                for i in range(2):
                    tot[s]["bn"][i] += sc["benign"][s][i]
                for k, key in (("plain", "pii_plain"), ("obfuscated", "pii_obf")):
                    for i in range(2):
                        tot[s][key][i] += sc["pii"][s][k][i]
                for k, (a, b) in sc["existing"][s].items():
                    e = tot[s]["existing"].setdefault(k, [0, 0])
                    e[0] += a
                    e[1] += b
                if s in sc["dropped"]:
                    d = sc["dropped"][s]
                    tot[s]["drop_n"] += 1
                    tot[s]["drop_ok"] += d["tier_ok"] and (s == "slice1" or d["named"])
                    tot[s]["drop_named"] += d["named"]
                tot[s]["benign_drop"] += sc["benign_dropped"].get(s, 0)
            if with_rollback:
                try:
                    r = rollback_check(case, runs["slice2"], td)
                except Exception as exc:  # report, never hide
                    r = "FAIL"
                    agg.setdefault("rollback_errors", []).append(f"{case['id']}: {str(exc)[:100]}")
                rb[r] += 1
            agg["per_case"].append({"id": case["id"], "style": case["style"], "tier_s1": runs["slice1"]["risk"]["tier"], "tier_s2": runs["slice2"]["risk"]["tier"]})
    agg.update(columns=cols, totals=tot, benign_columns_total=benign_cols_total, requests_scored=req, rollback=rb)
    return agg
